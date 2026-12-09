"""The Raw records page: a table of the records with a tree of the sources, databases and stores they came from."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QComboBox, QSplitter, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget

from teamsleuth import columns as cols, credentials, linked
from teamsleuth.gui.fonts import scaled
from teamsleuth.gui.pages import TablePage
from teamsleuth.idb import DAMAGED_FLAG, LOG_PAGE_FLAG, PARTS_FLAG, UNUSED_FLAG, UNVERIFIED, IdbDump, IdbRecord, from_firefox, from_safari, shown_state
from teamsleuth.links import FILE_SEPARATOR, Link, selection
from teamsleuth.render import record_details
from teamsleuth.schema import schema_warnings, unread_files
from teamsleuth.scheme import settings
from teamsleuth.util import dumps, path_of, shorten, tail_path

from teamsleuth.gui.viewsbase import SOURCE_LAYOUT
from teamsleuth.gui.viewsoverview import UNREAD_FOLDER_PARTS

if TYPE_CHECKING:
    from teamsleuth.teamsbase import TeamsCase

PREVIEW_CHARS = 600
ESCAPED_BACKSLASH = "\\\\"
ESCAPED_BREAKS = ("\\n", "\\r", "\\t")
CHOOSER_LEAST = 90
TREE_WIDTH = 400
SOURCES_KEY = "raw/sources_shown"
ALL_RECORDS_CHOICE = "All records"
RAW_NOTE_CHOICES = (
    ("Records holding readable sign-in tokens", "flag", credentials.FLAG),
    ("Records holding stored private or secret keys", "flag", credentials.KEY_FLAG),
    ("Cached documents read because Teams refers to them", "flag", linked.FLAG),
    ("Records that could not be decoded", "errors", ""),
    ("Records only in obsolete LevelDB files", "flag", "orphaned-file"),
    ("Records read only from damaged files", "flag", DAMAGED_FLAG),
    ("Unverified records (failed or impossible checks)", "state", UNVERIFIED),
    ("Records read from skipped log pages", "flag", LOG_PAGE_FLAG),
    ("Records read from unused space", "flag", UNUSED_FLAG),
    ("Records that may be stitched together", "flag", PARTS_FLAG),
    ("Historical records", "state", "historical"),
    ("Deleted records", "state", "deleted"),
    ("Deletion markers", "state", "tombstone"),
    ("Blob-wrapped values decoded", "blob_decoded", ""),
    ("Records whose blob file is missing", "flag", "blob-missing"),
    ("Records whose blob file could not be decoded", "blob_failed", ""),
)
RAW_WARNING_PREFIXES = {"manager": "Data store: ", "database": "Database: "}


def raw_columns(labels: Mapping[str, str], owners: Mapping[str, str] | None = None) -> list[tuple[str, Callable[[Any], Any], int]]:
    """Give the columns of the Raw records table: a title, a function that reads the value from a record, and a width."""
    named = [(cols.SOURCE_TITLE, lambda r: owners.get(r.source, ""), 190)] if owners else []
    return [
        *named,
        ("Source file folder" if owners else "Source",lambda r: labels.get(r.source, path_of(r.source).name), 190),
        ("Database", lambda r: r.database, 220),
        ("Store", lambda r: r.store, 160),
        ("Key", lambda r: r.key_text, 240),
        ("State", shown_state, 75),
        ("Seq", lambda r: "" if ((from_firefox(r.files) or from_safari(r.files)) and not r.seq) or LOG_PAGE_FLAG in r.flags else r.seq, 70),
        ("Ver", lambda r: r.versions, 40),
        ("Files", lambda r: ", ".join(r.files), 130),
        ("Flags", lambda r: ", ".join(r.flags), 130),
        ("Value", lambda r: r.error or shorten(dumps(r.value, indent=None)[:PREVIEW_CHARS], PREVIEW_CHARS), 500),
    ]


def unbroken(text: str) -> str:
    """Replace the escaped line breaks and tabs in a text with spaces, keeping escaped backslashes."""
    if "\\" not in text:
        return text
    pieces = text.split(ESCAPED_BACKSLASH)
    for mark in ESCAPED_BREAKS:
        pieces = [piece.replace(mark, " ") for piece in pieces]
    return ESCAPED_BACKSLASH.join(pieces)


def raw_search_text(record: IdbRecord) -> str:
    """Give the text of a record that a search looks in."""
    value = "" if record.value is None else unbroken(dumps(record.value, indent=None))
    return f"{record.database} {record.store} {record.key_text} {record.error} {value}"


def raw_choices(case: TeamsCase) -> list[list[Link]]:
    """Give the groups of links behind the notes and warnings of the Overview, to choose records by."""
    versions = sorted({flag for dump in case.dumps for record in dump.records for flag in record.flags if flag.startswith("v8-format-")})
    notes = [Link(label, "raw", kind, value) for label, kind, value in RAW_NOTE_CHOICES]
    notes += [Link(f"V8 format {flag.rsplit('-', 1)[-1]} records", "raw", "flag", flag) for flag in versions]
    others: list[Link] = []
    for warning in schema_warnings(case):
        others += [
            Link(f"{RAW_WARNING_PREFIXES.get(part.kind, '')}{part.text}", part.scope, part.kind, part.value)
            for part in warning
            if isinstance(part, Link) and part.scope == "raw"
        ]
    others += [
        Link(f"Read from {item['name']} before it failed ({tail_path(item['folder'], UNREAD_FOLDER_PARTS)})", "raw", "file", f"{item['folder']}{FILE_SEPARATOR}{item['name']}")
        for item in unread_files(case)
        if item["records"]
    ]
    return [notes, others]


class RawPage(QWidget):
    def __init__(
        self,
        dumps_list: Sequence[IdbDump],
        labels: Mapping[str, str],
        tags: Any = None,
        choices: Sequence[Sequence[Link]] = (),
        owners: Mapping[str, str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """Build the page from the dumps of the case; labels name each source, choices fill the list of notes to choose from."""
        super().__init__(parent)
        self.dumps = dumps_list
        self.tree = QTreeWidget(self)
        self.tree.setHeaderLabels(["Source / database / store", "Records"])
        self.tree.setColumnWidth(0, 360)
        self.tree.setVisible(settings().value(SOURCES_KEY, True, type=bool))
        self.chooser = QComboBox()
        self.chooser.setToolTip("Show just the records behind an Analyst note or warning on the Overview")
        self.chooser.setMinimumWidth(scaled(CHOOSER_LEAST))
        self.page = TablePage(
            raw_columns(labels, owners),
            detail=lambda record, colors: record_details(record, colors),
            search_hook=raw_search_text,
            tags=tags,
            tag_scope="raw",
            extra_widgets=[self.chooser],
            layout_key=f"raw{SOURCE_LAYOUT}" if owners else None,
        )
        records = [record for dump in dumps_list for record in dump.records]
        self.page.set_rows(records)
        self._fill_chooser(choices, records)
        self.chooser.activated.connect(self._chosen)
        self.page.shown_only.connect(self._sync_chooser)
        self.set_colors = self.page.set_colors
        self._fill(labels)
        self.tree.itemSelectionChanged.connect(self._selected)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self.tree)
        splitter.addWidget(self.page)
        splitter.setSizes([TREE_WIDTH, 1100])
        splitter.setCollapsible(1, False)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(splitter)

    def set_sources_shown(self, shown: bool) -> None:
        """Show or hide the tree of sources."""
        self.tree.setVisible(shown)

    def show_all_sources(self) -> None:
        """Select the whole case in the tree."""
        self.tree.setCurrentItem(self.tree.topLevelItem(0))

    def reveal(self, index: int) -> Any:
        """Show all sources and select the record at an index."""
        self.show_all_sources()
        return self.page.reveal(index)

    def show_only(self, predicate: Callable[[Any], bool], description: str) -> None:
        """Show all sources, with only the records that a test accepts."""
        self.show_all_sources()
        self.page.show_only(predicate, description)

    def _fill_chooser(self, groups: Sequence[Sequence[Link]], records: Sequence[IdbRecord]) -> None:
        """Fill the list of notes to choose from, leaving out those no record matches."""
        self.choices: dict[str, int] = {}
        self.chooser.addItem(ALL_RECORDS_CHOICE)
        for group in groups:
            found: list[tuple[str, str, str]] = []
            for link in group:
                _, description, accepts = selection(link.url)
                count = sum(1 for record in records if accepts(record))
                if count:
                    found.append((description, f"{link.text} ({count:,})", link.url))
            if found:
                self.chooser.insertSeparator(self.chooser.count())
            for description, text, url in found:
                self.choices[description] = self.chooser.count()
                self.chooser.addItem(text, url)
        self.chooser.setVisible(bool(self.choices))

    def _chosen(self, index: int) -> None:
        """Show only the records of the chosen note, or all of them."""
        url = self.chooser.itemData(index)
        if url:
            _, description, accepts = selection(url)
            self.show_only(accepts, description)
        else:
            self.page.set_predicate(None)

    def _sync_chooser(self, description: str) -> None:
        """Make the list of notes show the one that describes the records now shown."""
        self.chooser.setCurrentIndex(self.choices.get(description, 0))

    def _fill(self, labels: Mapping[str, str]) -> None:
        """Fill the tree with the sources, their databases and stores, and the number of records in each."""
        everything = QTreeWidgetItem(["All sources", f"{self.page.model.rowCount():,}"])
        everything.setData(0, Qt.ItemDataRole.UserRole, ("all",))
        self.tree.addTopLevelItem(everything)
        for dump in self.dumps:
            databases: defaultdict[str, Counter[str]] = defaultdict(Counter)
            for record in dump.records:
                databases[record.database][record.store] += 1
            top = QTreeWidgetItem([f"{labels.get(dump.path, dump.path)}", f"{len(dump.records):,}"])
            top.setData(0, Qt.ItemDataRole.UserRole, ("source", dump.path))
            self.tree.addTopLevelItem(top)
            for database, stores in sorted(databases.items()):
                node = QTreeWidgetItem([database, f"{sum(stores.values()):,}"])
                node.setData(0, Qt.ItemDataRole.UserRole, ("database", dump.path, database))
                top.addChild(node)
                if len(stores) > 1 or next(iter(stores)):
                    for store, count in sorted(stores.items()):
                        leaf = QTreeWidgetItem([store or "(default)", f"{count:,}"])
                        leaf.setData(0, Qt.ItemDataRole.UserRole, ("store", dump.path, database, store))
                        node.addChild(leaf)
        self.tree.setCurrentItem(everything)

    def _selected(self) -> None:
        """Show only the records of the selected node of the tree."""
        items = self.tree.selectedItems()
        if not items:
            return
        kind, *rest = items[0].data(0, Qt.ItemDataRole.UserRole)
        predicates = {
            "all": lambda r: True,
            "source": lambda r: r.source == rest[0],
            "database": lambda r: r.source == rest[0] and r.database == rest[1],
            "store": lambda r: r.source == rest[0] and r.database == rest[1] and r.store == rest[2],
        }
        self.page.set_predicate(predicates[kind])
