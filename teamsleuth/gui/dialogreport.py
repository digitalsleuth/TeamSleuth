"""The dialogs that ask for the details of a report and for what a tagged-items report or a case report holds."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget

from teamsleuth import origins
from teamsleuth.gui.tagging import NAME_ROLE
from teamsleuth.util import norm_path

from teamsleuth.gui.dialogcase import LIST_HEIGHT
from teamsleuth.gui.fonts import scaled

if TYPE_CHECKING:
    from collections.abc import Collection

    from teamsleuth.gui.tagging import TagStore
    from teamsleuth.teamsbase import TeamsCase


DERIVE_DIALOG_WIDTH = 520
REPORT_FORMATS = (("HTML page (opens in any web browser)", "html"), ("PDF document", "pdf"))
CASE_REPORT_INTRO = (
    "One report on everything in this case: case details, warnings, data sources, what each section holds, how the records were read, "
    "and the database files they came from. It covers the whole case, whatever the filters in the program show."
)
CASE_REPORT_CHOICES = (
    ("conversations", "List every conversation", True),
    ("senders", "List the most frequent senders", True),
    ("hashes", "Include the SHA-256 of the source files (takes longer)", True),
    ("blobs", "Also list every blob file the records use (can add many pages)", False),
    ("audit", "Include the audit trail (it holds search terms, note text and file paths)", False),
    ("tagged", "Add the tagged items, with their notes", False),
    ("details", "Include the full details of every tagged item (the report becomes much longer)", False),
)
NOTHING_TAGGED = " (nothing is tagged yet)"
AUDIT_PATHS_WARNING = "Note: the audit trail is printed as it was recorded, so it can still show the folders used for processing."
DETAILS_DIALOG_WIDTH = 760
ORIGIN_TABLE_HEIGHT = 150
ORIGIN_COLUMNS = ("Folder used for processing", "Original location to show in reports")
NICKNAME_COLUMNS = ("Data source", "Nickname (optional)")
NICKNAME_ROWS_SHOWN = 4
NICKNAMES_INTRO = "A nickname is shown in reports after the data source’s name, which is kept, for example Teams_d2 (“Laptop from the office”)."
ORIGINS_INTRO = (
    "Reports show the folders the data was processed from. To show where it was acquired from, type the original location beside a folder, "
    "for example C:\\Users\\name\\AppData\\Local\\Packages. Everything inside that folder is then shown under the original location, and the most specific row wins. "
    "This changes reports only. The report says that these locations were typed in."
)
NO_ORIGINS = "No original location is given, so reports show the folders used for processing."
PREVIEW_PATHS = 4


class ReportDetailsDialog(QDialog):
    def __init__(self, parent: QWidget | None, case: TeamsCase, fields: Mapping[str, Any]) -> None:
        """Build the dialog for the author, organization, original locations and nicknames of a report."""
        super().__init__(parent)
        self.setWindowTitle("Report details")
        self.setMinimumWidth(scaled(DETAILS_DIALOG_WIDTH))
        self.case = case
        self.author = QLineEdit(fields.get("author", ""))
        self.organization = QLineEdit(fields.get("organization", ""))
        form = QFormLayout()
        form.addRow("Author", self.author)
        form.addRow("Organization", self.organization)
        nickname_intro = QLabel(NICKNAMES_INTRO)
        nickname_intro.setWordWrap(True)
        self.nickname_table = nickname_table(case, origins.stored(fields, "nicknames"))
        intro = QLabel(ORIGINS_INTRO)
        intro.setWordWrap(True)
        self.table = QTableWidget(0, len(ORIGIN_COLUMNS))
        self.table.setHorizontalHeaderLabels(ORIGIN_COLUMNS)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setMinimumHeight(scaled(ORIGIN_TABLE_HEIGHT))
        given = origins.stored(fields)
        for folder in dict.fromkeys([*origins.suggested_folders(case), *given]):
            self._add_row(folder, given.get(folder, ""))
        add = QPushButton("Add a folder row")
        add.clicked.connect(lambda _=False: self._add_row("", ""))
        self.preview = QLabel()
        self.preview.setWordWrap(True)
        self.preview.setTextFormat(Qt.TextFormat.PlainText)
        self.preview.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(nickname_intro)
        layout.addWidget(self.nickname_table)
        layout.addWidget(intro)
        layout.addWidget(self.table, 1)
        layout.addWidget(add, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.preview)
        layout.addWidget(buttons)
        self.table.itemChanged.connect(self._preview)
        self._preview()

    def _add_row(self, folder: str, original: str) -> None:
        """Add a row for a folder and the original location to show for it."""
        number = self.table.rowCount()
        self.table.insertRow(number)
        for column, text in enumerate((folder, original)):
            item = QTableWidgetItem(text)
            item.setToolTip(text)
            self.table.setItem(number, column, item)

    def nicknames(self) -> dict[str, str]:
        """Give the nickname typed for each data source."""
        rows = range(self.nickname_table.rowCount())
        return {self.nickname_table.item(row, 0).data(NAME_ROLE): self.nickname_table.item(row, 1).text() for row in rows}

    def mapping(self) -> dict[str, str]:
        """Give the original location typed for each folder."""
        cells = [[self.table.item(row, column) for column in range(len(ORIGIN_COLUMNS))] for row in range(self.table.rowCount())]
        return {folder.text(): original.text() for folder, original in cells if folder and original}

    def _preview(self, *_: object) -> None:
        """Show how the source databases will appear in reports."""
        shown = origins.Origins(self.mapping(), origins.source_roots(self.case))
        if not shown:
            self.preview.setText(NO_ORIGINS)
            return
        paths = origins.source_databases(self.case)
        lines = ["How source databases will appear in reports:", *(shown.path(path) for path in paths[:PREVIEW_PATHS])]
        if len(paths) > PREVIEW_PATHS:
            lines.append(f"… and {len(paths) - PREVIEW_PATHS:,} more")
        recorded = [*paths, *origins.source_roots(self.case)]
        unused = [folder for folder in shown.given if not any(origins.Origins({folder: "x"}).find(norm_path(path)) for path in recorded)]
        if unused:
            lines.append(f"No source folder or database is inside: {'; '.join(unused)}")
        self.preview.setText("\n".join(lines))

    def values(self) -> dict[str, str]:
        """Give the details to keep for the report."""
        return {"author": self.author.text().strip(), "organization": self.organization.text().strip(), "origins": origins.to_stored(self.mapping()), "nicknames": origins.nicknames_to_stored(self.nicknames())}


def nickname_table(case: TeamsCase, given: Mapping[str, str]) -> QTableWidget:
    """Build the table where a nickname can be typed for each data source."""
    titles = origins.source_titles(case, origins.Origins())
    widget = QTableWidget(len(titles), len(NICKNAME_COLUMNS))
    widget.setHorizontalHeaderLabels(NICKNAME_COLUMNS)
    widget.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    widget.verticalHeader().setVisible(False)
    for row, (source, title) in enumerate(titles.items()):
        name = QTableWidgetItem(title)
        name.setData(NAME_ROLE, source)
        name.setToolTip(title)
        name.setFlags(name.flags() & ~Qt.ItemFlag.ItemIsEditable)
        widget.setItem(row, 0, name)
        widget.setItem(row, 1, QTableWidgetItem(given.get(source, "")))
    widget.setFixedHeight(widget.horizontalHeader().sizeHint().height() + min(len(titles), NICKNAME_ROWS_SHOWN) * widget.verticalHeader().defaultSectionSize() + 2 * widget.frameWidth())
    return widget


def details_summary(fields: Mapping[str, Any]) -> str:
    """Summarise the report details in one line."""
    who = ", ".join(filter(None, (fields.get("author"), fields.get("organization")))) or "not given"
    count = len(origins.stored(fields))
    where = f"original locations given for {count:,} {'folder' if count == 1 else 'folders'}" if count else "paths show the folders used for processing"
    named = len(origins.stored(fields, "nicknames"))
    return f"Prepared by: {who} — {where}" + (f" — {named:,} data source {'nickname' if named == 1 else 'nicknames'}" if named else "")


class ReportDetailsRow(QWidget):
    changed = pyqtSignal()

    def __init__(self, case: TeamsCase, fields: Mapping[str, Any], keep: Callable[[dict[str, Any]], Any], parent: QWidget | None = None) -> None:
        """Build a row that summarises the report details and edits them; keep is called with the new details."""
        super().__init__(parent)
        self.case, self.fields, self.keep = case, dict(fields), keep
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        button = QPushButton("Report details…")
        button.clicked.connect(self._edit)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.summary, 1)
        layout.addWidget(button)
        self.summary.setText(details_summary(self.fields))

    def _edit(self) -> None:
        """Let the user edit the report details."""
        dialog = ReportDetailsDialog(self, self.case, self.fields)
        if dialog.exec():
            self.fields = dialog.values()
            self.keep(self.fields)
            self.summary.setText(details_summary(self.fields))
            self.changed.emit()


def tag_checklist(store: TagStore, wanted: Collection[str]) -> QListWidget:
    """Build a list of the tags with a box to tick each."""
    widget = QListWidget()
    widget.setFixedHeight(scaled(LIST_HEIGHT))
    for name in store.names:
        count = store.count(name)
        item = QListWidgetItem(f"{name}  ({count:,} {'item' if count == 1 else 'items'})")
        item.setData(NAME_ROLE, name)
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(Qt.CheckState.Checked if name in wanted and count else Qt.CheckState.Unchecked)
        widget.addItem(item)
    return widget


def ticked_names(widget: QListWidget) -> list[str]:
    """Give the tags ticked in a list."""
    items = [widget.item(number) for number in range(widget.count())]
    return [item.data(NAME_ROLE) for item in items if item.checkState() == Qt.CheckState.Checked]


class ReportDialog(QDialog):
    def __init__(self, parent: QWidget | None, store: TagStore, details: ReportDetailsRow | None = None) -> None:
        """Build the dialog that asks which tags and what format a report of tagged items has."""
        super().__init__(parent)
        self.setWindowTitle("Report of tagged items")
        self.setMinimumWidth(scaled(DERIVE_DIALOG_WIDTH))
        self.store = store
        self.tag_list = tag_checklist(store, store.selected or store.names)
        self.format = QComboBox()
        for label, kind in REPORT_FORMATS:
            self.format.addItem(label, kind)
        self.details = QCheckBox("Include the full details of every item (the report becomes much longer)")
        self.hashes = QCheckBox("Include the SHA-256 of the source files the items were read from (takes longer)")
        self.hashes.setChecked(True)
        intro = QLabel("The report lists the items that carry the ticked tags, grouped by tag, with the case details, the time zone in use, and the source files the items came from.")
        intro.setWordWrap(True)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Choose where to save…")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        for widget in (intro, self.tag_list, self.format, self.details, self.hashes, *((details,) if details else ()), self.buttons):
            layout.addWidget(widget)
        self.tag_list.itemChanged.connect(self._update)
        self._update()

    def names(self) -> list[str]:
        """Give the ticked tags."""
        return ticked_names(self.tag_list)

    def kind(self) -> str:
        """Give the chosen format."""
        return self.format.currentData()

    def _update(self, *_: object) -> None:
        """Enable OK only when a ticked tag has items."""
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(any(self.store.count(name) for name in self.names()))


class CaseReportDialog(QDialog):
    def __init__(self, parent: QWidget | None, store: TagStore, details: ReportDetailsRow | None = None) -> None:
        """Build the dialog that asks what a case report holds."""
        super().__init__(parent)
        self.setWindowTitle("Case report")
        self.setMinimumWidth(scaled(DERIVE_DIALOG_WIDTH))
        self.store = store
        self.details_row = details
        self.audit_warning = QLabel(AUDIT_PATHS_WARNING)
        self.audit_warning.setWordWrap(True)
        intro = QLabel(CASE_REPORT_INTRO)
        intro.setWordWrap(True)
        self.format = QComboBox()
        for label, kind in REPORT_FORMATS:
            self.format.addItem(label, kind)
        self.boxes: dict[str, QCheckBox] = {}
        for name, label, checked in CASE_REPORT_CHOICES:
            self.boxes[name] = QCheckBox(label)
            self.boxes[name].setChecked(checked)
        self.tag_list = tag_checklist(store, store.names)
        if not any(store.count(name) for name in store.names):
            self.boxes["tagged"].setEnabled(False)
            self.boxes["tagged"].setText(self.boxes["tagged"].text() + NOTHING_TAGGED)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Choose where to save…")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        for widget in (intro, self.format, *self.boxes.values(), *((details,) if details else ()), self.audit_warning, self.buttons):
            layout.addWidget(widget)
        layout.insertWidget(layout.indexOf(self.boxes["details"]), self.tag_list)
        self.boxes["tagged"].toggled.connect(self._update)
        self.boxes["audit"].toggled.connect(self._update)
        if details:
            details.changed.connect(self._update)
        self.tag_list.itemChanged.connect(self._update)
        self._update()

    def names(self) -> list[str]:
        """Give the ticked tags, or none when tagged items are not added."""
        return ticked_names(self.tag_list) if self.boxes["tagged"].isChecked() else []

    def kind(self) -> str:
        """Give the chosen format."""
        return self.format.currentData()

    def choices(self) -> dict[str, bool]:
        """Give whether each choice is ticked."""
        return {name: box.isChecked() for name, box in self.boxes.items()}

    def _update(self, *_: object) -> None:
        """Show what depends on the choices, and enable OK when there is something to report."""
        adding = self.boxes["tagged"].isChecked()
        for widget in (self.tag_list, self.boxes["details"]):
            widget.setVisible(adding)
        self.audit_warning.setVisible(bool(self.boxes["audit"].isChecked() and self.details_row and origins.stored(self.details_row.fields)))
        self.adjustSize()
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(not adding or any(self.store.count(name) for name in self.names()))
