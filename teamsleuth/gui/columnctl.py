import json

from PyQt6.QtCore import QObject, Qt, QTimer

from teamsleuth.gui.tagging import StickyMenu
from teamsleuth.scheme import settings

SAVE_DELAY_MS = 400
KEY_PREFIX = "columns/"


class ColumnControl(QObject):
    def __init__(self, table, key=None, reset_widths=None, tail=None, before_tail=None):
        super().__init__(table)
        self.table = table
        self.key = key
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

    def shown(self):
        order = [self.header.logicalIndex(visual) for visual in range(self.header.count())]
        return [logical for logical in order if not self.header.isSectionHidden(logical)]

    def _stretch(self):
        if self.tail is not None:
            self.header.setStretchLastSection(self.shown()[-1] != self.tail)

    def _layout(self):
        shown = self.shown()
        skipped = {self.tail, shown[-1] if self.header.stretchLastSection() else None}
        return {
            "order": [self.header.logicalIndex(visual) for visual in range(self.header.count())],
            "hidden": [logical for logical in range(self.header.count()) if self.header.isSectionHidden(logical)],
            "widths": {str(logical): self.header.sectionSize(logical) for logical in shown if logical not in skipped},
        }

    def _restore(self):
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

    def _save(self):
        store = settings()
        layout = self._layout()
        if layout == self.default:
            store.remove(KEY_PREFIX + self.key)
        else:
            store.setValue(KEY_PREFIX + self.key, json.dumps(layout, separators=(",", ":")))
        store.sync()

    def _menu(self, position):
        model = self.table.model()
        menu = StickyMenu(self.table)
        actions = []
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

    def _guard(self, actions):
        checked = [action for action in actions if action.isChecked()]
        for action in actions:
            action.setEnabled(not (len(checked) == 1 and action.isChecked()))

    def _toggle(self, logical, show, actions):
        self.header.setSectionHidden(logical, not show)
        self._stretch()
        self._guard(actions)
        self.timer.start()

    def show_all(self):
        for logical in range(self.header.count()):
            self.header.setSectionHidden(logical, False)
        self._stretch()
        self.timer.start()

    def reset(self):
        self.show_all()
        for visual, logical in enumerate(self.default["order"]):
            self.header.moveSection(self.header.visualIndex(logical), visual)
        self._stretch()
        if self.reset_widths:
            self.reset_widths()
        self.timer.start()
