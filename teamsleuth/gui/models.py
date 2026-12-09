"""The table model that holds the rows of a page, and the proxy model that filters and sorts them."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Sequence
from typing import Any

from PyQt6.QtCore import QAbstractTableModel, QModelIndex, QObject, QSortFilterProxyModel, Qt
from PyQt6.QtGui import QColor, QFont, QGuiApplication

from teamsleuth import zone
from teamsleuth.columns import ICON_COLUMNS, NUMERIC_KEYS
from teamsleuth.idb import STITCHED_NOTE, STITCHED_STATE, stitched
from teamsleuth.render import cell
from teamsleuth.scheme import STATE_COLORS, text_colour
from teamsleuth.util import plain_text

DISPLAY_LIMIT = 300
TOOLTIP_LIMIT = 1500
ICON_FONT = "Segoe UI Symbol"
ICON_EXTRA_POINTS = 4
TAGS_ROLE = Qt.ItemDataRole.UserRole + 1
UNVERIFIED_MARK = "⚠ "
UNVERIFIED_TIP = "Unverified: decoded from data that failed its checksum, or that could not be checked or proven whole"


def state_of(row: Any) -> Any:
    """Give the state of a row, which is a dictionary or an object, or None."""
    return row.get("state") if isinstance(row, dict) else getattr(row, "state", None)


class RowsModel(QAbstractTableModel):
    def __init__(self, columns: Sequence[tuple[Any, ...]], rows: Iterable[Any] = (), search_hook: Callable[[Any], str] | None = None, parent: QObject | None = None) -> None:
        """Build the model; each column is a title, a key or function that reads the value from a row, and a width."""
        super().__init__(parent)
        self.columns = columns
        self.rows = list(rows)
        self.search_hook = search_hook
        self.searchable: dict[int, str] = {}
        self.ranks: dict[int, list[int]] = {}
        self.names_of: Callable[[Any], Any] | None = None
        self.mark_column = 0

    def column_text(self, row: Any, column: int) -> str:
        """Give the text of a cell on one line."""
        return " ".join(cell(self.value(row, column)).split())

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        """Give the number of rows."""
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        """Give the number of columns."""
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        """Give the title of a column."""
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return zone.title(self.columns[section][0])
        return None

    def raw_value(self, row: Any, column: int) -> Any:
        """Give the value of a cell as it is stored."""
        key = self.columns[column][1]
        return key(row) if callable(key) else row.get(key, "")

    def value(self, row: Any, column: int) -> Any:
        """Give the value of a cell, with times in the time zone shown."""
        if self.columns[column][1] == "state" and stitched(row):
            return STITCHED_STATE
        return zone.convert(self.raw_value(row, column))

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        """Give the text, tooltip, colour, font or tags of a cell, by role."""
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        icon = ICON_COLUMNS.get(self.columns[index.column()][1])
        if icon:
            if role == Qt.ItemDataRole.DisplayRole:
                return icon[0] if self.raw_value(row, index.column()) else ""
            if role == Qt.ItemDataRole.ToolTipRole:
                return row.get(icon[1]) or None
            if role == Qt.ItemDataRole.TextAlignmentRole:
                return Qt.AlignmentFlag.AlignCenter
            if role == Qt.ItemDataRole.FontRole:
                font = QFont()
                font.setFamily(ICON_FONT)
                font.setPointSizeF(font.pointSizeF() + ICON_EXTRA_POINTS)
                return font
        marked = index.column() == self.mark_column and state_of(row) == "unverified"
        if role == Qt.ItemDataRole.DisplayRole:
            return (UNVERIFIED_MARK if marked else "") + " ".join(cell(self.value(row, index.column())).split())[:DISPLAY_LIMIT]
        if role == Qt.ItemDataRole.ToolTipRole and marked:
            return f"{STITCHED_STATE.capitalize()}: {STITCHED_NOTE}" if stitched(row) else UNVERIFIED_TIP
        if role == TAGS_ROLE:
            return self.names_of(row) if self.names_of and index.column() == 0 else None
        if role == Qt.ItemDataRole.ForegroundRole:
            color = STATE_COLORS.get(state_of(row))
            return QColor(text_colour(color, QGuiApplication.palette())) if color else None
        if role == Qt.ItemDataRole.FontRole and state_of(row) == "historical":
            font = QFont()
            font.setItalic(True)
            return font
        if role == Qt.ItemDataRole.ToolTipRole:
            text = cell(self.value(row, index.column()))
            return text[:TOOLTIP_LIMIT] if len(text) > DISPLAY_LIMIT else None
        return None

    def sort_value(self, row: Any, column: int) -> tuple[int, Any]:
        """Give the value a cell is sorted by: numbers before text."""
        value = self.raw_value(row, column)
        if isinstance(value, bool):
            return 0, int(value)
        if isinstance(value, (int, float)):
            return 0, value
        key = self.columns[column][1]
        if isinstance(key, str) and key in NUMERIC_KEYS:
            return 0, -1 if value in ("", None) else value
        return 1, cell(value).lower()

    def sort_ranks(self, column: int) -> list[int]:
        """Give the sort position of each row for a column, with equal values ranked alike."""
        ranks = self.ranks.get(column)
        if ranks is None:
            keys = [self.sort_value(row, column) for row in self.rows]
            previous: tuple[int, Any] | None
            ranks, rank, previous = [0] * len(keys), 0, None
            for position, number in enumerate(sorted(range(len(keys)), key=keys.__getitem__)):
                if position and keys[number] != previous:
                    rank = position
                ranks[number] = rank
                previous = keys[number]
            self.ranks[column] = ranks
        return ranks

    def set_rows(self, rows: Iterable[Any]) -> None:
        """Replace all the rows."""
        self.beginResetModel()
        self.rows = list(rows)
        self.searchable = {}
        self.ranks = {}
        self.endResetModel()

    def row_text(self, row: Any, fold: bool = True) -> str:
        """Give the text of a row that a search looks in, lower case if folded."""
        text = self.search_hook(row) if self.search_hook else " ".join(cell(self.value(row, column)) for column in self.text_columns())
        return plain_text(text).lower() if fold else text

    def text_columns(self) -> list[int]:
        """List the columns that hold text rather than an icon."""
        return [number for number, column in enumerate(self.columns) if column[1] not in ICON_COLUMNS]

    def search_text(self, row_number: int) -> str:
        """Give the lower-case text of a row that a search looks in, worked out once."""
        text = self.searchable.get(row_number)
        if text is None:
            text = self.searchable[row_number] = self.row_text(self.rows[row_number])
        return text


class FilterProxy(QSortFilterProxyModel):
    def __init__(self, parent: QObject | None = None) -> None:
        """Build a proxy that accepts every row until a filter is set."""
        super().__init__(parent)
        self.states: Collection[str] | None = None
        self.needle = ""
        self.predicate: Callable[[Any], bool] | None = None
        self.tag_filter: Callable[[Any], bool] | None = None
        self.source_filter: Callable[[Any], bool] | None = None
        self.file_filter: Callable[[Any], bool] | None = None
        self.column_filters: dict[int, Any] = {}
        self.time_range: tuple[int, str, str] | None = None
        self.setDynamicSortFilter(False)

    def lessThan(self, left: QModelIndex, right: QModelIndex) -> bool:
        """Compare two rows by their rank in the sorted column."""
        ranks = self.sourceModel().sort_ranks(left.column())
        return ranks[left.row()] < ranks[right.row()]

    def set_states(self, states: Collection[str] | None) -> None:
        """Show only the rows in these states, or all when None."""
        self.states = states
        self.invalidateFilter()

    def set_needle(self, text: str) -> None:
        """Show only the rows whose text holds a text."""
        self.needle = plain_text(text).lower()
        self.invalidateFilter()

    def set_predicate(self, predicate: Callable[[Any], bool] | None) -> None:
        """Show only the rows a test accepts, or all when None."""
        self.predicate = predicate
        self.invalidateFilter()

    def set_tag_filter(self, tag_filter: Callable[[Any], bool] | None) -> None:
        """Show only the rows a tag test accepts, or all when None."""
        self.tag_filter = tag_filter
        self.invalidateFilter()

    def set_source_filter(self, source_filter: Callable[[Any], bool] | None) -> None:
        """Show only the rows a data source test accepts, or all when None."""
        self.source_filter = source_filter
        self.invalidateFilter()

    def set_file_filter(self, file_filter: Callable[[Any], bool] | None) -> None:
        """Show only the rows a source file test accepts, or all when None."""
        self.file_filter = file_filter
        self.invalidateFilter()

    def set_column_filters(self, column_filters: dict[int, Any]) -> None:
        """Show only the rows that every column filter accepts."""
        self.column_filters = column_filters
        self.invalidateFilter()

    def set_time_range(self, column: int, first: str, last: str) -> None:
        """Show only the rows whose time in a column is within a range; an empty end is open."""
        self.time_range = (column, first, last) if first or last else None
        self.invalidateFilter()

    def in_range(self, row: Any) -> bool:
        """Tell whether the time of a row is within the range."""
        column, first, last = self.time_range  # type: ignore[misc]
        text = self.sourceModel().column_text(row, column)[: zone.STAMP_LENGTH]
        return bool(zone.STAMP_RE.match(text)) and text >= first and (not last or text <= last)

    def filterAcceptsRow(self, source_row: int, parent: QModelIndex) -> bool:
        """Tell whether a row is shown."""
        return self.accepts(source_row)

    def accepts(self, source_row: int, skip_column: int | None = None) -> bool:
        """Tell whether a row passes every filter, except that of a column to skip."""
        model: Any = self.sourceModel()
        row = model.rows[source_row]
        state = state_of(row)
        if self.states is not None and state is not None and state not in self.states:
            return False
        if self.predicate is not None and not self.predicate(row):
            return False
        if self.tag_filter is not None and not self.tag_filter(row):
            return False
        if self.source_filter is not None and not self.source_filter(row):
            return False
        if self.file_filter is not None and not self.file_filter(row):
            return False
        if self.time_range is not None and not self.in_range(row):
            return False
        for column, wanted in self.column_filters.items():
            if column != skip_column and not wanted.accepts(model.column_text(row, column)):
                return False
        return not self.needle or self.needle in model.search_text(source_row)

    def row_at(self, proxy_index: QModelIndex) -> Any:
        """Give the row at an index of the proxy."""
        return self.sourceModel().rows[self.mapToSource(proxy_index).row()]
