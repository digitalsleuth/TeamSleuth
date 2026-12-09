"""A bar for choosing a range of dates, and the dialog that asks for a range before exporting PDFs."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PyQt6.QtCore import QDateTime, QTimer, pyqtSignal
from PyQt6.QtWidgets import QCheckBox, QDateTimeEdit, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from teamsleuth import zone
from teamsleuth.gui.fonts import scaled

DATE_FORMAT = "yyyy-MM-dd"
TIME_FORMAT = "yyyy-MM-dd HH:mm:ss"
START_OF_DAY, END_OF_DAY = " 00:00:00", " 23:59:59"
APPLY_DELAY_MS = 300
TITLE = "Date range:"
TIME_TIP = "Tick to give the times to the second. Otherwise the range covers whole days: from the start of the first day to the end of the last."
FROM_TIP = "Only rows at or after this date"
TO_TIP = "Only rows at or before this date (the whole of it, unless times are included)"
SPAN = "Rows run from {first} to {last}."
BACKWARDS = "“From” is after “To”, so no row can match."
NO_TIMES = "No row has a time in this column."
SPAN_TITLE = "Export PDF"
SPAN_INTRO = (
    "Leave both dates off for the whole conversation. Switch on <b>From</b>, <b>To</b> or both to export only the messages "
    "sent between those dates, in the time zone shown."
)
SPAN_COUNT = "{inside:,} of {total:,} messages are in the range."
SPAN_NONE = "No message is in the range."
SPAN_WIDTH = 760


class RangeBar(QWidget):
    changed = pyqtSignal(str, str)

    def __init__(self, span: Callable[[], tuple[str, str] | None], parent: QWidget | None = None) -> None:
        """Build the bar; span gives the first and last times the rows run between, or None."""
        super().__init__(parent)
        self.span = span
        self.starts, self.ends = QCheckBox("From"), QCheckBox("To")
        self.first, self.last = QDateTimeEdit(), QDateTimeEdit()
        self.with_time = QCheckBox("Include time")
        self.hint = QLabel()
        self.clear_button = QPushButton("Clear range")
        for box, edit, tip in ((self.starts, self.first, FROM_TIP), (self.ends, self.last, TO_TIP)):
            edit.setCalendarPopup(True)
            edit.setEnabled(False)
            edit.setToolTip(tip)
            box.setToolTip(tip)
            box.toggled.connect(lambda on, box=box: self._toggled(box, on))
            edit.dateTimeChanged.connect(self._soon)
        self.with_time.setToolTip(TIME_TIP)
        self.with_time.toggled.connect(self._format)
        self.clear_button.clicked.connect(lambda _=False: self.clear())
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(APPLY_DELAY_MS)
        self.timer.timeout.connect(self._announce)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        title = QLabel(f"<b>{TITLE}</b>")
        for widget in (title, self.starts, self.first, self.ends, self.last, self.with_time, self.clear_button):
            layout.addWidget(widget)
        layout.addWidget(self.hint, 1)
        self._format()
        self.clear_button.setEnabled(False)

    def _format(self, *_: Any) -> None:
        """Show the dates with or without times."""
        text = TIME_FORMAT if self.with_time.isChecked() else DATE_FORMAT
        self.first.setDisplayFormat(text)
        self.last.setDisplayFormat(text)
        self._soon()

    def _toggled(self, box: QCheckBox, on: bool) -> None:
        """Switch one end of the range on or off, starting at the end of the span."""
        edit = self.first if box is self.starts else self.last
        edit.setEnabled(on)
        found = self.span()
        if on and found:
            edit.blockSignals(True)
            edit.setDateTime(QDateTime.fromString(found[0 if box is self.starts else 1][: len(TIME_FORMAT)], TIME_FORMAT))
            edit.blockSignals(False)
        self._soon()

    def _soon(self, *_: Any) -> None:
        """Announce the range shortly, once the user stops changing it."""
        self.timer.start()

    def bounds(self) -> tuple[str, str]:
        """Give the start and end of the range, or empty texts for an end that is off."""
        whole = not self.with_time.isChecked()

        def text(edit: QDateTimeEdit, edge: str) -> str:
            """Give the time of an edit, with the start or end of its day if only days count."""
            return edit.dateTime().toString(DATE_FORMAT) + edge if whole else edit.dateTime().toString(TIME_FORMAT)

        return (text(self.first, START_OF_DAY) if self.starts.isChecked() else ""), (text(self.last, END_OF_DAY) if self.ends.isChecked() else "")

    def _announce(self) -> None:
        """Show a hint about the range and send it."""
        first, last = self.bounds()
        found = self.span()
        self.clear_button.setEnabled(bool(first or last))
        if first and last and first > last:
            self.hint.setText(BACKWARDS)
        else:
            self.hint.setText(SPAN.format(first=found[0], last=found[1]) if found else NO_TIMES)
        self.changed.emit(first, last)

    def active(self) -> bool:
        """Tell whether either end of the range is on."""
        return self.starts.isChecked() or self.ends.isChecked()

    def clear(self, announce: bool = True) -> None:
        """Switch both ends off."""
        for box in (self.starts, self.ends):
            box.blockSignals(True)
            box.setChecked(False)
            box.blockSignals(False)
        for edit in (self.first, self.last):
            edit.setEnabled(False)
        self.timer.stop()
        self.clear_button.setEnabled(False)
        self.hint.setText("")
        if announce:
            self.changed.emit("", "")


class SpanDialog(QDialog):
    def __init__(self, parent: QWidget | None, span: Callable[[], tuple[str, str] | None], count: Callable[[str, str], tuple[int, int]]) -> None:
        """Build the dialog; count gives how many messages are inside a range and how many there are."""
        super().__init__(parent)
        self.setWindowTitle(SPAN_TITLE)
        self.setMinimumWidth(scaled(SPAN_WIDTH))
        self.count = count
        intro = QLabel(SPAN_INTRO)
        intro.setWordWrap(True)
        self.bar = RangeBar(span)
        self.summary = QLabel()
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Choose folder…")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        for widget in (intro, self.bar, self.summary, self.buttons):
            layout.addWidget(widget)
        self.bar.changed.connect(self._update)
        self._update()

    def bounds(self) -> tuple[str, str]:
        """Give the chosen range."""
        return self.bar.bounds()

    def _update(self, *_: Any) -> None:
        """Show how many messages are in the range."""
        first, last = self.bounds()
        inside, total = self.count(zone.to_utc(first) if first else "", zone.to_utc(last) if last else "")
        self.summary.setText(SPAN_COUNT.format(inside=inside, total=total) if inside else SPAN_NONE)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(inside))
