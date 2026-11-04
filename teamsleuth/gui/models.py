from PyQt6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt
from PyQt6.QtGui import QColor, QFont

from teamsleuth import zone
from teamsleuth.columns import NUMERIC_KEYS
from teamsleuth.render import cell

DISPLAY_LIMIT = 300
TOOLTIP_LIMIT = 1500
TAGS_ROLE = Qt.ItemDataRole.UserRole + 1
STATE_COLORS = {"historical": "#8a8a8a", "deleted": "#cc3333", "tombstone": "#cc7a00"}


def state_of(row):
    return row.get("state") if isinstance(row, dict) else getattr(row, "state", None)


class RowsModel(QAbstractTableModel):
    def __init__(self, columns, rows=(), search_hook=None, parent=None):
        super().__init__(parent)
        self.columns = columns
        self.rows = list(rows)
        self.search_hook = search_hook
        self.searchable = {}
        self.ranks = {}
        self.names_of = None

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return zone.title(self.columns[section][0])
        return None

    def raw_value(self, row, column):
        key = self.columns[column][1]
        return key(row) if callable(key) else row.get(key, "")

    def value(self, row, column):
        return zone.convert(self.raw_value(row, column))

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return " ".join(cell(self.value(row, index.column())).split())[:DISPLAY_LIMIT]
        if role == TAGS_ROLE:
            return self.names_of(row) if self.names_of and index.column() == 0 else None
        if role == Qt.ItemDataRole.ForegroundRole:
            color = STATE_COLORS.get(state_of(row))
            return QColor(color) if color else None
        if role == Qt.ItemDataRole.FontRole and state_of(row) == "historical":
            font = QFont()
            font.setItalic(True)
            return font
        if role == Qt.ItemDataRole.ToolTipRole:
            text = cell(self.value(row, index.column()))
            return text[:TOOLTIP_LIMIT] if len(text) > DISPLAY_LIMIT else None
        return None

    def sort_value(self, row, column):
        value = self.raw_value(row, column)
        if isinstance(value, bool):
            return 0, int(value)
        if isinstance(value, (int, float)):
            return 0, value
        key = self.columns[column][1]
        if isinstance(key, str) and key in NUMERIC_KEYS:
            return 0, -1 if value in ("", None) else value
        return 1, cell(value).lower()

    def sort_ranks(self, column):
        ranks = self.ranks.get(column)
        if ranks is None:
            keys = [self.sort_value(row, column) for row in self.rows]
            ranks, rank, previous = [0] * len(keys), 0, None
            for position, number in enumerate(sorted(range(len(keys)), key=keys.__getitem__)):
                if position and keys[number] != previous:
                    rank = position
                ranks[number] = rank
                previous = keys[number]
            self.ranks[column] = ranks
        return ranks

    def set_rows(self, rows):
        self.beginResetModel()
        self.rows = list(rows)
        self.searchable = {}
        self.ranks = {}
        self.endResetModel()

    def row_text(self, row, fold=True):
        text = self.search_hook(row) if self.search_hook else " ".join(cell(self.value(row, column)) for column in range(len(self.columns)))
        return text.lower() if fold else text

    def search_text(self, row_number):
        text = self.searchable.get(row_number)
        if text is None:
            text = self.searchable[row_number] = self.row_text(self.rows[row_number])
        return text


class FilterProxy(QSortFilterProxyModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.states = None
        self.needle = ""
        self.predicate = None
        self.tag_filter = None
        self.setDynamicSortFilter(False)

    def lessThan(self, left, right):
        ranks = self.sourceModel().sort_ranks(left.column())
        return ranks[left.row()] < ranks[right.row()]

    def set_states(self, states):
        self.states = states
        self.invalidateFilter()

    def set_needle(self, text):
        self.needle = text.lower().strip()
        self.invalidateFilter()

    def set_predicate(self, predicate):
        self.predicate = predicate
        self.invalidateFilter()

    def set_tag_filter(self, tag_filter):
        self.tag_filter = tag_filter
        self.invalidateFilter()

    def filterAcceptsRow(self, source_row, parent):
        model = self.sourceModel()
        row = model.rows[source_row]
        state = state_of(row)
        if self.states is not None and state is not None and state not in self.states:
            return False
        if self.predicate is not None and not self.predicate(row):
            return False
        if self.tag_filter is not None and not self.tag_filter(row):
            return False
        return not self.needle or self.needle in model.search_text(source_row)

    def row_at(self, proxy_index):
        return self.sourceModel().rows[self.mapToSource(proxy_index).row()]
