import html
import os
import re
from pathlib import Path

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices, QFont, QGuiApplication, QTextCursor
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from teamsleuth import audit, casefile, derive, discover, ldb, log
from teamsleuth.export import write_csv
from teamsleuth.gui.tagging import NAME_ROLE
from teamsleuth.util import human_size, norm_path

LOG_WIDTH = 900
LOG_HEIGHT = 520
VERIFY_HEIGHT = 480
AUDIT_WIDTH = 1100
AUDIT_HEIGHT = 520
AUDIT_COLUMNS = (("Time (UTC)", "time"), ("User", "user"), ("Computer", "host"), ("Action", "action"), ("Detail", "detail"))
AUDIT_WIDTHS = (150, 110, 130, 200)
LOG_FONT = "Consolas"
NO_LOG_FILE = "There is no log file yet. Messages are kept in memory and saved next to the case file as soon as there is one."
NOTES_HEIGHT = 90
CASE_DIALOG_WIDTH = 560
DERIVE_DIALOG_WIDTH = 520
LIST_HEIGHT = 120
MORE_HINT = "Optional: other extracted folders to put in the same case, for example another computer's or another user's profile. The first folder decides whose point of view the conversations are shown from."
UNSAFE_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
EMBED_GROUPS = (
    ("IndexedDB, Local / Session Storage and LevelDB files", (discover.KIND_INDEXEDDB, ldb.KIND_LOCAL, ldb.KIND_SESSION, ldb.KIND_SERVICE_WORKER, ldb.KIND_GENERIC), True),
    ("SQLite databases, JSON and text files", (discover.KIND_SQLITE, discover.KIND_JSON, discover.KIND_TEXT), True),
    ("Log files — to read and search log text", (discover.KIND_LOG,), True),
    ("Other files — hex view and IndexedDB blob previews", (discover.KIND_OTHER,), True),
    ("Web cache — to view cached bodies (images, JSON, files)", (discover.KIND_CACHE,), False),
)
PACK_TIP = (
    "Stores the records and tables compressed, which roughly halves the file and costs a little time when saving and opening.\n"
    "The tables can then no longer be read directly in an SQLite viewer, and versions of this program older than this option cannot open the case."
)
MATCH_MODES =("Items with any of the ticked tags", "Items with all of the ticked tags")
REPORT_FORMATS = (("HTML page (opens in any web browser)", "html"), ("PDF document", "pdf"))
DERIVE_TEXTS = {
    derive.DELETE: (
        "Delete tagged items",
        "Writes a new case file without the items that carry the ticked tags. The case that is open now is not changed.",
        "Also removed: the messages of a removed conversation, and every other item built from the same source record "
        "as a removed item. Items that only mention a removed item (for example a conversation's last-message preview) "
        "are not edited, and no source files are embedded in the new case, so review it before sharing it.",
        "Removed",
        "Also removed",
    ),
    derive.EXPORT: (
        "Export tagged items to a new case",
        "Writes a new case file that contains only the items that carry the ticked tags. The case that is open now is not changed.",
        "No source files are embedded in the new case, so views that read the original files (hex view, cached bodies, "
        "log text) are empty for the recipient.",
        "Exported",
        "Also included",
    ),
}


class PathRow(QWidget):
    def __init__(self, chooser, parent=None):
        super().__init__(parent)
        self.chooser = chooser
        self.edit = QLineEdit()
        button = QPushButton("Browse…")
        button.clicked.connect(self._browse)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.edit, 1)
        layout.addWidget(button)

    def _browse(self):
        chosen = self.chooser(self.edit.text())
        if chosen:
            self.edit.setText(norm_path(chosen))


