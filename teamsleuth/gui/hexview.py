import html
import mmap
import os
import re
from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QFont, QGuiApplication, QTextCursor
from PyQt6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from teamsleuth import sources
from teamsleuth.cache import sniff_type
from teamsleuth.util import human_size, norm_path

WIDTHS = (8, 16, 32)
DEFAULT_WIDTH = 16
PAGE_BYTES = 1 << 20
MIN_OFFSET_DIGITS = 8
MONO = "Consolas"
SNIFF_BYTES = 64
MIRROR_ALPHA = 90
FIND_MODES = ("Hex bytes", "Text (ASCII / UTF-8)", "Text (UTF-16 LE)")
HEX_PREFIX_RE = re.compile(r"^0x", re.I)
HEX_DIGITS_RE = re.compile(r"^[0-9a-f]*$", re.I)
HEADER_MARGIN = 2
SIGNATURES = (
    (b"SQLite format 3\x00", "SQLite 3 database"),
    (b"MZ", "Windows executable / DLL (PE)"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "OLE2 compound file (legacy Office)"),
    (b"{\\rtf", "Rich Text Format"),
    (b"OggS", "Ogg media"),
    (b"BM", "Bitmap image (possible)"),
    (b"\x00\x00\x01\x00", "Windows icon"),
    (b"\xef\xbb\xbf", "UTF-8 text with BOM"),
    (b"\xff\xfe", "UTF-16 LE text with BOM"),
    (b"\xfe\xff", "UTF-16 BE text with BOM"),
)
PRINTABLE = bytes(byte if 32 <= byte < 127 else 46 for byte in range(256))


def printable(chunk):
    return bytes(chunk).translate(PRINTABLE).decode("latin-1")


def spaced_hex(chunk):
    return bytes(chunk).hex(" ").upper()


def detect_type(head):
    for magic, label in SIGNATURES:
        if head.startswith(magic):
            return label
    guessed = sniff_type(head)
    if guessed != "unknown":
        return guessed
    if len(head) > 1 and head[1] == 0 and head[0] != 0:
        return "possibly UTF-16 LE text (no BOM)"
    return "no recognised signature"


