import re

from PyQt6.QtCore import QTimer, Qt, QUrl
from PyQt6.QtGui import QAction, QColor, QGuiApplication, QImage, QKeySequence, QPainter, QPalette, QShortcut, QTextDocument
from PyQt6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSplitter,
    QStyle,
    QTableView,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from teamsleuth import audit, zone
from teamsleuth.export import write_csv
from teamsleuth.gui.columnctl import ColumnControl
from teamsleuth.gui.models import FilterProxy, RowsModel
from teamsleuth.gui.tagging import TagBubbleDelegate, dots_width, fill_tag_menu
from teamsleuth.render import CORNER_RADIUS, DEFAULT_COLORS, cell, note_html
from teamsleuth.util import norm_path

SEARCH_DELAY_MS = 250
STATE_FILTERS = (
    ("All record states", None),
    ("Current only", {"current"}),
    ("Historical / deleted only", {"historical", "deleted", "tombstone"}),
    ("Current + deleted", {"current", "deleted"}),
)
FILTER_ALL, FILTER_CURRENT, FILTER_HISTORY, FILTER_CURRENT_DELETED = range(4)
DEFAULT_WIDTH = 120
CORNER_SCALE = 4
BUBBLE_RE = re.compile(r"bubble://(tl|tr|bl|br)/([0-9a-fA-F]{6})(?:/(\d+))?")
BUBBLE_OTHER_MIX = 0.10
BUBBLE_ME_MIX = 0.30
CHIP_MIX = 0.06
HEADER_MIX = 0.10
HEADER_HOVER_MIX = 0.24
COPY_WITH_HEADERS = "Ctrl+Shift+C"
TAGS_TITLE = "Tags"
TAGS_WIDTH = 150
NOTE_TITLE = "Note"
NOTE_WIDTH = 200


def _blend(first, second, amount):
    return QColor.fromRgbF(
        first.redF() * (1 - amount) + second.redF() * amount,
        first.greenF() * (1 - amount) + second.greenF() * amount,
        first.blueF() * (1 - amount) + second.blueF() * amount,
    ).name()


def colors_from_palette(palette):
    roles = QPalette.ColorRole
    base, text, accent = palette.color(roles.Base), palette.color(roles.Text), palette.color(roles.Link)
    return {
        "text": text.name(),
        "dim": palette.color(roles.PlaceholderText).name(),
        "accent": accent.name(),
        "warn": "#cc7a00",
        "bad": "#d13438",
        "panel": palette.color(roles.AlternateBase).name(),
        "bubble_other": _blend(base, text, BUBBLE_OTHER_MIX),
        "bubble_me": _blend(base, accent, BUBBLE_ME_MIX),
        "chip": _blend(base, accent, CHIP_MIX),
        "header": _blend(base, text, HEADER_MIX),
        "header_hover": _blend(base, text, HEADER_HOVER_MIX),
    }