class CaseDialog(QDialog):
    def __init__(self, parent, title, meta=None, ask_folder=False, ask_file=False, folder="", directory=""):
        super().__init__(parent)
        meta = meta or {}
        self.setWindowTitle(title)
        self.setMinimumWidth(CASE_DIALOG_WIDTH)
        self.directory = directory
        self.name = QLineEdit(meta.get("name", ""))
        self.number = QLineEdit(meta.get("number", ""))
        self.examiner = QLineEdit(meta.get("examiner", ""))
        self.notes = QPlainTextEdit(meta.get("notes", ""))
        self.notes.setFixedHeight(NOTES_HEIGHT)
        form = QFormLayout()
        form.addRow("Case name", self.name)
        form.addRow("Case number", self.number)
        form.addRow("Examiner", self.examiner)
        form.addRow("Notes", self.notes)
        self.folder = self.file = None
        if ask_folder:
            self.folder = PathRow(lambda start: QFileDialog.getExistingDirectory(self, "Select the extracted Teams data folder", start))
            self.folder.edit.setText(folder)
            form.addRow("Source folder", self.folder)
            self.more = QListWidget()
            self.more.setFixedHeight(LIST_HEIGHT // 2)
            add, remove = QPushButton("Add folder…"), QPushButton("Remove")
            add.clicked.connect(self._add_folder)
            remove.clicked.connect(self._remove_folder)
            side = QVBoxLayout()
            side.addWidget(add)
            side.addWidget(remove)
            side.addStretch(1)
            row = QHBoxLayout()
            row.addWidget(self.more, 1)
            row.addLayout(side)
            form.addRow("More folders", row)
            self.more_hint = QLabel(MORE_HINT)
            self.more_hint.setWordWrap(True)
            form.addRow("", self.more_hint)
        if ask_file:
            self.file = PathRow(lambda start: QFileDialog.getSaveFileName(self, "Save case file", start or directory, f"Teams case (*{casefile.EXTENSION})")[0])
            self.file_edited = False
            self.file.edit.textEdited.connect(lambda _: setattr(self, "file_edited", True))
            self.name.textChanged.connect(self._suggest)
            form.addRow("Case file", self.file)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.buttons)
        for edit in (self.name, self.folder.edit if self.folder else self.name, self.file.edit if self.file else self.name):
            edit.textChanged.connect(self._validate)
        self._validate()

    def _suggest(self, text):
        if not self.file_edited:
            stem = UNSAFE_NAME.sub("_", text).strip(" ._")
            self.file.edit.setText(norm_path(Path(self.directory) / f"{stem}{casefile.EXTENSION}") if stem else "")

    def _add_folder(self):
        start = self.more.item(self.more.count() - 1).text() if self.more.count() else self.folder.edit.text()
        chosen = QFileDialog.getExistingDirectory(self, "Add another folder to the same case", start)
        if chosen:
            self.more.addItem(norm_path(chosen))
            self._validate()

    def _remove_folder(self):
        for item in self.more.selectedItems():
            self.more.takeItem(self.more.row(item))
        self._validate()

    def extra_folders(self):
        return [self.more.item(number).text() for number in range(self.more.count())] if self.folder else []

    def folder_problem(self):
        roots = [Path(norm_path(path)) for path in [self.folder.edit.text(), *self.extra_folders()] if path.strip()]
        for number, root in enumerate(roots):
            if not root.is_dir():
                return f"{root} is not a folder."
            for other in roots[:number]:
                if os.path.normcase(root) == os.path.normcase(other):
                    return f"{root} is listed twice."
                if root.is_relative_to(other) or other.is_relative_to(root):
                    return f"{root} and {other} overlap, so the same files would be read twice."
        return ""

    def _validate(self):
        if self.folder:
            self.more_hint.setText(self.folder_problem() or MORE_HINT)
            self.more_hint.setStyleSheet("color: #d13438" if self.folder_problem() else "")
        ready = bool(self.name.text().strip())
        ready = ready and (not self.folder or (bool(self.folder.edit.text().strip()) and not self.folder_problem()))
        ready = ready and (not self.file or bool(self.file.edit.text().strip()))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(ready)

    def values(self):
        meta = {
            "name": self.name.text().strip(),
            "number": self.number.text().strip(),
            "examiner": self.examiner.text().strip(),
            "notes": self.notes.toPlainText().strip(),
        }
        file = self.file.edit.text().strip() if self.file else ""
        if file and not file.lower().endswith(casefile.EXTENSION):
            file += casefile.EXTENSION
        return meta, norm_path(self.folder.edit.text()) if self.folder else "", norm_path(file) if file else ""


class EmbedDialog(QDialog):
    def __init__(self, parent, artifacts, path):
        super().__init__(parent)
        self.setWindowTitle("Embed source files")
        self.setMinimumWidth(CASE_DIALOG_WIDTH)
        where = QLabel(f"The case will be saved to:<br><b>{html.escape(path)}</b>")
        where.setWordWrap(True)
        where.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        intro = QLabel(
            "The parsed data is always saved in the case file. Tick the source files to also embed "
            "(compressed, with a SHA-256 for each) so those views keep working when the original folder is not available."
        )
        intro.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.addWidget(where)
        layout.addWidget(intro)
        self.boxes = []
        for label, kinds, default in EMBED_GROUPS:
            size = sum(item.size for item in artifacts if item.kind in kinds)
            if not size:
                continue
            box = QCheckBox(f"{label}  ({human_size(size)})")
            box.setChecked(default)
            box.toggled.connect(self._total)
            box.sizes = size
            box.kinds = kinds
            self.boxes.append(box)
            layout.addWidget(box)
        self.total = QLabel()
        layout.addWidget(self.total)
        self.pack = QCheckBox("Compress the parsed data (about half the size)")
        self.pack.setToolTip(PACK_TIP)
        layout.addWidget(self.pack)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Save case")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Not now")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._total()

    def _total(self):
        self.total.setText(f"Source data to embed: {human_size(sum(box.sizes for box in self.boxes if box.isChecked()))} before compression")

    def kinds(self):
        return {kind for box in self.boxes if box.isChecked() for kind in box.kinds}

    def compress(self):
        return self.pack.isChecked()


class LogDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Log")
        self.resize(LOG_WIDTH, LOG_HEIGHT)
        self.where = QLabel()
        self.where.setWordWrap(True)
        self.where.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.view.setFont(QFont(LOG_FONT))
        buttons = QHBoxLayout()
        for label, handler in (("Refresh", self.refresh), ("Copy all", self._copy), ("Show in folder", self._folder), ("Save a copy…", self._save)):
            button = QPushButton(label)
            button.clicked.connect(handler)
            buttons.addWidget(button)
        buttons.addStretch(1)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        layout = QVBoxLayout(self)
        layout.addWidget(self.where)
        layout.addWidget(self.view, 1)
        layout.addLayout(buttons)
        self.refresh()

    def refresh(self):
        location = log.path()
        self.where.setText(f"Log file: <b>{html.escape(location)}</b>" if location else NO_LOG_FILE)
        self.view.setPlainText(log.text() or "(nothing has been logged yet)")
        self.view.moveCursor(QTextCursor.MoveOperation.End)

    def _copy(self):
        QGuiApplication.clipboard().setText(log.text())

    def _folder(self):
        if log.path():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(log.path()).parent)))

    def _save(self):
        target, _ = QFileDialog.getSaveFileName(self, "Save a copy of the log", "teamsleuth.log", "Log files (*.log);;All files (*)")
        if target:
            Path(norm_path(target)).write_text(log.text(), encoding="utf-8")


class AuditDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Audit trail")
        self.resize(AUDIT_WIDTH, AUDIT_HEIGHT)
        items = audit.entries()
        waiting = sum(1 for item in items if item["id"] is None)
        self.where = QLabel(
            f"{len(items):,} {'entry' if len(items) == 1 else 'entries'}, oldest first. Times are UTC."
            + (f" {waiting:,} will be written to the case file when it is saved." if waiting else "")
        )
        self.where.setWordWrap(True)
        self.table = QTableWidget(len(items), len(AUDIT_COLUMNS))
        self.table.setHorizontalHeaderLabels([title for title, _ in AUDIT_COLUMNS])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        for row, item in enumerate(items):
            for column, (_, field) in enumerate(AUDIT_COLUMNS):
                self.table.setItem(row, column, QTableWidgetItem(str(item[field] or "")))
        for column, width in enumerate(AUDIT_WIDTHS):
            self.table.setColumnWidth(column, width)
        self.table.scrollToBottom()
        self.items = items
        save = QPushButton("Save as CSV…")
        save.clicked.connect(self._save)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        buttons = QHBoxLayout()
        buttons.addWidget(save)
        buttons.addStretch(1)
        buttons.addWidget(close)
        layout = QVBoxLayout(self)
        layout.addWidget(self.where)
        layout.addWidget(self.table, 1)
        layout.addLayout(buttons)

    def _save(self):
        target, _ = QFileDialog.getSaveFileName(self, "Save the audit trail", "audit trail.csv", "CSV files (*.csv)")
        if target:
            write_csv(norm_path(target), [title for title, _ in AUDIT_COLUMNS], [[item[field] or "" for _, field in AUDIT_COLUMNS] for item in self.items])
            audit.record("Audit trail exported to CSV", f"{len(self.items):,} entries to {norm_path(target)}")


class VerifyDialog(QDialog):
    def __init__(self, parent, report):
        super().__init__(parent)
        self.setWindowTitle("Verify case")
        self.resize(LOG_WIDTH, VERIFY_HEIGHT)
        self.report = report
        self.headline = QLabel(f"<b>{'Every check passed.' if report.passed else 'At least one check failed.'}</b>")
        self.view = QPlainTextEdit(report.text())
        self.view.setReadOnly(True)
        self.view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.view.setFont(QFont(LOG_FONT))
        buttons = QHBoxLayout()
        for label, handler in (("Copy", lambda: QGuiApplication.clipboard().setText(report.text())), ("Save a copy…", self._save)):
            button = QPushButton(label)
            button.clicked.connect(handler)
            buttons.addWidget(button)
        buttons.addStretch(1)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        layout = QVBoxLayout(self)
        layout.addWidget(self.headline)
        layout.addWidget(self.view, 1)
        layout.addLayout(buttons)

    def _save(self):
        target, _ = QFileDialog.getSaveFileName(self, "Save the result", "verification.txt", "Text files (*.txt);;All files (*)")
        if target:
            Path(norm_path(target)).write_text(self.report.text() + "\n", encoding="utf-8", newline="\n")


