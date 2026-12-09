"""A per-column value filter and the dialog in which it is chosen."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout, QWidget

from teamsleuth.gui.datetree import DateTree, is_stamp

DIALOG_SIZE = (520, 520)
VALUE_SHOWN = 120
DESCRIBED = 40
EMPTY_VALUE = "(empty)"
CONTAINS_HINT = "Optional: the value must also contain this text (not case-sensitive). For dates, type part of one, such as 2026-09."


@dataclass(frozen=True)
class ColumnFilter:
    only: frozenset[str] | None = None
    hide: frozenset[str] = frozenset()
    contains: str = ""

    def accepts(self, text: str) -> bool:
        """Tell whether a value passes the filter."""
        if self.only is not None and text not in self.only:
            return False
        return text not in self.hide and (not self.contains or self.contains.lower() in text.lower())

    def active(self) -> bool:
        """Tell whether the filter removes anything."""
        return self.only is not None or bool(self.hide) or bool(self.contains)

    def describe(self) -> str:
        """Describe the filter in words."""
        parts = [f"contains “{self.contains}”"] if self.contains else []
        if self.only is not None:
            parts.append(f"is “{_short(next(iter(self.only)))}”" if len(self.only) == 1 else f"is one of {len(self.only):,} values")
        if self.hide:
            parts.append(f"is not “{_short(next(iter(self.hide)))}”" if len(self.hide) == 1 else f"excludes {len(self.hide):,} values")
        return " and ".join(parts)


def _short(value: str | None) -> str:
    """Shorten a value for a description."""
    text = value or EMPTY_VALUE
    return text if len(text) <= DESCRIBED else f"{text[: DESCRIBED - 1]}…"


class ColumnFilterDialog(QDialog):
    def __init__(self, parent: QWidget | None, title: str, values: Sequence[str], current: ColumnFilter | None = None, dates: bool = False) -> None:
        """Build the dialog with a list or a date tree of the values."""
        super().__init__(parent)
        self.setWindowTitle(f"Filter: {title}")
        self.resize(*DIALOG_SIZE)
        self.removed = False
        current = current or ColumnFilter()
        self.hidden_elsewhere = current.hide - frozenset(values)
        self.contains = QLineEdit(current.contains)
        self.contains.setPlaceholderText("Contains…")
        self.contains.setClearButtonEnabled(True)
        hint = QLabel(CONTAINS_HINT)
        hint.setWordWrap(True)
        self.find: Any = QLineEdit()  # type: ignore[method-assign, assignment]
        self.find.setPlaceholderText("Find in the list of values…")
        self.find.setClearButtonEnabled(True)
        counts = Counter(values)
        self.values = sorted(counts, key=str.lower)

        def wanted(value: str) -> bool:
            """Tell whether a value is ticked at the start."""
            return (current.only is None or value in current.only) and value not in current.hide

        self.tree = DateTree(values, wanted) if dates and any(is_stamp(value) for value in values) else None
        self.listing = QListWidget()
        self.listing.setUniformItemSizes(True)
        if not self.tree:
            for value in self.values:
                item = QListWidgetItem(f"{(value or EMPTY_VALUE)[:VALUE_SHOWN]}  ({counts[value]:,})")
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked if wanted(value) else Qt.CheckState.Unchecked)
                self.listing.addItem(item)
        self.find.textChanged.connect(self._narrow)
        layout = QVBoxLayout(self)
        shown = (self.contains, hint, self.tree) if self.tree else (self.contains, hint, self.find, self.listing)
        for widget in shown:
            layout.addWidget(widget)
        picks = QHBoxLayout()
        for label, state in (("Tick all listed", Qt.CheckState.Checked), ("Untick all listed", Qt.CheckState.Unchecked)):
            button = QPushButton(label)
            button.clicked.connect(lambda _=False, state=state: self._tick(state))
            picks.addWidget(button)
        picks.addStretch(1)
        layout.addLayout(picks)
        buttons = QHBoxLayout()
        remove = QPushButton("Remove filter")
        remove.clicked.connect(self._remove)
        buttons.addWidget(remove)
        buttons.addStretch(1)
        for label, slot in (("Apply", self.accept), ("Cancel", self.reject)):
            button = QPushButton(label)
            button.clicked.connect(slot)
            button.setDefault(label == "Apply")
            buttons.addWidget(button)
        layout.addLayout(buttons)

    def _narrow(self, text: str) -> None:
        """Hide the values that do not contain the typed text."""
        for number, value in enumerate(self.values):
            self.listing.item(number).setHidden(text.lower() not in (value or EMPTY_VALUE).lower())

    def _tick(self, state: Qt.CheckState) -> None:
        """Tick or untick every listed value."""
        if self.tree:
            self.tree.tick_all(state)
            return
        for number in range(self.listing.count()):
            if not self.listing.item(number).isHidden():
                self.listing.item(number).setCheckState(state)

    def _remove(self) -> None:
        """Close the dialog with the filter removed."""
        self.removed = True
        self.accept()

    def result_filter(self) -> ColumnFilter:
        """Build the filter the dialog now describes."""
        if self.removed:
            return ColumnFilter()
        if self.tree:
            ticked = self.tree.ticked_values()
        else:
            ticked = frozenset(value for number, value in enumerate(self.values) if self.listing.item(number).checkState() == Qt.CheckState.Checked)
        unticked = frozenset(self.values) - ticked
        if not unticked:
            return ColumnFilter(hide=self.hidden_elsewhere, contains=self.contains.text())
        if len(unticked) < len(ticked):
            return ColumnFilter(hide=unticked | self.hidden_elsewhere, contains=self.contains.text())
        return ColumnFilter(only=ticked, contains=self.contains.text())
