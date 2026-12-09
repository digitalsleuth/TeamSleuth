"""A tree of dates, grouped by year, month, day, hour and minute, whose branches can be ticked."""

from __future__ import annotations

import calendar
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from typing import Any

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QTreeWidget, QTreeWidgetItem, QWidget

from teamsleuth import zone

KEY_ROLE = Qt.ItemDataRole.UserRole
OTHER = "(other)"
EMPTY_TIME = "(empty)"
CUTS = (4, 7, 10, 13, 16)
LEAF = len(CUTS)


def is_stamp(value: str) -> bool:
    """Tell whether a value is a time stamp."""
    return bool(zone.STAMP_RE.match(value))


def key_at(value: str, level: int) -> str:
    """Give the branch a value belongs to at a level of the tree."""
    return (value[: CUTS[level]] if level < LEAF else value) if is_stamp(value) else OTHER


def other_key(value: str) -> str:
    """Give the key of a value that is not a time stamp."""
    return f"{OTHER}\x00{value}"


def label_of(key: str, level: int) -> str:
    """Give the text of a branch at a level of the tree."""
    if level == 0:
        return key
    if level == 1:
        month = int(key[5:7])
        return f"{key[5:7]}  {calendar.month_name[month]}" if 1 <= month <= 12 else key[5:7]
    if level == 2:
        return key[8:10]
    if level == 3:
        return f"{key[11:13]}:00"
    if level == 4:
        return key[11:16]
    return key[11:]


class DateTree(QTreeWidget):
    def __init__(self, values: Iterable[str], ticked: Callable[[str], bool], parent: QWidget | None = None) -> None:
        """Build the top level of the tree for some values, with those that pass ticked ticked."""
        super().__init__(parent)
        self.counts = Counter(values)
        self.values = sorted(self.counts)
        self.ticked = {value for value in self.values if ticked(value)}
        self.members: defaultdict[str, list[str]] = defaultdict(list)
        self.totals: Counter[str] = Counter()
        for value in self.values:
            keys = [key_at(value, level) for level in range(LEAF + 1)] if is_stamp(value) else [OTHER, other_key(value)]
            for key in keys:
                self.members[key].append(value)
                self.totals[key] += self.counts[value]
        self.refreshing = False
        self.setHeaderHidden(True)
        self.setUniformRowHeights(True)
        for key in sorted(key for key in self.members if len(key) == CUTS[0]) + ([OTHER] if OTHER in self.members else []):
            self._add(self.invisibleRootItem(), key, 0)
        self._refresh()
        self.itemExpanded.connect(self._opened)
        self.itemChanged.connect(self._clicked)

    def _children_of(self, key: str, level: int) -> list[tuple[str, int]]:
        """List the keys and levels of the branches under a branch."""
        if key == OTHER:
            return [(other_key(value), LEAF) for value in self.members[OTHER]]
        return [(found, level + 1) for found in sorted({key_at(value, level + 1) for value in self.members[key]})]

    def _add(self, parent: QTreeWidgetItem | None, key: str, level: int) -> QTreeWidgetItem:
        """Add a branch under a parent."""
        item = QTreeWidgetItem(parent)
        if key == OTHER:
            text = OTHER
        elif key.startswith(OTHER + "\x00"):
            text = key.split("\x00", 1)[1] or EMPTY_TIME
        else:
            text = label_of(key, level)
        item.setText(0, f"{text}  ({self.totals[key]:,})")
        item.setData(0, KEY_ROLE, (key, level))
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(0, Qt.CheckState.Unchecked)
        if level < LEAF:
            item.addChild(QTreeWidgetItem())
        return item

    def _opened(self, item: QTreeWidgetItem) -> None:
        """Fill in the branches of an opened branch."""
        found = item.data(0, KEY_ROLE)
        if found is None or item.childCount() != 1 or item.child(0).data(0, KEY_ROLE) is not None:
            return
        item.takeChild(0)
        self.refreshing = True
        for key, level in self._children_of(*found):
            self._add(item, key, level)
        self.refreshing = False
        self._refresh(item)

    def _state(self, key: str) -> Qt.CheckState:
        """Give the tick state of a branch from the values under it."""
        members = self.members[key]
        count = sum(1 for value in members if value in self.ticked)
        if not count:
            return Qt.CheckState.Unchecked
        return Qt.CheckState.Checked if count == len(members) else Qt.CheckState.PartiallyChecked

    def _refresh(self, start: QTreeWidgetItem | None = None) -> None:
        """Set the tick state of the branches that have been added."""
        self.refreshing = True
        stack: list[Any]
        stack =[start] if start is not None else [self.topLevelItem(number) for number in range(self.topLevelItemCount())]
        while stack:
            item = stack.pop()
            found = item.data(0, KEY_ROLE)
            if found is not None:
                item.setCheckState(0, self._state(found[0]))
                stack.extend(item.child(number) for number in range(item.childCount()))
        self.refreshing = False

    def _clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        """Tick or untick the values under a branch the user clicked."""
        found = item.data(0, KEY_ROLE)
        if self.refreshing or found is None:
            return
        members = self.members[found[0]]
        if item.checkState(0) == Qt.CheckState.Unchecked:
            self.ticked.difference_update(members)
        else:
            self.ticked.update(members)
        self._refresh()

    def tick_all(self, state: Qt.CheckState) -> None:
        """Tick or untick every value."""
        self.ticked = set(self.values) if state == Qt.CheckState.Checked else set()
        self._refresh()

    def ticked_values(self) -> frozenset[str]:
        """Give the values that are ticked."""
        return frozenset(self.ticked)