class ReportDialog(QDialog):
    def __init__(self, parent, store):
        super().__init__(parent)
        self.setWindowTitle("Report of tagged items")
        self.setMinimumWidth(DERIVE_DIALOG_WIDTH)
        self.store = store
        self.tag_list = QListWidget()
        self.tag_list.setFixedHeight(LIST_HEIGHT)
        for name in store.names:
            count = store.count(name)
            item = QListWidgetItem(f"{name}  ({count:,} {'item' if count == 1 else 'items'})")
            item.setData(NAME_ROLE, name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            wanted = name in store.selected if store.selected else True
            item.setCheckState(Qt.CheckState.Checked if wanted and count else Qt.CheckState.Unchecked)
            self.tag_list.addItem(item)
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
        for widget in (intro, self.tag_list, self.format, self.details, self.hashes, self.buttons):
            layout.addWidget(widget)
        self.tag_list.itemChanged.connect(self._update)
        self._update()

    def names(self):
        items = [self.tag_list.item(number) for number in range(self.tag_list.count())]
        return [item.data(NAME_ROLE) for item in items if item.checkState() == Qt.CheckState.Checked]

    def kind(self):
        return self.format.currentData()

    def _update(self, *_):
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(any(self.store.count(name) for name in self.names()))


class DeriveDialog(QDialog):
    def __init__(self, parent, store, case, mode):
        super().__init__(parent)
        title, intro, note, self.heading, self.extra_heading = DERIVE_TEXTS[mode]
        self.setWindowTitle(title)
        self.setMinimumWidth(DERIVE_DIALOG_WIDTH)
        self.store, self.case, self.mode = store, case, mode
        self.sizes = derive.sizes(case)
        self.plan = None
        self.tag_list = QListWidget()
        self.tag_list.setFixedHeight(LIST_HEIGHT)
        for name in store.names:
            item = QListWidgetItem(f"{name}  ({store.count(name):,} {'item' if store.count(name) == 1 else 'items'})")
            item.setData(NAME_ROLE, name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if name in store.selected else Qt.CheckState.Unchecked)
            self.tag_list.addItem(item)
        self.match = QComboBox()
        self.match.addItems(MATCH_MODES)
        self.match.setCurrentIndex(int(store.match_all))
        self.messages = QCheckBox("Also include the messages of the exported conversations")
        self.records = QCheckBox("Include the raw records the exported items were built from (they can hold other items too)")
        self.preview = QLabel()
        self.preview.setTextFormat(Qt.TextFormat.RichText)
        self.preview.setWordWrap(True)
        self.notes = QLabel(note)
        self.notes.setWordWrap(True)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Choose where to save…")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        intro_label = QLabel(intro)
        intro_label.setWordWrap(True)
        layout.addWidget(intro_label)
        layout.addWidget(self.tag_list)
        layout.addWidget(self.match)
        if mode == derive.EXPORT:
            layout.addWidget(self.messages)
            layout.addWidget(self.records)
        layout.addWidget(self.preview)
        layout.addWidget(self.notes)
        layout.addWidget(self.buttons)
        self.tag_list.itemChanged.connect(self._update)
        self.match.currentIndexChanged.connect(self._update)
        self.messages.toggled.connect(self._update)
        self.records.toggled.connect(self._update)
        self._update()

    def names(self):
        items = [self.tag_list.item(number) for number in range(self.tag_list.count())]
        return [item.data(NAME_ROLE) for item in items if item.checkState() == Qt.CheckState.Checked]

    def match_all(self):
        return self.match.currentIndex() == 1

    def _update(self, *_):
        names = self.names()
        keys = derive.matching_keys(self.store.items, names, self.match_all())
        self.plan = derive.plan(self.case, keys, self.mode, names, self.match_all(), self.messages.isChecked(), self.records.isChecked())
        lines = self.plan.lines(self.sizes)
        rows = "".join(f"<tr><td>{title}</td><td align='right'>{picked:,}</td><td align='right'>{extra:,}</td></tr>" for title, picked, extra in lines)
        self.preview.setText(
            f"<table cellpadding='3'><tr><th align='left'>{self.heading}</th><th>Tagged</th><th>{self.extra_heading}</th></tr>{rows}</table>"
            if lines
            else "No items carry the ticked tags."
        )
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(self.plan.total()))