class TablePage(QWidget):
    def __init__(
        self,
        columns,
        detail=None,
        default_filter=0,
        orientation=Qt.Orientation.Vertical,
        search_hook=None,
        actions=(),
        extra_widgets=(),
        stateful=True,
        multi_actions=(),
        tags=None,
        tag_scope=None,
        layout_key=None,
        key_of=None,
        tags_column=None,
        parent=None,
    ):
        super().__init__(parent)
        self.tags = tags if tag_scope else None
        self.tag_scope = tag_scope
        self.key_of = key_of
        self.keys = {}
        self.bubble_store = None
        self.tags_pinned = False
        self.fitting = False
        self.filter_stale = False
        if self.tags:
            columns = [(TAGS_TITLE, self._tag_label, TAGS_WIDTH), (NOTE_TITLE, self._note_text, NOTE_WIDTH), *columns]
        self.columns = columns
        self.detail = detail
        self.colors = dict(DEFAULT_COLORS)
        self.actions = list(actions)
        self.multi_actions = list(multi_actions)
        self.model = RowsModel(columns, search_hook=search_hook)
        self.proxy = FilterProxy(self)
        self.proxy.setSourceModel(self.model)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter rows — matches text in any column…")
        self.search.setClearButtonEnabled(True)
        self.states = QComboBox()
        for label, _ in STATE_FILTERS:
            self.states.addItem(label)
        self.states.setCurrentIndex(default_filter)
        self.count = QLabel()
        self.export = QPushButton("Export CSV…")
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.detail_stale = False
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableView.SelectionMode.ExtendedSelection)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._menu)
        for keys, header in ((QKeySequence.StandardKey.Copy, False), (QKeySequence(COPY_WITH_HEADERS), True)):
            shortcut = QShortcut(keys, self.table)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(lambda header=header: self.copy_rows(self.selected_rows(), header))
        self.view = QTextBrowser()
        self.view.setOpenLinks(False)
        bar = QHBoxLayout()
        bar.addWidget(self.search, 1)
        bar.addWidget(self.states)
        for widget in extra_widgets:
            bar.addWidget(widget)
        bar.addWidget(self.count)
        if self.tags:
            self.tag_button = QPushButton("Tag")
            self.tag_button.setToolTip("Tag the selected rows (Ctrl / Shift-click to select several)")
            self.tag_menu = QMenu(self.tag_button)
            self.tag_menu.aboutToShow.connect(self._fill_tag_menu)
            self.tag_button.setMenu(self.tag_menu)
            bar.addWidget(self.tag_button)
        bar.addWidget(self.export)
        splitter = QSplitter(orientation)
        splitter.addWidget(self.table)
        splitter.addWidget(self.view)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        self.splitter = splitter
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addLayout(bar)
        layout.addWidget(splitter, 1)
        self.states.setVisible(stateful)
        self.view.setVisible(detail is not None)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(SEARCH_DELAY_MS)
        self.timer.timeout.connect(self._apply_text)
        self.search.textChanged.connect(lambda _: self.timer.start())
        self.states.currentIndexChanged.connect(self._apply_state)
        self.export.clicked.connect(self.export_csv)
        self.table.selectionModel().currentRowChanged.connect(self._selected)
        self.proxy.set_states(STATE_FILTERS[default_filter][1])
        self.apply_widths()
        self.column_control = ColumnControl(self.table, layout_key or tag_scope, self.apply_widths, 0 if self.tags else tags_column, 1 if self.tags else None)
        if self.tags:
            self.show_bubbles(self.tags, self._tag_names)
            self.tags.changed.connect(self._tags_changed)
            self.tags.note_changed.connect(self._note_changed)
            self.tags.filter_changed.connect(self._filter_changed)
            self.proxy.set_tag_filter(self._tag_accepts if self.tags.selected else None)

    def _tag_label(self, row):
        return self.tags.label(self.keys.get(id(row)))

    def _tag_names(self, row):
        return self.tags.names_for(self.keys.get(id(row)))

    def _note_text(self, row):
        return " ".join(self.tags.note(self.keys.get(id(row))).split())

    def _note_changed(self, key):
        row = self.current_row()
        if row is not None and self.keys.get(id(row)) == key:
            self._selected(self.table.currentIndex())

    def show_bubbles(self, store, names_of):
        self.bubble_store = store
        self.model.names_of = names_of
        self.table.setItemDelegateForColumn(0, TagBubbleDelegate(store, self.table))
        header = self.table.horizontalHeader()
        header.sectionResized.connect(self._tags_resized)
        header.sectionHandleDoubleClicked.connect(self._tags_double_clicked)
        store.changed.connect(self.fit_tags)
        self.fit_tags()

    def _tags_resized(self, logical, _old, _new):
        if logical == 0 and not self.fitting:
            self.tags_pinned = True
            self.fit_tags()

    def _tags_double_clicked(self, logical):
        if logical == 0:
            self.tags_pinned = False
            self.fit_tags()

    def tag_sizes(self):
        header = self.table.horizontalHeader()
        style = header.style()
        title = (
            header.fontMetrics().horizontalAdvance(self.columns[0][0])
            + 3 * style.pixelMetric(QStyle.PixelMetric.PM_HeaderMargin, None, header)
            + style.pixelMetric(QStyle.PixelMetric.PM_HeaderMarkSize, None, header)
        )
        return title, max((len(names) for names in map(self.model.names_of, self.model.rows) if names), default=0)

    def fit_tags(self):
        header = self.table.horizontalHeader()
        if self.bubble_store is None or header.isSectionHidden(0):
            return
        title, most = self.tag_sizes()
        smallest = max(title, dots_width(most))
        wanted = max(smallest, header.sectionSize(0)) if self.tags_pinned else smallest
        if header.sectionSize(0) != wanted:
            self.fitting = True
            header.resizeSection(0, wanted)
            self.fitting = False

    def _tag_accepts(self, row):
        key = self.keys.get(id(row))
        return key is not None and self.tags.matches(key)

    def _tags_changed(self):
        self.model.searchable = {}
        self.model.ranks = {}
        if self.model.rowCount():
            self.model.dataChanged.emit(self.model.index(0, 0), self.model.index(self.model.rowCount() - 1, 1))
        if self.tags.selected:
            self.proxy.invalidateFilter()
            self._update_count()

    def _filter_changed(self):
        if self.isVisible():
            self._apply_tag_filter()
        else:
            self.filter_stale = True

    def showEvent(self, event):
        super().showEvent(event)
        if not self.table.isSortingEnabled():
            self.table.setSortingEnabled(True)
        if self.filter_stale:
            self._apply_tag_filter()
        if self.detail_stale:
            self._selected(self.table.currentIndex())

    def _apply_tag_filter(self):
        self.filter_stale = False
        self.proxy.set_tag_filter(self._tag_accepts if self.tags.selected else None)
        self._update_count()
        if self.proxy.rowCount():
            self.table.selectRow(0)
        else:
            self.view.clear()

    def selected_keys(self, fallback=None):
        keys = [self.keys[id(row)] for row in self.selected_rows() if id(row) in self.keys]
        return keys or ([self.keys[id(fallback)]] if fallback is not None and id(fallback) in self.keys else [])

    def _fill_tag_menu(self):
        self.tag_menu.clear()
        keys = self.selected_keys()
        if keys:
            fill_tag_menu(self.tag_menu, self.tags, keys, self)
        else:
            self.tag_menu.addAction("Select one or more rows first").setEnabled(False)

    def apply_widths(self):
        self.fitting = True
        for number, column in enumerate(self.columns):
            self.table.setColumnWidth(number, column[2] if len(column) > 2 else DEFAULT_WIDTH)
        self.fitting = False
        self.tags_pinned = False
        self.fit_tags()

    def set_rows(self, rows):
        rows = list(rows)
        if self.tags:
            keys = (self.key_of(row) if self.key_of else f"{self.tag_scope}:{number}" for number, row in enumerate(rows))
            self.keys = {id(row): key for row, key in zip(rows, keys) if key is not None}
        header = self.table.horizontalHeader()
        layout = header.saveState()
        self.model.set_rows(rows)
        self.fitting = True
        header.restoreState(layout)
        self.fitting = False
        self.fit_tags()
        self.proxy.invalidateFilter()
        self._update_count()
        self.view.clear()
        if self.proxy.rowCount():
            self.table.selectRow(0)

    def set_predicate(self, predicate):
        self.proxy.set_predicate(predicate)
        self._update_count()
        if self.proxy.rowCount():
            self.table.selectRow(0)
        else:
            self.view.clear()

    def reveal(self, index):
        if self.filter_stale:
            self._apply_tag_filter()
        for attempt in range(2):
            position = self.proxy.mapFromSource(self.model.index(index, 0))
            if position.isValid():
                self.table.selectRow(position.row())
                self.table.scrollTo(position, QTableView.ScrollHint.PositionAtCenter)
                return True
            if attempt == 0:
                self.search.blockSignals(True)
                self.search.clear()
                self.search.blockSignals(False)
                self.proxy.set_needle("")
                self.states.setCurrentIndex(FILTER_ALL)
                self.proxy.set_predicate(None)
                self._update_count()
        return False

    def set_colors(self, colors):
        self.colors = colors
        self._selected(self.table.currentIndex())

    def current_row(self):
        index = self.table.currentIndex()
        return self.proxy.row_at(index) if index.isValid() else None

    def selected_rows(self):
        indexes = sorted(self.table.selectionModel().selectedRows(), key=lambda index: index.row())
        return [self.proxy.row_at(index) for index in indexes]

    def visible_rows(self):
        return [self.proxy.row_at(self.proxy.index(number, 0)) for number in range(self.proxy.rowCount())]

    def refresh_display(self):
        self.model.searchable = {}
        if self.columns:
            self.model.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, len(self.columns) - 1)
        if self.model.rowCount():
            self.model.dataChanged.emit(self.model.index(0, 0), self.model.index(self.model.rowCount() - 1, len(self.columns) - 1))
        self.detail_stale = True
        if self.isVisible():
            self._selected(self.table.currentIndex())

    def copy_rows(self, rows, header=False):
        if not rows:
            return
        shown = self.column_control.shown()
        lines = ["\t".join(zone.title(self.columns[number][0]) for number in shown)] if header else []
        lines += ["\t".join(" ".join(cell(self.model.value(row, number)).split()) for number in shown) for row in rows]
        QGuiApplication.clipboard().setText("\n".join(lines))
        self.count.setText(f"Copied {len(rows):,} {'row' if len(rows) == 1 else 'rows'}")

    def _update_count(self):
        self.count.setText(f"{self.proxy.rowCount():,} of {self.model.rowCount():,} rows" + (" (tag filter)" if self.tags and self.tags.selected else ""))

    def _apply_text(self):
        self.proxy.set_needle(self.search.text())
        self._update_count()

    def _apply_state(self, index):
        self.proxy.set_states(STATE_FILTERS[index][1])
        self._update_count()

    def _selected(self, index, _previous=None):
        if not self.isVisible():
            self.detail_stale = True
            return
        self.detail_stale = False
        if not index.isValid() or self.detail is None:
            self.view.clear()
            return
        row = self.proxy.row_at(index)
        result = self.detail(row, self.colors)
        html, resources = result if isinstance(result, tuple) else (result, {})
        if self.tags and id(row) in self.keys:
            html = note_html(self.tags.note(self.keys[id(row)]), self.colors) + html
        document = self.view.document()
        for name, image in resources.items():
            document.addResource(QTextDocument.ResourceType.ImageResource, QUrl(name), image)
        self.view.setHtml(html)

    def _menu(self, position):
        index = self.table.indexAt(position)
        if not index.isValid():
            return
        row = self.proxy.row_at(index)
        menu = QMenu(self)
        copy_cell = QAction("Copy cell", self)
        copy_cell.triggered.connect(lambda: QGuiApplication.clipboard().setText(cell(self.model.value(row, index.column()))))
        chosen = self.selected_rows()
        rows = chosen if any(item is row for item in chosen) else [row]
        menu.addAction(copy_cell)
        copy_row = QAction("Copy row (tab-separated)" if len(rows) == 1 else f"Copy {len(rows):,} rows (tab-separated)", self)
        copy_row.triggered.connect(lambda: self.copy_rows(rows))
        menu.addAction(copy_row)
        if len(rows) > 1:
            copy_header = QAction(f"Copy {len(rows):,} rows with column headers", self)
            copy_header.triggered.connect(lambda: self.copy_rows(rows, True))
            menu.addAction(copy_header)
        if self.tags:
            menu.addSeparator()
            fill_tag_menu(menu.addMenu("Tag"), self.tags, self.selected_keys(row), self)
        if self.actions:
            menu.addSeparator()
        for label, function in self.actions:
            action = QAction(label, self)
            action.triggered.connect(lambda _=False, function=function, row=row: function(row))
            menu.addAction(action)
        if self.multi_actions:
            menu.addSeparator()
        for label, function in self.multi_actions:
            action = QAction(label, self)
            action.triggered.connect(lambda _=False, function=function: function(self.selected_rows()))
            menu.addAction(action)
        menu.exec(self.table.viewport().mapToGlobal(position))

    def export_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export visible rows", "export.csv", "CSV files (*.csv)")
        if not path:
            return
        path = norm_path(path)
        rows = self.visible_rows()
        shown = self.column_control.shown()
        write_csv(
            path,
            [zone.title(self.columns[number][0]) for number in shown],
            [[self.model.value(row, number) for number in shown] for row in rows],
        )
        audit.record("Table exported to CSV", f"{len(rows):,} row(s) of {self.tag_scope or 'a table'} to {path}")
        self.count.setText(f"Exported {len(rows):,} rows")


def corner_image(corner, hex_color, size=CORNER_RADIUS):
    radius = size * CORNER_SCALE
    image = QImage(radius, radius, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(f"#{hex_color}"))
    left = -radius if corner.endswith("r") else 0
    top = -radius if corner.startswith("b") else 0
    painter.drawEllipse(left, top, radius * 2, radius * 2)
    painter.end()
    return image


def bubble_resources(html):
    return {
        f"bubble://{corner}/{color}{f'/{size}' if size else ''}": corner_image(corner, color, int(size) if size else CORNER_RADIUS)
        for corner, color, size in set(BUBBLE_RE.findall(html))
    }


def image_resource(data):
    image = QImage()
    image.loadFromData(data)
    return image if not image.isNull() else None
