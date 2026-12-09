"""Lets the user reorder, hide and resize the columns of a table, and remembers the layout."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import Any

from PyQt6.QtCore import QObject, QPoint, Qt, QTimer
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import QTableView

from teamsleuth.gui.tagging import StickyMenu
from teamsleuth.scheme import settings

SAVE_DELAY_MS = 400
KEY_PREFIX = "columns/"


class ColumnControl(QObject):
    def __init__(self, table: QTableView, key: str | None = None, reset_widths: Callable[[], Any] | None = None, tail: int | None = None, before_tail: int | None = None) -> None:
        """Take control of a table's header, and restore a saved layout if there is a key."""
        super().__init__(table)
        self.table = table
        self.key: Any = key
        self.reset_widths = reset_widths
        self.tail = tail
        self.header = table.horizontalHeader()
        self.header.setSectionsMovable(True)
        self.header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.header.customContextMenuRequested.connect(self._menu)
        self.header.sectionMoved.connect(lambda *_: self._stretch())
        if tail is not None and self.header.count() > 1:
            self.header.moveSection(self.header.visualIndex(tail), self.header.count() - 1)
            if before_tail is not None and self.header.count() > 2:
                self.header.moveSection(self.header.visualIndex(before_tail), self.header.count() - 2)
        self._stretch()
        self.default = self._layout()
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(SAVE_DELAY_MS)
        self.timer.timeout.connect(self._save)
        if key:
            self._restore()
            self.header.sectionMoved.connect(lambda *_: self.timer.start())
            self.header.sectionResized.connect(lambda *_: self.timer.start())

    def shown(self) -> list[int]:
        """List the visible columns in the order shown."""
        order = [self.header.logicalIndex(visual) for visual in range(self.header.count())]
        return [logical for logical in order if not self.header.isSectionHidden(logical)]

    def _stretch(self) -> None:
        """Stretch the last visible column unless it is the tail column."""
        if self.tail is not None:
            self.header.setStretchLastSection(self.shown()[-1] != self.tail)

    def _layout(self) -> dict[str, Any]:
        """Describe the order, hidden columns and widths now."""
        shown = self.shown()
        skipped = {self.tail, shown[-1] if self.header.stretchLastSection() else None}
        return {
            "order": [self.header.logicalIndex(visual) for visual in range(self.header.count())],
            "hidden": [logical for logical in range(self.header.count()) if self.header.isSectionHidden(logical)],
            "widths": {str(logical): self.header.sectionSize(logical) for logical in shown if logical not in skipped},
        }

    def _restore(self) -> None:
        """Apply the saved layout, if there is a usable one."""
        text = settings().value(KEY_PREFIX + self.key, "", type=str)
        try:
            layout = json.loads(text) if text else None
            if not layout or sorted(layout["order"]) != list(range(self.header.count())):
                return
            for visual, logical in enumerate(layout["order"]):
                self.header.moveSection(self.header.visualIndex(logical), visual)
            for logical in layout["hidden"]:
                self.header.setSectionHidden(logical, True)
            for logical, width in layout["widths"].items():
                self.header.resizeSection(int(logical), width)
            self._stretch()
        except (ValueError, KeyError, TypeError):
            return

    def _save(self) -> None:
        """Save the layout, or forget it if it is the default."""
        store = settings()
        layout = self._layout()
        if layout == self.default:
            store.remove(KEY_PREFIX + self.key)
        else:
            store.setValue(KEY_PREFIX + self.key, json.dumps(layout, separators=(",", ":")))
        store.sync()

    def _menu(self, position: QPoint) -> None:
        """Show the menu that hides, shows and resets columns."""
        model = self.table.model()
        menu = StickyMenu(self.table)
        actions: list[QAction | None] = []
        for visual in range(self.header.count()):
            logical = self.header.logicalIndex(visual)
            action = menu.addAction(str(model.headerData(logical, Qt.Orientation.Horizontal)).replace("&", "&&"))
            action.setCheckable(True)
            action.setChecked(not self.header.isSectionHidden(logical))
            action.triggered.connect(lambda on, logical=logical: self._toggle(logical, on, actions))
            actions.append(action)
        self._guard(actions)
        menu.addSeparator()
        menu.addAction("Show all columns").triggered.connect(self.show_all)
        menu.addAction("Reset columns").triggered.connect(self.reset)
        menu.exec(self.header.mapToGlobal(position))

    def _guard(self, actions: Sequence[QAction | None]) -> None:
        """Keep the last visible column from being hidden."""
        checked = [action for action in actions if action.isChecked()]
        for action in actions:
            action.setEnabled(not (len(checked) == 1 and action.isChecked()))

    def _toggle(self, logical: int, show: bool, actions: Sequence[QAction | None]) -> None:
        """Show or hide a column."""
        self.header.setSectionHidden(logical, not show)
        self._stretch()
        self._guard(actions)
        self.timer.start()

    def show_all(self) -> None:
        """Show every column."""
        for logical in range(self.header.count()):
            self.header.setSectionHidden(logical, False)
        self._stretch()
        self.timer.start()

    def reset(self) -> None:
        """Show every column in the default order and width."""
        self.show_all()
        for visual, logical in enumerate(self.default["order"]):
            self.header.moveSection(self.header.visualIndex(logical), visual)
        self._stretch()
        if self.reset_widths:
            self.reset_widths()
        self.timer.start()
