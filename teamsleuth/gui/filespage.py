"""The Logs page and the Files page: log files with their lines, and the source files that are not parsed into tables."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Collection, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import QModelIndex, QPoint, Qt
from PyQt6.QtGui import QAction, QShowEvent
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QInputDialog,
    QLabel,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QTableView,
    QTextBrowser,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from teamsleuth import audit, discover, ldb, log, logs, reading, sources
from teamsleuth.discover import Artifact
from teamsleuth.files import SqliteSnapshot, read_json, read_text
from teamsleuth.gui.columnctl import ColumnControl
from teamsleuth.gui.fonts import mono_font
from teamsleuth.gui.hexview import HexView
from teamsleuth.gui.models import FilterProxy, RowsModel
from teamsleuth.gui.pages import TablePage, colors_from_palette
from teamsleuth.gui.views import raw_columns, raw_search_text, with_source
from teamsleuth.render import Colors, esc, kv_table, record_details
from teamsleuth.schema import unread_lines
from teamsleuth.util import dumps, human_size

if TYPE_CHECKING:
    from teamsleuth.teamsbase import TeamsCase

PARTLY_READ = "WARNING: parts of this database are damaged. Records can be missing from this list and from searches of it. Records in the “unverified” state come from data that failed its checksum; sound records read only from these files are flagged damaged-file."
SEARCH_LIMIT = 20000
TREE_WIDTH = 480
LEVEL_FILTERS = ("All levels",) + logs.LEVELS
LOG_FILE_COLUMNS = [
    ("Log file (relative path)", "rel", 520),
    ("Size", "size_text", 70),
    ("Lines", "lines", 70),
    ("First entry (UTC)", "first", 150),
    ("Last entry (UTC)", "last", 150),
]
LINE_COLUMNS = [
    ("File", lambda r: r[0], 200),
    ("Line", lambda r: r[1], 55),
    ("Time (UTC)", lambda r: r[2], 150),
    ("Time as written", lambda r: r[3], 200),
    ("Thread", lambda r: r[4], 70),
    ("Level", lambda r: r[5], 50),
    ("Component", lambda r: r[6], 200),
    ("Message", lambda r: r[7], 700),
]
LINE_TIME = "Time (UTC)"


def line_detail(row: Sequence[Any], colors: Colors) -> str:
    """Build the details of a log line."""
    pairs = list(zip(("File", *logs.COLUMNS[:-1]), row[:7]))
    return f"{kv_table(pairs, colors)}<p><i>{esc(logs.TIME_NOTE)}</i></p><h4>Message</h4><pre>{esc(row[7])}</pre>"


class LogsPage(QWidget):
    def __init__(self, case: TeamsCase, start_task: Callable[..., Any], tags: Any = None, parent: QWidget | None = None) -> None:
        """Build the page with a table of the log files above a table of the lines of the selected one."""
        super().__init__(parent)
        self.case = case
        self.start_task = start_task
        columns, layout_key = with_source(case.accounts, LOG_FILE_COLUMNS, "log_files")
        self.files = TablePage(columns, stateful=False, tags=tags, tag_scope="log_files", layout_key=layout_key)
        rows = [dict(item, size_text=human_size(item["size"])) for item in case.log_files]
        self.files.set_rows(rows)
        self.level = QComboBox()
        self.level.addItems(LEVEL_FILTERS)
        self.search_all = QPushButton("Search all logs…")
        self.lines = TablePage(LINE_COLUMNS, detail=line_detail, stateful=False, extra_widgets=[self.level, self.search_all], layout_key="log_lines")
        self.lines.enable_range(LINE_TIME)
        self.level.currentIndexChanged.connect(self._level)
        self.search_all.clicked.connect(self._search_all)
        self.files.table.selectionModel().currentRowChanged.connect(self._open)
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(self.files)
        splitter.addWidget(self.lines)
        splitter.setStretchFactor(1, 3)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(splitter)
        self.first_open = True

    def showEvent(self, event: QShowEvent | None) -> None:
        """Open the first log file the first time the page is shown."""
        super().showEvent(event)
        if self.first_open:
            self.first_open = False
            self._open(self.files.table.currentIndex())

    def set_colors(self, colors: Colors) -> None:
        """Colour the details of the log lines."""
        self.lines.set_colors(colors)

    def reveal(self, index: int) -> Any:
        """Select the log file at an index."""
        return self.files.reveal(index)

    def reveal_target(self, line: Any) -> bool:
        """Select a line of the open log file."""
        for number, row in enumerate(self.lines.model.rows):
            if row[1] == line:
                return self.lines.reveal(number)
        return False

    def _level(self, index: int) -> None:
        """Show only the lines of the chosen level."""
        level = LEVEL_FILTERS[index]
        self.lines.set_predicate(None if index == 0 else lambda r: logs.level_of(r[5]) == level)

    def _open(self, index: QModelIndex, _previous: Any = None) -> None:
        """Show the lines of the selected log file."""
        if not index.isValid():
            return
        item = self.files.proxy.row_at(index)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            try:
                found = logs.read_log(item["path"])
            except OSError as failure:
                log.warning("The log %s could not be shown: %s", item["path"], failure)
                found = [("", "", "", "", "", "", f"This log could not be read: {reading.why(failure)}")]  # type: ignore[list-item]
            self.lines.set_rows([(item["name"],) + row for row in found])
        finally:
            QApplication.restoreOverrideCursor()
        self.level.setCurrentIndex(0)

    def _search_all(self) -> None:
        """Ask for a text and search every log file for it as a task."""
        text, ok = QInputDialog.getText(self, "Search all logs", "Text to find (case-insensitive):")
        if not ok or not text:
            return
        paths = [item["path"] for item in self.case.log_files]

        def found(result: Sequence[Any]) -> None:
            """Show the lines the search found."""
            audit.record("Search of log files", f"“{text}” in {len(paths):,} file(s): {len(result):,} line(s)")
            self.lines.set_rows(result)

        self.start_task(f"Searching {len(paths)} log files", lambda progress, cancel: logs.search_logs(paths, text, limit=SEARCH_LIMIT, progress=progress, cancel=cancel), found)


class SqlitePanel(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        """Build the panel with a list of the tables of a SQLite database and the rows of the chosen one."""
        super().__init__(parent)
        self.snapshot: SqliteSnapshot | None = None
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.tables = QComboBox()
        self.model = RowsModel([])
        self.proxy = FilterProxy(self)
        self.proxy.setSourceModel(self.model)
        self.view = QTableView()
        self.view.setModel(self.proxy)
        self.view.setSortingEnabled(True)
        self.view.setAlternatingRowColors(True)
        ColumnControl(self.view)
        layout = QVBoxLayout(self)
        layout.addWidget(self.info)
        layout.addWidget(self.tables)
        layout.addWidget(self.view, 1)
        self.tables.currentIndexChanged.connect(self._table)

    def open(self, path: str) -> None:
        """Open a read-only copy of a SQLite database."""
        self.close_snapshot()
        self.snapshot = SqliteSnapshot(path)
        self.tables.blockSignals(True)
        self.tables.clear()
        for name, count in self.snapshot.tables():
            self.tables.addItem(f"{name}  ({count:,} rows)", name)
        self.tables.blockSignals(False)
        extra = f" — copied together with {', '.join(self.snapshot.sidecars)} so uncommitted pages are visible" if self.snapshot.sidecars else ""
        self.info.setText(f"Opened a read-only temporary copy of {Path(path).name}{extra}. The original file is untouched. Showing up to 5,000 rows per table.")
        self._table(0)

    def _table(self, _index: int) -> None:
        """Show the rows of the chosen table."""
        name = self.tables.currentData()
        if not name:
            self.model.columns = []
            self.model.set_rows([])
            return
        names, rows = self.snapshot.rows(name)
        self.model.columns = [(column, (lambda r, i=i: r[i]), 140) for i, column in enumerate(names)]
        self.model.set_rows(rows)
        for number in range(len(names)):
            self.view.setColumnWidth(number, 140)

    def close_snapshot(self) -> None:
        """Close the copy of the database."""
        if self.snapshot:
            self.snapshot.close()
            self.snapshot = None


class FilesPage(QWidget):
    def __init__(self, case: TeamsCase, labels: dict[str, str], parent: QWidget | None = None) -> None:
        """Build the page with a tree of the unparsed source files and a view of the selected one."""
        super().__init__(parent)
        self.case = case
        self.labels = labels
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Artifact", "Size"])
        self.tree.setColumnWidth(0, 440)
        self.tree.setTextElideMode(Qt.TextElideMode.ElideLeft)
        self.tree.setUniformRowHeights(True)
        self.stack = QStackedWidget()
        self.info = QTextBrowser()
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.text.setFont(mono_font())
        self.sqlite = SqlitePanel()
        self.records = TablePage(raw_columns(labels), detail=lambda record, colors: record_details(record, colors), search_hook=raw_search_text, layout_key="other_records")
        self.records_note = QLabel()
        self.records_note.setTextFormat(Qt.TextFormat.PlainText)
        self.records_note.setWordWrap(True)
        self.records_note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.records_note.hide()
        self.records.layout().insertWidget(0, self.records_note)
        self.hex = HexView()
        for widget in (self.info, self.text, self.sqlite, self.records, self.hex):
            self.stack.addWidget(widget)
        groups: defaultdict[str, list[Artifact]] = defaultdict(list)
        for item in case.artifacts:
            if item.kind not in discover.AUTO_KINDS and item.kind != discover.KIND_LOG:
                groups[item.kind].append(item)
        for kind, items in sorted(groups.items(), key=lambda pair: discover.KIND_LABELS.get(pair[0], pair[0])):
            top = QTreeWidgetItem([f"{discover.KIND_LABELS.get(kind, kind)} ({len(items)})", human_size(sum(i.size for i in items))])
            self.tree.addTopLevelItem(top)
            for item in items:
                leaf = QTreeWidgetItem([item.rel, human_size(item.size)])
                leaf.setData(0, Qt.ItemDataRole.UserRole, item)
                leaf.setToolTip(0, item.path)
                top.addChild(leaf)
        self.tree.itemSelectionChanged.connect(self._selected)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self.tree)
        splitter.addWidget(self.stack)
        splitter.setSizes([TREE_WIDTH, 1000])
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(splitter)

    def set_colors(self, colors: Colors) -> None:
        """Colour the details of the records."""
        self.records.set_colors(colors)

    def reveal(self, index: int) -> bool:
        """Select a source file by its index in the case; tell whether it is in the tree."""
        wanted = self.case.artifacts[index]
        for top in range(self.tree.topLevelItemCount()):
            group = self.tree.topLevelItem(top)
            for child in range(group.childCount()):
                if group.child(child).data(0, Qt.ItemDataRole.UserRole) is wanted:
                    group.setExpanded(True)
                    self.tree.setCurrentItem(group.child(child))
                    self.tree.scrollToItem(group.child(child))
                    return True
        return False

    def reveal_target(self, table: str) -> None:
        """Choose a table of the open SQLite database."""
        position = self.sqlite.tables.findData(table)
        if position >= 0 and self.stack.currentWidget() is self.sqlite:
            self.sqlite.tables.setCurrentIndex(position)

    def show_sources(self, hidden: Collection[str], label_of: Callable[[str], str]) -> None:
        """Hide the files that belong to the hidden data sources."""
        for top in range(self.tree.topLevelItemCount()):
            group = self.tree.topLevelItem(top)
            for child in range(group.childCount()):
                group.child(child).setHidden(label_of(group.child(child).data(0, Qt.ItemDataRole.UserRole).path) in hidden)
            group.setHidden(all(group.child(child).isHidden() for child in range(group.childCount())))

    def release(self) -> None:
        """Close the open database copy and the file in the hex view."""
        self.sqlite.close_snapshot()
        self.hex.release()

    def _menu(self, position: QPoint) -> None:
        """Show the context menu of a file in the tree."""
        item = self.tree.itemAt(position)
        artifact = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        if artifact is None or not sources.is_file(artifact.path):
            return
        menu = QMenu(self)
        action = QAction("Open in hex view", self)
        action.triggered.connect(lambda: self._open_hex(artifact))
        menu.addAction(action)
        menu.exec(self.tree.viewport().mapToGlobal(position))

    def _open_hex(self, artifact: Artifact) -> None:
        """Show a file in the hex view."""
        self.sqlite.close_snapshot()
        try:
            self.hex.open(artifact.path)
        except OSError as error:
            self.hex.info.setText(f"Cannot read the file: {esc(error)}")
        self.stack.setCurrentWidget(self.hex)

    def _selected(self) -> None:
        """Show the selected file."""
        items = self.tree.selectedItems()
        artifact = items[0].data(0, Qt.ItemDataRole.UserRole) if items else None
        if artifact is None:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self._show(artifact)
        except Exception as error:
            log.exception("Could not open the artifact %s", artifact.path)
            self.info.setHtml(f"<p>Could not open this artifact: {esc(type(error).__name__)}: {esc(error)}</p>")
            self.stack.setCurrentWidget(self.info)
        finally:
            QApplication.restoreOverrideCursor()

    def _show(self, artifact: Artifact) -> None:
        """Show a file in the view that suits its kind."""
        self.hex.release()
        if artifact.kind == discover.KIND_OTHER and sources.is_file(artifact.path):
            self._open_hex(artifact)
        elif artifact.kind == discover.KIND_JSON:
            try:
                self.text.setPlainText(dumps(read_json(artifact.path)))
            except ValueError:
                self.text.setPlainText(read_text(artifact.path))
            self.stack.setCurrentWidget(self.text)
        elif artifact.kind == discover.KIND_TEXT:
            self.text.setPlainText(read_text(artifact.path))
            self.stack.setCurrentWidget(self.text)
        elif artifact.kind == discover.KIND_SQLITE:
            self.sqlite.open(artifact.path)
            self.stack.setCurrentWidget(self.sqlite)
        elif artifact.kind == ldb.KIND_GENERIC:
            dump = ldb.load_leveldb(sources.resolve_folder(artifact.path), ldb.KIND_GENERIC)
            self.labels[dump.path] = artifact.rel
            problems = unread_lines(dump)
            self.records_note.setText("\n".join([PARTLY_READ, *problems]))
            self.records_note.setVisible(bool(problems))
            self.records.set_rows(dump.records)
            self.stack.setCurrentWidget(self.records)
        else:
            pairs = [("Type", artifact.label), ("Path", artifact.path), ("Size", f"{artifact.size:,} bytes"), ("Note", artifact.note)]
            hint = {
                discover.KIND_CACHE: "<p>Parsed — see the Web cache tab.</p>",
                discover.KIND_OTHER: "<p>This is a folder, not a single file. Individual unparsed files open in the hex view; files inside IndexedDB blob stores are listed in the Blobs tab.</p>",
            }.get(artifact.kind, "")
            self.info.setHtml(kv_table(pairs, colors_from_palette(self.palette())) + hint)
            self.stack.setCurrentWidget(self.info)
