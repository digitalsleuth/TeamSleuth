"""The page that shows a table of rows with a search box, filters, tags and a details pane, and the helpers it uses."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from html import escape as html_escape
from typing import Any

from PyQt6.QtCore import QModelIndex, QPoint, QSize, QTimer, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QGuiApplication, QImage, QKeySequence, QPainter, QPaintEvent, QPalette, QShortcut, QShowEvent, QTextDocument
from PyQt6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStyle,
    QTableView,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from teamsleuth import audit, credentials, zone
from teamsleuth.columns import SOURCE_TITLE
from teamsleuth.export import write_csv
from teamsleuth.gui.columnctl import ColumnControl
from teamsleuth.gui.filterheader import RESERVE, FilterHeader
from teamsleuth.gui.filters import ColumnFilter, ColumnFilterDialog
from teamsleuth.gui.fonts import scaled
from teamsleuth.gui.rangebar import RangeBar
from teamsleuth.gui.models import FilterProxy, RowsModel
from teamsleuth.gui.tagging import TagBubbleDelegate, TagStore, dots_width, fill_tag_menu
from teamsleuth.render import CORNER_RADIUS, DEFAULT_COLORS, Colors, cell, note_html
from teamsleuth.scheme import BAD_COLOR, BUBBLE_OTHER_MIX, STATE_COLORS, WARN_COLOR, own_bubble, readable_name, text_colour, tint_source
from teamsleuth.util import norm_path

SEARCH_DELAY_MS = 250
STATE_FILTERS = (
    ("All record states", None),
    ("Current only", {"current"}),
    ("Historical / deleted only", {"historical", "deleted", "tombstone", "recovered"}),
    ("Current + deleted", {"current", "deleted"}),
    ("Unverified only", {"unverified"}),
    ("Recovered only", {"recovered"}),
)
FILTER_ALL, FILTER_CURRENT, FILTER_HISTORY, FILTER_CURRENT_DELETED = range(4)
DEFAULT_WIDTH = 120
FITTED_CHARS = 20
FILTER_BOX_LEAST = 100
CORNER_SCALE = 4
BUBBLE_RE = re.compile(r"bubble://(tl|tr|bl|br)/([0-9a-fA-F]{6})(?:/(\d+))?")
CHIP_MIX = 0.06
HEADER_MIX = 0.10
HEADER_HOVER_MIX = 0.24
COPY_WITH_HEADERS = "Ctrl+Shift+C"
TAGS_TITLE = "Tags"
TAGS_WIDTH = 150
NOTE_TITLE = "Note"
NOTE_WIDTH = 200
CREDENTIAL_TITLE = "Credentials"
CREDENTIAL_QUESTION = "{what} may contain {held}.\n\nIf they are credentials, some may still work. Handle and share it accordingly. Nothing is hidden or removed."


class FittingLabel(QLabel):
    def __init__(self, elide: Qt.TextElideMode = Qt.TextElideMode.ElideRight) -> None:
        """Build a label that elides its text and shows the whole text as a tooltip."""
        super().__init__()
        self.elide = elide
        self.setTextFormat(Qt.TextFormat.PlainText)

    def setText(self, text: str | None) -> None:
        """Set the text and the tooltip."""
        super().setText(text)
        self.setToolTip(text)

    def minimumSizeHint(self) -> QSize:
        """Give a narrow minimum width, so that a long text does not widen the window."""
        hint = super().minimumSizeHint()
        return QSize(min(hint.width(), self.fontMetrics().averageCharWidth() * FITTED_CHARS), hint.height())

    def paintEvent(self, event: QPaintEvent | None) -> None:
        """Draw the text, elided to fit."""
        area = self.contentsRect()
        self.style().drawItemText(QPainter(self), area, self.alignment().value, self.palette(), self.isEnabled(), self.fontMetrics().elidedText(self.text(), self.elide, area.width()), self.foregroundRole())


def confirm_credentials(parent: QWidget | None, what: str, held: Iterable[str]) -> bool:
    """Warn that something may hold credentials; give True if the user continues."""
    box = QMessageBox(QMessageBox.Icon.Warning, CREDENTIAL_TITLE, CREDENTIAL_QUESTION.format(what=what, held=", and ".join(held)), QMessageBox.StandardButton.Cancel, parent)
    go = box.addButton("Continue", QMessageBox.ButtonRole.AcceptRole)
    box.setDefaultButton(QMessageBox.StandardButton.Cancel)
    box.exec()
    return box.clickedButton() is go


def _blend(first: QColor, second: QColor, amount: float) -> str:
    """Mix two colours and give the result as a hex name."""
    return QColor.fromRgbF(
        first.redF() * (1 - amount) + second.redF() * amount,
        first.greenF() * (1 - amount) + second.greenF() * amount,
        first.blueF() * (1 - amount) + second.blueF() * amount,
    ).name()


def colors_from_palette(palette: QPalette) -> dict[str, str]:
    """Work out the colours of the pages from a palette."""
    roles = QPalette.ColorRole
    base, text, accent = palette.color(roles.Base), palette.color(roles.Text), palette.color(roles.Link)
    dim = text_colour(palette.color(roles.PlaceholderText).name(), palette)
    bubbles = (own_bubble(base, tint_source(accent), accent).name(), _blend(base, text, BUBBLE_OTHER_MIX))
    return {
        "text": text.name(),
        "dim": dim,
        "bubble_dim": readable_name(dim, bubbles),
        "accent": accent.name(),
        "warn": text_colour(WARN_COLOR, palette),
        "bad": text_colour(BAD_COLOR, palette),
        **{state: text_colour(color, palette) for state, color in STATE_COLORS.items()},
        "panel": palette.color(roles.AlternateBase).name(),
        "bubble_other": bubbles[1],
        "bubble_me": bubbles[0],
        "chip": _blend(base, tint_source(accent), CHIP_MIX),
        "header": _blend(base, text, HEADER_MIX),
        "header_hover": _blend(base, text, HEADER_HOVER_MIX),
    }


class TablePage(QWidget):
    shown_only = pyqtSignal(str)
    count_changed = pyqtSignal()

    def __init__(
        self,
        columns: Sequence[tuple[Any, ...]],
        detail: Callable[[Any, Colors], Any] | None = None,
        orientation: Qt.Orientation = Qt.Orientation.Vertical,
        search_hook: Callable[[Any], str] | None = None,
        actions: Iterable[tuple[str, Callable[[Any], Any]]] = (),
        extra_widgets: Iterable[QWidget] = (),
        stateful: bool = True,
        multi_actions: Iterable[tuple[str, Callable[[list[Any]], Any]]] = (),
        tags: TagStore | None = None,
        tag_scope: str | None = None,
        layout_key: str | None = None,
        key_of: Callable[[Any], str | None] | None = None,
        tags_column: int | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """Build the page: a search box and filters above a table, with a details pane beside or under it."""
        super().__init__(parent)
        self.tags = tags if tag_scope else None
        self.tag_scope = tag_scope
        self.key_of = key_of
        self.keys: dict[int, str] = {}
        self.bubble_store: TagStore | None = None
        self.tags_pinned = False
        self.fitting = False
        self.filter_stale = False
        self.stale_count = 0
        if self.tags:
            columns = [(TAGS_TITLE, self._tag_label, TAGS_WIDTH), (NOTE_TITLE, self._note_text, NOTE_WIDTH), *columns]
        self.columns = columns
        self.detail = detail
        self.colors: Colors = dict(DEFAULT_COLORS)
        self.actions: Any = list(actions)  # type: ignore[assignment, method-assign]
        self.multi_actions = list(multi_actions)
        self.menu_hooks: list[Callable[[QMenu, Any], Any]] = []
        self.model = RowsModel(columns, search_hook=search_hook)
        self.model.mark_column = 2 if self.tags else 0
        self.proxy = FilterProxy(self)
        self.proxy.setSourceModel(self.model)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter rows — matches text in any column…")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(scaled(FILTER_BOX_LEAST))
        self.states = QComboBox()
        for label, _ in STATE_FILTERS:
            self.states.addItem(label)
        self.count = FittingLabel()
        self.export = QPushButton("Export CSV…")
        self.table = QTableView()
        self.filter_header = FilterHeader(self.table, lambda column: column in self.column_filters, self._filter_tip)
        self.filter_header.filter_requested.connect(self.ask_column_filter)
        self.table.setHorizontalHeader(self.filter_header)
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
        self.banner = QWidget()
        self.banner_text = QLabel()
        self.banner_text.setWordWrap(True)
        show_all = QPushButton("Show all rows")
        show_all.clicked.connect(lambda: self.set_predicate(None))
        strip = QHBoxLayout(self.banner)
        strip.setContentsMargins(0, 0, 0, 0)
        strip.addWidget(self.banner_text, 1)
        strip.addWidget(show_all)
        self.banner.hide()
        self.source_column = next((number for number, column in enumerate(columns) if column[0] == SOURCE_TITLE), None)
        self.column_filters: dict[int, ColumnFilter] = {}
        self.range_bar: RangeBar | None
        self.range_column: int | None
        self.range_bar = self.range_column = None
        self.filter_banner = QWidget()
        self.filter_text = QLabel()
        self.filter_text.setWordWrap(True)
        remove_filters = QPushButton("Remove column filters")
        remove_filters.clicked.connect(self.clear_column_filters)
        filter_strip = QHBoxLayout(self.filter_banner)
        filter_strip.setContentsMargins(0, 0, 0, 0)
        filter_strip.addWidget(self.filter_text, 1)
        filter_strip.addWidget(remove_filters)
        self.filter_banner.hide()
        splitter = QSplitter(orientation)
        splitter.addWidget(self.table)
        splitter.addWidget(self.view)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        self.splitter = splitter
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addLayout(bar)
        layout.addWidget(self.banner)
        layout.addWidget(self.filter_banner)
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
        self.apply_widths()
        self.column_control = ColumnControl(self.table, layout_key or tag_scope, self.apply_widths, 0 if self.tags else tags_column, 1 if self.tags else None)
        if self.tags:
            self.show_bubbles(self.tags, self._tag_names)
            self.tags.changed.connect(self._tags_changed)
            self.tags.note_changed.connect(self._note_changed)
            self.tags.filter_changed.connect(self._filter_changed)
            self.proxy.set_tag_filter(self._tag_accepts if self.tags.selected else None)

    def _tag_label(self, row: Any) -> str:
        """Give the tag names of a row as one text."""
        return self.tags.label(self.keys.get(id(row)))

    def _tag_names(self, row: Any) -> list[str]:
        """Give the tag names of a row."""
        return self.tags.names_for(self.keys.get(id(row)))

    def _note_text(self, row: Any) -> str:
        """Give the note of a row on one line."""
        return " ".join(self.tags.note(self.keys.get(id(row))).split())

    def _note_changed(self, key: str) -> None:
        """Show the details of the current row again if its note changed."""
        row = self.current_row()
        if row is not None and self.keys.get(id(row)) == key:
            self._selected(self.table.currentIndex())

    def show_bubbles(self, store: TagStore, names_of: Callable[[Any], Any]) -> None:
        """Draw the tags of the first column as bubbles."""
        self.bubble_store = store
        self.model.names_of = names_of
        self.table.setItemDelegateForColumn(0, TagBubbleDelegate(store, self.table))
        header = self.table.horizontalHeader()
        header.sectionResized.connect(self._tags_resized)
        header.sectionHandleDoubleClicked.connect(self._tags_double_clicked)
        store.changed.connect(self.fit_tags)
        self.fit_tags()

    def _tags_resized(self, logical: int, _old: int, _new: int) -> None:
        """Keep the width of the tags column when the user sets it."""
        if logical == 0 and not self.fitting:
            self.tags_pinned = True
            self.fit_tags()

    def _tags_double_clicked(self, logical: int) -> None:
        """Fit the tags column to its contents again."""
        if logical == 0:
            self.tags_pinned = False
            self.fit_tags()

    def tag_sizes(self) -> tuple[int, int]:
        """Give the width of the tags header and the most tags on one row."""
        header = self.table.horizontalHeader()
        style = header.style()
        title = (
            header.fontMetrics().horizontalAdvance(self.columns[0][0])
            + 3 * style.pixelMetric(QStyle.PixelMetric.PM_HeaderMargin, None, header)
            + style.pixelMetric(QStyle.PixelMetric.PM_HeaderMarkSize, None, header)
            + RESERVE
        )
        return title, max((len(names) for names in map(self.model.names_of, self.model.rows) if names), default=0)  # type: ignore[arg-type]

    def fit_tags(self) -> None:
        """Set the width of the tags column to fit its bubbles."""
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

    def _tag_accepts(self, row: Any) -> bool:
        """Tell whether a row passes the tag filter."""
        key = self.keys.get(id(row))
        return key is not None and self.tags.matches(key)

    def _tags_changed(self) -> None:
        """Redraw the tags and apply the tag filter."""
        self.model.searchable = {}
        self.model.ranks = {}
        if self.model.rowCount():
            self.model.dataChanged.emit(self.model.index(0, 0), self.model.index(self.model.rowCount() - 1, 1))
        if self.tags.selected:
            self.proxy.invalidateFilter()
            self._update_count()

    def _filter_changed(self) -> None:
        """Apply the tag filter now if the page is visible, or when it is shown."""
        if self.isVisible():
            self._apply_tag_filter()
        else:
            self.filter_stale = True
            self.proxy.tag_filter = self._tag_accepts if self.tags.selected else None
            self._update_count()

    def showEvent(self, event: QShowEvent | None) -> None:
        """Turn on sorting and bring the filter and details up to date."""
        super().showEvent(event)
        if not self.table.isSortingEnabled():
            self.table.setSortingEnabled(True)
        if self.filter_stale:
            self._apply_tag_filter()
        if self.detail_stale:
            self._selected(self.table.currentIndex())

    def _apply_tag_filter(self) -> None:
        """Apply the tag filter and select the first row."""
        self.filter_stale = False
        self.proxy.set_tag_filter(self._tag_accepts if self.tags.selected else None)
        self._update_count()
        if self.proxy.rowCount():
            self.table.selectRow(0)
        else:
            self.clear_detail()

    def clear_detail(self) -> None:
        """Empty the details pane."""
        self.view.clear()

    def selected_keys(self, fallback: Any = None) -> list[str]:
        """Give the tag keys of the selected rows, or of the fallback row if none is selected."""
        keys = [self.keys[id(row)] for row in self.selected_rows() if id(row) in self.keys]
        return keys or ([self.keys[id(fallback)]] if fallback is not None and id(fallback) in self.keys else [])

    def _fill_tag_menu(self) -> None:
        """Fill the Tag menu for the selected rows."""
        self.tag_menu.clear()
        keys = self.selected_keys()
        if keys:
            fill_tag_menu(self.tag_menu, self.tags, keys, self)  # type: ignore[arg-type]
        else:
            self.tag_menu.addAction("Select one or more rows first").setEnabled(False)

    def apply_widths(self) -> None:
        """Set the widths of the columns to their defaults."""
        self.fitting = True
        for number, column in enumerate(self.columns):
            self.table.setColumnWidth(number, max(column[2] if len(column) > 2 else DEFAULT_WIDTH, self.filter_header.width_for(number)))
        self.fitting = False
        self.tags_pinned = False
        self.fit_tags()

    def set_rows(self, rows: Iterable[Any]) -> None:
        """Replace the rows of the table, keeping the layout of its columns."""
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
        self.clear_detail()
        if self.proxy.rowCount():
            self.table.selectRow(0)

    def show_only(self, predicate: Callable[[Any], bool], description: str) -> None:
        """Clear the filters and show only the rows a test accepts, with a banner that says so."""
        self._clear_filters()
        self.set_predicate(predicate)
        self._announce(description)

    def _announce(self, description: str = "") -> None:
        """Show the banner that says what the page shows only, or hide it."""
        self.banner_text.setText(f"<b>Showing only {description}.</b>" if description else "")
        self.banner.setVisible(bool(description))
        self.shown_only.emit(description)

    def source_label(self, row: Any) -> Any:
        """Give the data source of a row, or an empty text if the page has no such column."""
        return "" if self.source_column is None else self.model.raw_value(row, self.source_column)

    def set_hidden_sources(self, hidden: Iterable[str]) -> None:
        """Hide the rows of some data sources."""
        if self.source_column is None:
            return
        hidden = frozenset(hidden)
        self.proxy.set_source_filter((lambda row: self.source_label(row) not in hidden) if hidden else None)
        self._after_filtering()

    def set_file_filter(self, accepts: Callable[[Any], bool] | None) -> None:
        """Show only the rows from the source files a test accepts, or all when None."""
        if accepts is not None:
            self._clear_filters()
            self._announce()
            self.proxy.set_predicate(None)
        self.proxy.set_file_filter(accepts)
        self._after_filtering()

    def shown_count(self) -> int:
        """Give the number of rows shown."""
        return self.stale_count if self.filter_stale else self.proxy.rowCount()

    def column_name(self, column: int) -> str:
        """Give the title of a column."""
        return zone.title(self.columns[column][0])

    def enable_range(self, title: str) -> None:
        """Add a bar that limits the rows to a range of the times in a column."""
        column = next(number for number, item in enumerate(self.columns) if item[0] == title)
        self.range_column = column
        self.range_bar = RangeBar(lambda: self._time_span(column))
        self.range_bar.changed.connect(self._range_changed)
        self.layout().insertWidget(1, self.range_bar)

    def _time_span(self, column: int) -> tuple[str, str] | None:
        """Give the first and last time in a column, or None if it holds none."""
        times = [text for row in self.model.rows if zone.STAMP_RE.match(text := self.model.column_text(row, column)[: zone.STAMP_LENGTH])]
        return (min(times), max(times)) if times else None

    def _range_changed(self, first: str, last: str) -> None:
        """Limit the rows to a range of times."""
        self.proxy.set_time_range(self.range_column, first, last)  # type: ignore[arg-type]
        self._after_filtering()

    def _reset_range(self) -> None:
        """Clear the range of times."""
        if self.range_bar is not None and (self.range_bar.active() or self.proxy.time_range):
            self.range_bar.clear(False)
            self.proxy.set_time_range(None, "", "")  # type: ignore[arg-type]

    def _filter_tip(self, column: int) -> str:
        """Give the tooltip of the filter button of a column."""
        current = self.column_filters.get(column)
        return f"Filter {self.column_name(column)}" + (f"\nNow: {current.describe()}" if current else "")

    def ask_column_filter(self, column: int) -> None:
        """Ask for a filter on a column and apply it."""
        values = [self.model.column_text(row, column) for number, row in enumerate(self.model.rows) if self.proxy.accepts(number, column)]
        dialog = ColumnFilterDialog(self, self.column_name(column), values, self.column_filters.get(column), zone.MARK in self.columns[column][0])
        if dialog.exec():
            self.set_column_filter(column, dialog.result_filter())

    def set_column_filter(self, column: int, wanted: ColumnFilter | None) -> None:
        """Set the filter of a column, or clear it when it is None or inactive."""
        filters = {number: item for number, item in self.column_filters.items() if number != column}
        if wanted is not None and wanted.active():
            filters[column] = wanted
        self._use_column_filters(filters)
        self._after_filtering()

    def clear_column_filters(self) -> None:
        """Remove every column filter."""
        if self.column_filters:
            self._use_column_filters({})
            self._after_filtering()

    def _use_column_filters(self, filters: dict[int, ColumnFilter]) -> None:
        """Apply a set of column filters and show the banner that lists them."""
        self.column_filters = filters
        self.proxy.set_column_filters(filters)
        self.filter_header.viewport().update()
        self.filter_text.setText("<b>Column filters:</b> " + html_escape("; ".join(f"{self.column_name(number)} {item.describe()}" for number, item in sorted(filters.items()))))
        self.filter_banner.setVisible(bool(filters))

    def _after_filtering(self) -> None:
        """Update the count and the selection after a filter changed."""
        self._update_count()
        if not self.proxy.rowCount():
            self.clear_detail()
        elif not self.table.currentIndex().isValid():
            self.table.selectRow(0)

    def _clear_filters(self) -> None:
        """Clear the search, the state, the range and the column filters."""
        if self.column_filters:
            self._use_column_filters({})
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self.proxy.set_needle("")
        self._reset_range()
        self.states.setCurrentIndex(FILTER_ALL)

    def set_predicate(self, predicate: Callable[[Any], bool] | None, description: str = "") -> None:
        """Show only the rows a test accepts, or all when None."""
        self._announce(description)
        self.proxy.set_predicate(predicate)
        self._update_count()
        if self.proxy.rowCount():
            self.table.selectRow(0)
        else:
            self.clear_detail()

    def reveal(self, index: int) -> bool:
        """Select the row with this number, clearing the filters if they hide it; give False if it cannot be shown."""
        if self.filter_stale:
            self._apply_tag_filter()
        for attempt in range(2):
            position = self.proxy.mapFromSource(self.model.index(index, 0))
            if position.isValid():
                sideways = self.table.horizontalScrollBar().value()
                self.table.selectRow(position.row())
                self.table.scrollTo(position, QTableView.ScrollHint.PositionAtCenter)
                self.table.horizontalScrollBar().setValue(sideways)
                return True
            if attempt == 0:
                self._clear_filters()
                self._announce()
                self.proxy.set_predicate(None)
                self._update_count()
        return False

    def set_colors(self, colors: Colors) -> None:
        """Use new colours and show the details again."""
        self.colors = colors
        self._selected(self.table.currentIndex())

    def current_row(self) -> Any:
        """Give the current row, or None."""
        index = self.table.currentIndex()
        return self.proxy.row_at(index) if index.isValid() else None

    def selected_rows(self) -> list[Any]:
        """Give the selected rows in the order shown."""
        indexes = sorted(self.table.selectionModel().selectedRows(), key=lambda index: index.row())
        return [self.proxy.row_at(index) for index in indexes]

    def visible_rows(self) -> list[Any]:
        """Give the rows that pass the filters, in the order shown."""
        return [self.proxy.row_at(self.proxy.index(number, 0)) for number in range(self.proxy.rowCount())]

    def refresh_display(self) -> None:
        """Redraw the table after the time zone or the format of the times changed."""
        self.clear_column_filters()
        self._reset_range()
        self.model.searchable = {}
        if self.columns:
            self.model.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, len(self.columns) - 1)
        if self.model.rowCount():
            self.model.dataChanged.emit(self.model.index(0, 0), self.model.index(self.model.rowCount() - 1, len(self.columns) - 1))
        self.detail_stale = True
        if self.isVisible():
            self._selected(self.table.currentIndex())

    def copy_rows(self, rows: Sequence[Any], header: bool = False) -> None:
        """Copy rows as tab-separated text, with the column titles if asked."""
        if not rows:
            return
        shown = self.column_control.shown()
        lines = ["\t".join(zone.title(self.columns[number][0]) for number in shown)] if header else []
        lines += ["\t".join(" ".join(cell(self.model.value(row, number)).split()) for number in shown) for row in rows]
        QGuiApplication.clipboard().setText("\n".join(lines))
        self.count.setText(f"Copied {len(rows):,} {'row' if len(rows) == 1 else 'rows'}")

    def _update_count(self) -> None:
        """Show how many rows pass the filters, and which filters are on."""
        active = [name for name, on in (("tag", self.tags and self.tags.selected), ("data source", self.proxy.source_filter), ("source file", self.proxy.file_filter), ("column", self.column_filters), ("date range", self.proxy.time_range)) if on]
        self.count.setText(f"{self.proxy.rowCount():,} of {self.model.rowCount():,} rows" + (f" ({', '.join(active)} filter)" if active else ""))
        if self.filter_stale:
            self.stale_count = sum(1 for number in range(self.model.rowCount()) if self.proxy.accepts(number))
        self.count_changed.emit()

    def _apply_text(self) -> None:
        """Filter the rows by the text of the search box."""
        self.proxy.set_needle(self.search.text())
        self._update_count()

    def _apply_state(self, index: int) -> None:
        """Filter the rows by the chosen record states."""
        self.proxy.set_states(STATE_FILTERS[index][1])
        self._update_count()

    def _selected(self, index: QModelIndex, _previous: QModelIndex | None = None) -> None:
        """Show the details of the current row."""
        if not self.isVisible():
            self.detail_stale = True
            return
        self.detail_stale = False
        if not index.isValid() or self.detail is None:
            self.clear_detail()
            return
        row = self.proxy.row_at(index)
        result = self.render_detail(row)
        resources: dict[str, Any]
        html, resources = result if isinstance(result, tuple) else (result, {})
        if self.tags and id(row) in self.keys:
            html = note_html(self.tags.note(self.keys[id(row)]), self.colors) + html
        document = self.view.document()
        for name, image in resources.items():
            document.addResource(QTextDocument.ResourceType.ImageResource, QUrl(name), image)
        self.view.setHtml(html)

    def render_detail(self, row: Any) -> Any:
        """Build the details of a row; give the text, or the text and its images."""
        return self.detail(row, self.colors)  # type: ignore[misc]

    def _menu(self, position: QPoint) -> None:
        """Show the context menu of the table."""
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
        column, value = index.column(), self.model.column_text(row, index.column())
        for label, wanted in (("Show only rows with this value", ColumnFilter(only=frozenset({value}))), ("Hide rows with this value", ColumnFilter(hide=frozenset({value})))):
            action = QAction(label, self)
            action.triggered.connect(lambda _=False, column=column, wanted=wanted: self.set_column_filter(column, wanted))
            menu.addAction(action)
        copy_row = QAction("Copy row (tab-separated)" if len(rows) == 1 else f"Copy {len(rows):,} rows (tab-separated)", self)
        copy_row.triggered.connect(lambda: self.copy_rows(rows))
        menu.addAction(copy_row)
        if len(rows) > 1:
            copy_header = QAction(f"Copy {len(rows):,} rows with column headers", self)
            copy_header.triggered.connect(lambda: self.copy_rows(rows, True))
            menu.addAction(copy_header)
        if self.tags:
            menu.addSeparator()
            fill_tag_menu(menu.addMenu("Tag"), self.tags, self.selected_keys(row), self)  # type: ignore[arg-type]
        if self.actions:
            menu.addSeparator()
        for label, function in self.actions:
            action = QAction(label, self)
            action.triggered.connect(lambda _=False, function=function, row=row: function(row))
            menu.addAction(action)
        for hook in self.menu_hooks:
            hook(menu, row)
        if self.multi_actions:
            menu.addSeparator()
        for label, function in self.multi_actions:
            action = QAction(label, self)
            action.triggered.connect(lambda _=False, function=function: function(self.selected_rows()))
            menu.addAction(action)
        menu.exec(self.table.viewport().mapToGlobal(position))

    def export_csv(self) -> None:
        """Ask for a file and export the visible rows to it as CSV."""
        path, _ = QFileDialog.getSaveFileName(self, "Export visible rows", "export.csv", "CSV files (*.csv)")
        if not path:
            return
        path = norm_path(path)
        rows = self.visible_rows()
        shown = self.column_control.shown()
        values = [[self.model.value(row, number) for number in shown] for row in rows]
        marked = {mark for row in rows for mark in getattr(row, "flags", ())}
        tokens = credentials.FLAG in marked or any(credentials.in_text(str(value)) for line in values for value in line)
        held = [*([credentials.TOKENS] if tokens else []), *([credentials.KEYS] if credentials.KEY_FLAG in marked else [])]
        if held and not confirm_credentials(self, "This CSV file", held):
            return
        write_csv(path, [zone.title(self.columns[number][0]) for number in shown], values)
        audit.record("Table exported to CSV", f"{len(rows):,} row(s) of {self.tag_scope or 'a table'} to {path}")
        self.count.setText(f"Exported {len(rows):,} rows")


def corner_image(corner: str, hex_color: str, size: int = CORNER_RADIUS, background: QColor | Qt.GlobalColor | None = None) -> QImage:
    """Draw a rounded corner of a chat bubble."""
    radius = size * CORNER_SCALE
    image = QImage(radius, radius, QImage.Format.Format_ARGB32 if background is None else QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.transparent if background is None else background)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(f"#{hex_color}"))
    left = -radius if corner.endswith("r") else 0
    top = -radius if corner.startswith("b") else 0
    painter.drawEllipse(left, top, radius * 2, radius * 2)
    painter.end()
    return image


def bubble_resources(html: str, background: QColor | Qt.GlobalColor | None = None) -> dict[str, QImage]:
    """Draw the corner images that the chat bubbles in some HTML use."""
    return {
        f"bubble://{corner}/{color}{f'/{size}' if size else ''}": corner_image(corner, color, int(size) if size else CORNER_RADIUS, background)
        for corner, color, size in set(BUBBLE_RE.findall(html))
    }


def image_resource(data: bytes) -> QImage | None:
    """Load an image from bytes; give None if they are not an image."""
    image = QImage()
    image.loadFromData(data)
    return image if not image.isNull() else None
