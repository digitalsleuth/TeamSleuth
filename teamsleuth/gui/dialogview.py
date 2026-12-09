"""The dialogs that show the log, the audit trail, the result of verifying a case, and a hex view of a file."""

from __future__ import annotations

import html
from pathlib import Path
from typing import TYPE_CHECKING

from PyQt6.QtCore import QUrl, Qt
from PyQt6.QtGui import QDesktopServices, QGuiApplication, QTextCursor
from PyQt6.QtWidgets import QAbstractItemView, QDialog, QFileDialog, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget

from teamsleuth import audit, log
from teamsleuth.export import write_csv
from teamsleuth.gui.fonts import mono_font
from teamsleuth.gui.hexview import HexView
from teamsleuth.util import norm_path, path_of

if TYPE_CHECKING:
    from teamsleuth.verify import Report


LOG_WIDTH = 900
LOG_HEIGHT = 520
VERIFY_HEIGHT = 480
AUDIT_WIDTH = 1100
AUDIT_HEIGHT = 520
AUDIT_COLUMNS = (("Time (UTC)", "time"), ("User", "user"), ("Computer", "host"), ("Action", "action"), ("Detail", "detail"))
AUDIT_WIDTHS = (150, 110, 130, 200)
NO_LOG_FILE = "There is no log file yet. Messages are kept in memory and saved next to the case file as soon as there is one."
NARROW_TAGS_INTRO = "Takes out of the case every item that carries the ticked tags. The next step shows what goes with them before anything is changed."
NARROW_TAGS_BUTTON = "Continue…"


class LogDialog(QDialog):
    def __init__(self, parent: QWidget | None) -> None:
        """Build the dialog with the log and its buttons."""
        super().__init__(parent)
        self.setWindowTitle("Log")
        self.resize(LOG_WIDTH, LOG_HEIGHT)
        self.where = QLabel()
        self.where.setWordWrap(True)
        self.where.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.view.setFont(mono_font())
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

    def refresh(self) -> None:
        """Show the current log."""
        location = log.path()
        self.where.setText(f"Log file: <b>{html.escape(location)}</b>" if location else NO_LOG_FILE)
        self.view.setPlainText(log.text() or "(nothing has been logged yet)")
        self.view.moveCursor(QTextCursor.MoveOperation.End)

    def _copy(self) -> None:
        """Copy the log to the clipboard."""
        QGuiApplication.clipboard().setText(log.text())

    def _folder(self) -> None:
        """Open the folder of the log file."""
        if log.path():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(log.path()).parent)))

    def _save(self) -> None:
        """Ask where to save a copy of the log, and write it."""
        target, _ = QFileDialog.getSaveFileName(self, "Save a copy of the log", "teamsleuth.log", "Log files (*.log);;All files (*)")
        if target:
            Path(norm_path(target)).write_text(log.text(), encoding="utf-8")


class AuditDialog(QDialog):
    def __init__(self, parent: QWidget | None) -> None:
        """Build the dialog with a table of the audit trail."""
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

    def _save(self) -> None:
        """Ask where to save the audit trail as CSV, and write it."""
        target, _ = QFileDialog.getSaveFileName(self, "Save the audit trail", "audit trail.csv", "CSV files (*.csv)")
        if target:
            write_csv(norm_path(target), [title for title, _ in AUDIT_COLUMNS], [[item[field] or "" for _, field in AUDIT_COLUMNS] for item in self.items])
            audit.record("Audit trail exported to CSV", f"{len(self.items):,} entries to {norm_path(target)}")


class VerifyDialog(QDialog):
    def __init__(self, parent: QWidget | None, report: Report) -> None:
        """Build the dialog with the result of verifying a case."""
        super().__init__(parent)
        self.setWindowTitle("Verify case")
        self.resize(LOG_WIDTH, VERIFY_HEIGHT)
        self.report = report
        self.headline = QLabel(f"<b>{'Every check passed.' if report.passed else 'At least one check failed.'}</b>")
        self.view = QPlainTextEdit(report.text())
        self.view.setReadOnly(True)
        self.view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.view.setFont(mono_font())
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

    def _save(self) -> None:
        """Ask where to save the result as text, and write it."""
        target, _ = QFileDialog.getSaveFileName(self, "Save the result", "verification.txt", "Text files (*.txt);;All files (*)")
        if target:
            Path(norm_path(target)).write_text(self.report.text() + "\n", encoding="utf-8", newline="\n")


class HexDialog(QDialog):
    def __init__(self, parent: QWidget | None, path: str | Path) -> None:
        """Build the dialog with a hex view of a file."""
        super().__init__(parent)
        self.setWindowTitle(f"Hex view — {path_of(path).name}")
        self.resize(LOG_WIDTH, VERIFY_HEIGHT)
        self.hex = HexView()
        try:
            self.hex.open(path)
        except OSError as error:
            self.hex.info.setText(f"Cannot read the file: {html.escape(str(error))}")
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(close)
        layout = QVBoxLayout(self)
        layout.addWidget(self.hex, 1)
        layout.addLayout(buttons)

    def done(self, result: int) -> None:
        """Close the file before the dialog closes."""
        self.hex.release()
        super().done(result)