class HeaderLabel(QLabel):
    clicked = pyqtSignal()

    def __init__(self, text="", clickable=False):
        super().__init__(text)
        self.clickable = clickable
        self.setContentsMargins(HEADER_MARGIN, HEADER_MARGIN, HEADER_MARGIN, HEADER_MARGIN)
        self._style(underline=False)

    def _style(self, underline):
        font = self.font()
        font.setBold(True)
        font.setUnderline(underline)
        self.setFont(font)

    def mousePressEvent(self, event):
        if self.clickable and event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def enterEvent(self, event):
        if self.clickable:
            self._style(underline=True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        if self.clickable:
            self._style(underline=False)
        super().leaveEvent(event)


class HexView(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.handle = None
        self.buffer = b""
        self.page_data = b""
        self.path = ""
        self.width = DEFAULT_WIDTH
        self.page = 0
        self.offset_format = "hex"
        self.digits = MIN_OFFSET_DIGITS
        self.last_hit = -1
        self.syncing = False
        font = QFont(MONO)
        self.views = {name: self._column(name, font) for name in ("offset", "bytes", "ascii")}
        self.offset_view, self.bytes_view, self.ascii_view = self.views.values()
        self.info = QLabel("Select a file")
        self.info.setWordWrap(True)
        self.info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.width_box = QComboBox()
        for width in WIDTHS:
            self.width_box.addItem(f"{width} bytes / row", width)
        self.width_box.setCurrentIndex(WIDTHS.index(DEFAULT_WIDTH))
        self.goto = QLineEdit()
        self.goto.setPlaceholderText("Go to offset (0x… hex or decimal) ⏎")
        self.find = QLineEdit()
        self.find.setPlaceholderText("Find ⏎")
        self.mode = QComboBox()
        self.mode.addItems(FIND_MODES)
        previous, following = QPushButton("◀"), QPushButton("▶")
        previous.setToolTip("Find previous")
        following.setToolTip("Find next")
        self.page_previous, self.page_next = QPushButton("◀ Page"), QPushButton("Page ▶")
        self.page_label = QLabel()
        self.status = QLabel()
        self.offset_header = HeaderLabel(clickable=True)
        self.offset_header.setCursor(Qt.CursorShape.PointingHandCursor)
        self.offset_header.setToolTip("Click to toggle between hexadecimal and decimal offsets")
        self.bytes_header = QLabel()
        self.bytes_header.setFont(font)
        self.bytes_header.setToolTip("Byte position within each row; follows the Offset (h/d) setting")
        self.bytes_header.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.bytes_header.setContentsMargins(self.bytes_view.frameWidth() + int(self.bytes_view.document().documentMargin()), 2, 0, 2)
        self.ascii_header = HeaderLabel("ASCII")
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        for header, view in ((self.offset_header, self.offset_view), (self.bytes_header, self.bytes_view), (self.ascii_header, self.ascii_view)):
            group = QWidget()
            column = QVBoxLayout(group)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(2)
            column.addWidget(header)
            column.addWidget(view)
            self.splitter.addWidget(group)
        bar = QHBoxLayout()
        for widget in (self.width_box, self.goto, self.find, self.mode, previous, following):
            bar.addWidget(widget, 1 if widget in (self.goto, self.find) else 0)
        pages = QHBoxLayout()
        pages.addWidget(self.page_previous)
        pages.addWidget(self.page_label, 1)
        pages.addWidget(self.page_next)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(self.info)
        layout.addLayout(bar)
        layout.addLayout(pages)
        layout.addWidget(self.splitter, 1)
        layout.addWidget(self.status)
        scrollbars = [view.verticalScrollBar() for view in self.views.values()]
        for source in scrollbars:
            for target in scrollbars:
                if target is not source:
                    source.valueChanged.connect(target.setValue)
        self.offset_header.clicked.connect(self._toggle_offsets)
        self.width_box.currentIndexChanged.connect(self._width)
        self.goto.returnPressed.connect(self._goto)
        self.find.returnPressed.connect(lambda: self._find(True))
        following.clicked.connect(lambda: self._find(True))
        previous.clicked.connect(lambda: self._find(False))
        self.page_previous.clicked.connect(lambda: self._change_page(-1))
        self.page_next.clicked.connect(lambda: self._change_page(1))
        self._refresh_header()
        self._sizes()

    def _column(self, name, font):
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        view.setFont(font)
        view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        if name != "bytes":
            view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        view.customContextMenuRequested.connect(lambda position, view=view: self._menu(view, position))
        view.selectionChanged.connect(lambda name=name: self._selection_changed(name))
        return view

    def _sizes(self):
        char = self.bytes_view.fontMetrics().horizontalAdvance("0")
        scroll = self.bytes_view.verticalScrollBar().sizeHint().width()
        widths = (char * (self.digits + 2) + 12, char * (self.width * 3) + 12 + scroll, char * (self.width + 2) + 12)
        for group, width in zip((self.splitter.widget(index) for index in range(3)), widths):
            group.setMinimumWidth(width)
        self.splitter.setSizes(list(widths))

    def _refresh_header(self):
        self.offset_header.setText("Offset (h)" if self.offset_format == "hex" else "Offset (d)")
        spec = "02X" if self.offset_format == "hex" else "02d"
        self.bytes_header.setText(" ".join(f"{index:{spec}}" for index in range(self.width)))

    def _offset_lines(self, start, count):
        spec = f"0{self.digits}X" if self.offset_format == "hex" else f"0{self.digits}d"
        return "\n".join(f"{start + row * self.width:{spec}}" for row in range(count))

    def open(self, path):
        self.release()
        self.path = norm_path(path)
        real = sources.resolve(self.path)
        size = os.path.getsize(real)
        self.handle = open(real, "rb")
        self.buffer = mmap.mmap(self.handle.fileno(), 0, access=mmap.ACCESS_READ) if size else b""
        self.digits = max(MIN_OFFSET_DIGITS, len(f"{size:X}") if self.offset_format == "hex" else len(str(size)))
        self.last_hit = -1
        self.info.setText(
            f"<b>{Path(self.path).name}</b> — {size:,} bytes ({human_size(size)}) — type guess: "
            f"<b>{detect_type(bytes(self.buffer[:SNIFF_BYTES]))}</b><br><span>{self.path} — read-only view; the file is not modified.</span>"
        )
        self._sizes()
        self._load_page(0)
        self.status.setText("Drag to select any bytes in any column, then Ctrl+C, or right-click for more copy options.")

    def open_bytes(self, data, title, note=""):
        self.release()
        self.path = ""
        self.buffer = bytes(data)
        size = len(self.buffer)
        self.digits = max(MIN_OFFSET_DIGITS, len(f"{size:X}") if self.offset_format == "hex" else len(str(size)))
        self.last_hit = -1
        self.info.setText(
            f"<b>{html.escape(title)}</b> — {size:,} bytes ({human_size(size)}) — type guess: "
            f"<b>{detect_type(self.buffer[:SNIFF_BYTES])}</b><br><span>{html.escape(note)} Read-only view; nothing is modified.</span>"
        )
        self._sizes()
        self._load_page(0)
        self.status.setText("Drag to select any bytes in any column, then Ctrl+C, or right-click for more copy options.")

    def release(self):
        buffer = self.buffer
        self.buffer = b""
        self.page_data = b""
        for view in self.views.values():
            view.clear()
        if isinstance(buffer, mmap.mmap):
            buffer.close()
        if self.handle:
            self.handle.close()
            self.handle = None

    @property
    def page_count(self):
        return max(1, -(-len(self.buffer) // PAGE_BYTES))

    def _load_page(self, page, scroll=0):
        self.page = min(max(page, 0), self.page_count - 1)
        start = self.page * PAGE_BYTES
        data = bytes(self.buffer[start : start + PAGE_BYTES])
        self.page_data = data
        rows = range(0, len(data), self.width)
        self.offset_view.setPlainText(self._offset_lines(start, len(rows)))
        self.bytes_view.setPlainText("\n".join(spaced_hex(data[row : row + self.width]) for row in rows))
        self.ascii_view.setPlainText("\n".join(printable(data[row : row + self.width]) for row in rows))
        self.bytes_view.verticalScrollBar().setValue(scroll)
        self.page_previous.setEnabled(self.page > 0)
        self.page_next.setEnabled(self.page < self.page_count - 1)
        self._load_labels()
        self.page_previous.setVisible(self.page_count > 1)
        self.page_next.setVisible(self.page_count > 1)

    def _fmt(self, offset):
        return f"0x{offset:X}" if self.offset_format == "hex" else f"{offset:,}"

    def _change_page(self, step):
        self._load_page(self.page + step)

    def _toggle_offsets(self):
        self.offset_format = "decimal" if self.offset_format == "hex" else "hex"
        size = len(self.buffer)
        self.digits = max(MIN_OFFSET_DIGITS, len(f"{size:X}") if self.offset_format == "hex" else len(str(size)))
        self._refresh_header()
        self._sizes()
        scroll = self.bytes_view.verticalScrollBar().value()
        self.offset_view.setPlainText(self._offset_lines(self.page * PAGE_BYTES, -(-len(self.page_data) // self.width)))
        self.bytes_view.verticalScrollBar().setValue(scroll)
        self._load_labels()
        self._selection_changed("bytes")

    def _load_labels(self):
        start = self.page * PAGE_BYTES
        shown = f"offsets {self._fmt(start)} – {self._fmt(start + max(len(self.page_data) - 1, 0))}"
        self.page_label.setText(f"Page {self.page + 1} of {self.page_count} — {shown}" if self.page_count > 1 else shown)

    def _width(self, index):
        if not len(self.buffer):
            return
        scroll_offset = self.bytes_view.verticalScrollBar().value() * self.width
        self.width = self.width_box.itemData(index)
        self._refresh_header()
        self._sizes()
        self._load_page(self.page, scroll_offset // self.width)

    def _row_length(self, name):
        return {"bytes": self.width * 3 - 1, "ascii": self.width, "offset": self.digits}[name]

    def _byte_at(self, name, position, is_start):
        row, column = divmod(position, self._row_length(name) + 1)
        if name == "offset":
            return row * self.width + (0 if is_start else self.width - 1)
        if name == "bytes":
            if is_start and column % 3 == 2:
                column += 1
            return row * self.width + min(column // 3, self.width - 1)
        return row * self.width + min(column, self.width - 1)

    def _position(self, name, byte, is_end):
        row, column = divmod(byte, self.width)
        base = row * (self._row_length(name) + 1)
        if name == "offset":
            return base + (self.digits if is_end else 0)
        if name == "bytes":
            return base + column * 3 + (2 if is_end else 0)
        return base + column + (1 if is_end else 0)

    def _page_range(self, name):
        cursor = self.views[name].textCursor()
        if not cursor.hasSelection() or not self.page_data:
            return None
        first = self._byte_at(name, cursor.selectionStart(), True)
        last = self._byte_at(name, max(cursor.selectionEnd() - 1, cursor.selectionStart()), False)
        top = len(self.page_data) - 1
        first, last = min(first, top), min(max(last, first), top)
        return first, last

    def selection_range(self):
        order = [name for name, view in self.views.items() if view.hasFocus()] + list(self.views)
        for name in order:
            found = self._page_range(name)
            if found:
                base = self.page * PAGE_BYTES
                return base + found[0], base + found[1] + 1
        return None

    def _extra(self, name, first, last):
        view = self.views[name]
        cursor = QTextCursor(view.document())
        limit = view.document().characterCount() - 1
        cursor.setPosition(min(self._position(name, first, False), limit))
        cursor.setPosition(min(self._position(name, last, True), limit), QTextCursor.MoveMode.KeepAnchor)
        selection = QTextEdit.ExtraSelection()
        selection.cursor = cursor
        colour = QColor(self.palette().highlight().color())
        colour.setAlpha(MIRROR_ALPHA)
        selection.format.setBackground(colour)
        return selection

    def _selection_changed(self, name):
        if self.syncing:
            return
        found = self._page_range(name)
        self.syncing = True
        try:
            for other, view in self.views.items():
                if found and other != name and view.textCursor().hasSelection():
                    cursor = view.textCursor()
                    cursor.clearSelection()
                    view.setTextCursor(cursor)
                view.setExtraSelections([] if other == name or not found else [self._extra(other, *found)])
        finally:
            self.syncing = False
        if found:
            base = self.page * PAGE_BYTES
            start, end = base + found[0], base + found[1]
            self.status.setText(
                f"Selected {end - start + 1:,} byte(s): offset 0x{start:X} ({start:,}) to 0x{end:X} ({end:,})"
            )

    def _show_range(self, start, length):
        page = start // PAGE_BYTES
        if page != self.page:
            self._load_page(page)
        first = start - self.page * PAGE_BYTES
        last = min(first + max(length, 1) - 1, len(self.page_data) - 1)
        cursor = QTextCursor(self.bytes_view.document())
        cursor.setPosition(self._position("bytes", first, False))
        cursor.setPosition(self._position("bytes", last, True), QTextCursor.MoveMode.KeepAnchor)
        self.bytes_view.setTextCursor(cursor)
        self.bytes_view.centerCursor()

    def _goto(self):
        text = self.goto.text().strip()
        try:
            offset = int(text, 16) if HEX_PREFIX_RE.match(text) else int(text)
        except ValueError:
            self.status.setText("Offsets are written as decimal or 0x-prefixed hex.")
            return
        if not 0 <= offset < len(self.buffer):
            self.status.setText(f"Offset is outside the file (size {len(self.buffer):,} bytes).")
            return
        self._show_range(offset, 1)

    def _needle(self):
        text = self.find.text()
        mode = self.mode.currentIndex()
        if mode == 0:
            digits = HEX_PREFIX_RE.sub("", text.replace(" ", "").replace("-", ""))
            if not digits or len(digits) % 2 or not HEX_DIGITS_RE.match(digits):
                self.status.setText("Hex bytes need an even number of hex digits, for example 53 51 4C 69 74 65.")
                return b""
            return bytes.fromhex(digits)
        return text.encode("utf-16-le" if mode == 2 else "utf-8", "replace")

    def _find(self, forward):
        needle = self._needle()
        buffer = self.buffer
        if not needle or not len(buffer):
            return
        if forward:
            hit = buffer.find(needle, self.last_hit + 1)
        else:
            hit = buffer.rfind(needle, 0, self.last_hit + len(needle) - 1 if self.last_hit >= 0 else len(buffer))
        wrapped = hit < 0 and self.last_hit >= 0
        if wrapped:
            hit = buffer.find(needle) if forward else buffer.rfind(needle)
        if hit < 0:
            self.status.setText("Not found.")
            return
        self.last_hit = hit
        self._show_range(hit, len(needle))
        self.status.setText(
            f"Match at offset 0x{hit:X} ({hit:,}), {len(needle)} bytes{' — wrapped around' if wrapped else ''}."
        )

    def text_for(self, mode):
        found = self.selection_range()
        if not found:
            return ""
        start, end = found
        data = bytes(self.buffer[start:end])
        if mode == "continuous":
            return data.hex().upper()
        if mode == "spaced":
            return spaced_hex(data)
        if mode == "ascii":
            return printable(data)
        if mode == "offset_hex":
            return f"0x{start:X}"
        if mode == "offset_dec":
            return str(start)
        first = start - start % self.width
        rows = range(first, end, self.width)
        spec = f"0{self.digits}X" if self.offset_format == "hex" else f"0{self.digits}d"
        return "\n".join(
            f"{row:{spec}}  {spaced_hex(self.buffer[row : row + self.width]):<{self.width * 3 - 1}}  {printable(self.buffer[row : row + self.width])}"
            for row in rows
        )

    def copy(self, mode):
        text = self.text_for(mode)
        if text:
            QGuiApplication.clipboard().setText(text)
            self.status.setText(f"Copied {len(text):,} characters to the clipboard.")

    def _menu(self, view, position):
        menu = QMenu(self)
        has = self.selection_range() is not None
        copy = QAction("Copy (selected text)", self)
        copy.setEnabled(view.textCursor().hasSelection())
        copy.triggered.connect(view.copy)
        menu.addAction(copy)
        menu.addSeparator()
        for label, mode in (
            ("Copy selected bytes as continuous hex", "continuous"),
            ("Copy selected bytes as spaced hex", "spaced"),
            ("Copy selected bytes as ASCII", "ascii"),
            ("Copy start offset (hex)", "offset_hex"),
            ("Copy start offset (decimal)", "offset_dec"),
            ("Copy selected range as a hex dump", "dump"),
        ):
            action = QAction(label, self)
            action.setEnabled(has)
            action.triggered.connect(lambda _=False, mode=mode: self.copy(mode))
            menu.addAction(action)
        menu.exec(view.viewport().mapToGlobal(position))
