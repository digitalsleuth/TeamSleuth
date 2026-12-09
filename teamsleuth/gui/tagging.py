"""The tags and notes that the user puts on items: their store, the bubbles that draw them, and the dialogs that edit them."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from PyQt6.QtCore import QEvent, QModelIndex, QObject, QPointF, QRect, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFontMetrics, QHelpEvent, QIcon, QMouseEvent, QPainter, QPalette, QPixmap
from PyQt6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QColorDialog,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from teamsleuth import audit
from teamsleuth.gui.fonts import scaled
from teamsleuth.gui.models import TAGS_ROLE
from teamsleuth.util import shorten

TAG_LIMIT = 60
NOTE_LIMIT = 20000
NOTE_AUDIT_LIMIT = 500
NOTE_WIDTH = 520
NOTE_HEIGHT = 160
FORMAT = 1
NAME_ROLE = Qt.ItemDataRole.UserRole
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
PRESET_COLORS = (
    ("Red", "#e5484d"),
    ("Orange", "#f76b15"),
    ("Yellow", "#ffc53d"),
    ("Green", "#30a46c"),
    ("Teal", "#12a594"),
    ("Blue", "#3e63dd"),
    ("Purple", "#8e4ec6"),
    ("Pink", "#d6409f"),
    ("Gray", "#8b8d98"),
)
BUBBLE_PADDING = 8
BUBBLE_GAP = 4
BUBBLE_MARGIN = 3
NEUTRAL_MIX = 0.25
DARK_TEXT_ABOVE = 0.6
GRID_LINE = 1
DOT_SIZE = 10
DOT_HIT_PADDING = 3
CLEAR_COLOR = "#00000000"
SWATCH_SIZE = 12
SWATCH_SCALE = 2
SWATCH_BUTTON = 18
DIALOG_WIDTH = 420
PREVIEW_RADIUS = 11


class TagStore(QObject):
    changed = pyqtSignal()
    filter_changed = pyqtSignal()
    note_changed = pyqtSignal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        """Build an empty store of tags."""
        super().__init__(parent)
        self.names: list[str] = []
        self.items: dict[str, set[str]] = {}
        self.colors: dict[str, str] = {}
        self.notes: dict[str, str] = {}
        self.selected: set[str] = set()
        self.match_all = False

    def note(self, key: Any) -> str:
        """Give the note of an item, or an empty text."""
        return self.notes.get(key, "")

    def set_note(self, key: str, text: str) -> bool:
        """Set the note of an item, or remove it when the text is empty; give True if it changed."""
        text = text.strip()[:NOTE_LIMIT]
        before = self.notes.get(key, "")
        if text == before:
            return False
        if text:
            self.notes[key] = text
        else:
            del self.notes[key]
        audit.record("Note removed" if not text else ("Note edited" if before else "Note added"), f"{key}: {shorten(text or before, NOTE_AUDIT_LIMIT)}")
        self.changed.emit()
        self.note_changed.emit(key)
        return True

    def color(self, name: str) -> str | None:
        """Give the colour of a tag, or None."""
        return self.colors.get(name)

    def set_color(self, name: str, color: str | None) -> None:
        """Set the colour of a tag, or remove it when None."""
        if color and not COLOR_RE.match(color):
            return
        color = color.lower() if color else None
        if self.colors.get(name) == color or name not in self.names:
            return
        if color:
            self.colors[name] = color
        else:
            del self.colors[name]
        audit.record("Tag color changed", f"{name}: {color or 'none'}")
        self.changed.emit()

    def names_for(self, key: Any) -> list[str]:
        """List the tags of an item in the order of the tags."""
        tags = self.items.get(key)
        return [name for name in self.names if name in tags] if tags else []

    @staticmethod
    def clean(name: str) -> str:
        """Give a tag name with its spaces tidied and its length limited."""
        return " ".join(name.split())[:TAG_LIMIT]

    def find(self, name: str) -> str | None:
        """Give the existing tag with this name, ignoring case, or None."""
        wanted = self.clean(name).casefold()
        return next((existing for existing in self.names if existing.casefold() == wanted), None)

    def create(self, name: str) -> str | None:
        """Add a tag, or give the existing tag of that name; give None if the name is empty."""
        name = self.clean(name)
        if not name:
            return None
        existing = self.find(name)
        if existing:
            return existing
        self.names.append(name)
        audit.record("Tag created", name)
        self.changed.emit()
        return name

    def count(self, name: str) -> int:
        """Give the number of items with a tag."""
        return sum(1 for tags in self.items.values() if name in tags)

    def label(self, key: Any) -> str:
        """Give the tags of an item as one text."""
        return ", ".join(self.names_for(key))

    def assign(self, keys: Iterable[str], name: str, on: bool) -> None:
        """Put a tag on some items, or take it off."""
        changed: list[str] = []
        for key in keys:
            tags = self.items.get(key)
            if on and (tags is None or name not in tags):
                self.items.setdefault(key, set()).add(name)
                changed.append(key)
            elif not on and tags and name in tags:
                tags.discard(name)
                if not tags:
                    del self.items[key]
                changed.append(key)
        if changed:
            audit.record(f"Tag {'applied' if on else 'removed'}", f"{name} — {len(changed):,} item(s): {audit.keys_text(changed)}")
            self.changed.emit()

    def clear_keys(self, keys: Iterable[str]) -> None:
        """Take all the tags off some items."""
        removed = [key for key in keys if self.items.pop(key, None)]
        if removed:
            audit.record("All tags removed", f"{len(removed):,} item(s): {audit.keys_text(removed)}")
            self.changed.emit()

    def rename(self, old: str, new: str) -> bool:
        """Rename a tag, merging it into another tag of that name; give True if anything changed."""
        new = self.clean(new)
        if not new or new == old:
            return False
        target = self.find(new)
        if target is None or target == old:
            self.names[self.names.index(old)] = new
            target = new
        else:
            self.names.remove(old)
        color = self.colors.pop(old, None)
        if color and target not in self.colors:
            self.colors[target] = color
        for tags in self.items.values():
            if old in tags:
                tags.discard(old)
                tags.add(target)
        if old in self.selected:
            self.selected.discard(old)
            self.selected.add(target)
        audit.record("Tag renamed" if target == new else "Tags merged", f"{old} → {target}")
        self.changed.emit()
        self.filter_changed.emit()
        return True

    def delete(self, name: str) -> None:
        """Delete a tag and take it off every item."""
        self.names.remove(name)
        self.colors.pop(name, None)
        affected = [key for key, tags in self.items.items() if name in tags]
        for key in affected:
            self.items[key].discard(name)
            if not self.items[key]:
                del self.items[key]
        self.selected.discard(name)
        audit.record("Tag deleted", f"{name} — removed from {len(affected):,} item(s)")
        self.changed.emit()
        self.filter_changed.emit()

    def select(self, name: str, on: bool) -> None:
        """Add a tag to the tag filter, or take it out."""
        self.selected.add(name) if on else self.selected.discard(name)
        self.filter_changed.emit()

    def select_none(self) -> None:
        """Empty the tag filter."""
        self.selected = set()
        self.filter_changed.emit()

    def set_match_all(self, on: bool) -> None:
        """Choose whether an item must have every selected tag or any of them."""
        self.match_all = on
        self.filter_changed.emit()

    def matches(self, key: str) -> bool:
        """Tell whether an item passes the tag filter."""
        tags = self.items.get(key, ())
        return self.selected.issubset(tags) if self.match_all else not self.selected.isdisjoint(tags)

    def to_data(self) -> dict[str, Any]:
        """Give the tags and notes as data to save in the case file."""
        data: dict[str, Any] = {
            "format": FORMAT,
            "tags": list(self.names),
            "items": {key: [name for name in self.names if name in tags] for key, tags in self.items.items()},
        }
        if self.colors:
            data["colors"] = dict(self.colors)
        if self.notes:
            data["notes"] = dict(self.notes)
        return data

    def load(self, data: Mapping[str, Any] | None) -> None:
        """Replace the tags and notes with saved data; none empties the store."""
        data = data or {}
        self.names = [name for name in dict.fromkeys(data.get("tags", [])) if isinstance(name, str)]
        known = set(self.names)
        self.colors = {name: color.lower() for name, color in data.get("colors", {}).items() if name in known and isinstance(color, str) and COLOR_RE.match(color)}
        self.items = {key: tags for key, tags in ((key, set(names) & known) for key, names in data.get("items", {}).items()) if tags}
        self.notes = {key: text[:NOTE_LIMIT] for key, text in (data.get("notes") or {}).items() if isinstance(key, str) and isinstance(text, str) and text.strip()}
        self.selected = set()
        self.match_all = False
        self.changed.emit()
        self.filter_changed.emit()

    def reset(self) -> None:
        """Empty the store."""
        self.load(None)


def swatch(color: str) -> QIcon:
    """Draw a small rounded square of a colour as an icon."""
    pixmap = QPixmap(SWATCH_SIZE * SWATCH_SCALE, SWATCH_SIZE * SWATCH_SCALE)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    painter.drawRoundedRect(QRectF(pixmap.rect()), SWATCH_SIZE * SWATCH_SCALE / 3, SWATCH_SIZE * SWATCH_SCALE / 3)
    painter.end()
    pixmap.setDevicePixelRatio(SWATCH_SCALE)
    return QIcon(pixmap)


def text_on(color: QColor) -> QColor:
    """Give black or white, whichever reads better on a colour."""
    brightness = 0.299 * color.redF() + 0.587 * color.greenF() + 0.114 * color.blueF()
    return QColor("#000000") if brightness > DARK_TEXT_ABOVE else QColor("#ffffff")


class TagBubbleDelegate(QStyledItemDelegate):
    def __init__(self, store: TagStore, parent: QObject | None = None) -> None:
        """Build a delegate that draws the tags of a cell as bubbles."""
        super().__init__(parent)
        self.store = store

    def paint(self, painter: QPainter | None, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        """Draw the tags of a cell as bubbles, or as dots where they do not fit."""
        names = index.data(TAGS_ROLE)
        if not names:
            super().paint(painter, option, index)
            return
        options = QStyleOptionViewItem(option)
        self.initStyleOption(options, index)
        options.text = ""
        widget = options.widget
        (widget.style() if widget else QApplication.style()).drawControl(QStyle.ControlElement.CE_ItemViewItem, options, painter, widget)
        rect, palette = option.rect, option.palette
        base, text = palette.color(QPalette.ColorRole.Base), palette.color(QPalette.ColorRole.Text)
        neutral = QColor.fromRgbF(*(base.getRgbF()[number] * (1 - NEUTRAL_MIX) + text.getRgbF()[number] * NEUTRAL_MIX for number in range(3)))
        painter.save()
        painter.setClipRect(rect)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        for name, shape, dot in self.layout(names, rect, option.fontMetrics):
            chosen = self.store.color(name)
            fill = QColor(chosen) if chosen else neutral
            painter.setBrush(fill)
            if dot:
                painter.drawEllipse(shape)
                continue
            painter.drawRoundedRect(shape, shape.height() / 2, shape.height() / 2)
            painter.setPen(text_on(fill) if chosen else text)
            painter.drawText(shape, Qt.AlignmentFlag.AlignCenter, name)
            painter.setPen(Qt.PenStyle.NoPen)
        painter.restore()

    def layout(self, names: Sequence[str], rect: QRect, metrics: QFontMetrics) -> list[tuple[str, QRectF, bool]]:
        """Work out the shape of each tag in a cell, and whether it is a dot rather than a bubble."""
        height = min(rect.height() - 2 * BUBBLE_MARGIN, metrics.height() + 2 * BUBBLE_MARGIN)
        top = rect.top() + (rect.height() - height) / 2
        dot_top = rect.top() + (rect.height() - DOT_SIZE) / 2
        placed: list[tuple[str, QRectF, bool]]
        left, limit, bubbles, placed = rect.left() + BUBBLE_GAP, rect.left() + rect.width() - BUBBLE_GAP, True, []
        for number, name in enumerate(names):
            width = metrics.horizontalAdvance(name) + 2 * BUBBLE_PADDING
            later_dots = (len(names) - number - 1) * (DOT_SIZE + BUBBLE_GAP)
            if bubbles and left + width + later_dots <= limit:
                placed.append((name, QRectF(left, top, width, height), False))
                left += width + BUBBLE_GAP
                continue
            bubbles = False
            if left + DOT_SIZE > limit:
                break
            placed.append((name, QRectF(left, dot_top, DOT_SIZE, DOT_SIZE), True))
            left += DOT_SIZE + BUBBLE_GAP
        return placed

    def helpEvent(self, event: QHelpEvent | None, view: QAbstractItemView | None, option: QStyleOptionViewItem, index: QModelIndex) -> bool:
        """Show the name of a tag that is drawn as a dot when the mouse rests on it."""
        if event.type() == QEvent.Type.ToolTip and index.data(TAGS_ROLE):
            spot = QPointF(event.pos())
            for name, shape, dot in self.layout(index.data(TAGS_ROLE), option.rect, option.fontMetrics):
                if dot and shape.adjusted(-DOT_HIT_PADDING, -DOT_HIT_PADDING, DOT_HIT_PADDING, DOT_HIT_PADDING).contains(spot):
                    QToolTip.showText(event.globalPos(), name, view)
                    return True
        return super().helpEvent(event, view, option, index)


def dots_width(count: int) -> int:
    """Give the width that a number of dots need."""
    return GRID_LINE + BUBBLE_GAP + count * (DOT_SIZE + BUBBLE_GAP) if count else 0


def color_menu(parent: QWidget | None, store: TagStore, name: str) -> QMenu:
    """Build the menu that sets the colour of a tag."""
    menu = QMenu(parent)
    for title, color in PRESET_COLORS:
        menu.addAction(swatch(color), title).triggered.connect(lambda _=False, color=color: store.set_color(name, color))
    menu.addSeparator()
    menu.addAction("Custom…").triggered.connect(lambda: _pick_color(parent, store, name))
    clear = menu.addAction("No color")
    clear.setEnabled(store.color(name) is not None)
    clear.triggered.connect(lambda: store.set_color(name, None))
    return menu


def _pick_color(parent: QWidget | None, store: TagStore, name: str) -> None:
    """Ask for a colour for a tag and set it."""
    chosen = QColorDialog.getColor(QColor(store.color(name) or PRESET_COLORS[0][1]), parent, f"Color for “{name}”")
    if chosen.isValid():
        store.set_color(name, chosen.name())


class StickyMenu(QMenu):
    def hold_place(self) -> None:
        """Give a menu that is filled as it opens one empty entry until then, as a Mac's menu bar leaves out a menu with nothing in it."""
        self.addAction("")

    def mouseReleaseEvent(self, event: QMouseEvent | None) -> None:
        """Toggle a checkable item without closing the menu."""
        action = self.activeAction()
        if action is not None and action.isCheckable() and action.isEnabled():
            action.trigger()
            return
        super().mouseReleaseEvent(event)


class TagNameDialog(QDialog):
    def __init__(self, parent: QWidget | None, store: TagStore, title: str, text: str = "", with_color: bool = True, renaming: str | None = None) -> None:
        """Build the dialog that asks for the name, and the colour, of a tag."""
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(scaled(DIALOG_WIDTH))
        self.custom_color: str | None
        self.previous: QAbstractButton | None
        self.store, self.renaming, self.custom_color, self.previous = store, renaming, None, None
        self.name_box = QLineEdit(text)
        self.name_box.setMaxLength(TAG_LIMIT)
        self.name_box.setPlaceholderText("Tag name")
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.preview = QLabel()
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Name:"))
        layout.addWidget(self.name_box)
        layout.addWidget(self.hint)
        self.swatches = QWidget()
        self.group = QButtonGroup(self)
        self.colors: dict[QAbstractButton, str | None] = {}
        if with_color:
            row = QHBoxLayout(self.swatches)
            row.setContentsMargins(0, 0, 0, 0)
            row.addWidget(QLabel("Color:"))
            row.addWidget(self._button("None", None, "No color"))
            for title_, color in PRESET_COLORS:
                row.addWidget(self._button("", color, title_))
            self.custom = self._button("Custom…", None, "Choose any color")
            self.colors[self.custom] = None
            self.custom.clicked.connect(self._custom)
            row.addWidget(self.custom)
            row.addStretch(1)
            self.group.buttons()[0].setChecked(True)
            self.previous = self.group.buttons()[0]
            layout.addWidget(self.swatches)
            layout.addWidget(self.preview)
        layout.addWidget(self.buttons)
        self.name_box.textChanged.connect(self._update)
        self.group.buttonClicked.connect(self._chosen)
        self._update()

    def _button(self, text: str, color: str | None, tip: str) -> QToolButton:
        """Build a button that chooses a colour."""
        button = QToolButton()
        button.setCheckable(True)
        button.setToolTip(tip)
        if text:
            button.setText(text)
        else:
            button.setIcon(swatch(color))  # type: ignore[arg-type]
            button.setIconSize(QSize(SWATCH_BUTTON, SWATCH_BUTTON))
        self.colors[button] = color
        self.group.addButton(button)
        return button

    def _chosen(self, button: QAbstractButton) -> None:
        """Remember the colour button that was clicked, and show a preview."""
        if button is not self.custom:
            self.previous = button
        self._update()

    def _custom(self) -> None:
        """Ask for a custom colour, or go back to the previous choice."""
        chosen = QColorDialog.getColor(QColor(self.custom_color or PRESET_COLORS[0][1]), self, "Tag color")
        if chosen.isValid():
            self.custom_color = self.colors[self.custom] = chosen.name()
            self.custom.setText("")
            self.custom.setIcon(swatch(self.custom_color))
            self.custom.setIconSize(QSize(SWATCH_BUTTON, SWATCH_BUTTON))
            self.previous = self.custom
        else:
            self.previous.setChecked(True)
        self._update()

    def name(self) -> str:
        """Give the name that was typed."""
        return TagStore.clean(self.name_box.text())

    def color(self) -> str | None:
        """Give the chosen colour, or None."""
        button = self.group.checkedButton()
        return self.colors.get(button) if button else None

    def _update(self) -> None:
        """Show the preview and say if the name is taken."""
        name = self.name()
        existing = self.store.find(name) if name else None
        taken = existing is not None and existing != self.renaming
        self.ok().setEnabled(bool(name))
        self.swatches.setEnabled(not (taken and self.renaming is None))
        self.hint.setText(
            "" if not taken else (f"A tag named “{existing}” already exists; the two will be merged." if self.renaming else f"The tag “{existing}” already exists and will be used as it is.")
        )
        color = self.color() if self.swatches.isEnabled() else self.store.color(existing)  # type: ignore[arg-type]
        palette = self.palette()
        fill = QColor(color) if color else palette.color(QPalette.ColorRole.Mid)
        ink = text_on(fill) if color else palette.color(QPalette.ColorRole.WindowText)
        self.preview.setText(name or "Tag name")
        self.preview.setStyleSheet(f"background: {fill.name()}; color: {ink.name()}; border-radius: {PREVIEW_RADIUS}px; padding: 3px 12px;")
        self.preview.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)

    def ok(self) -> QPushButton | None:
        """Give the OK button."""
        return self.buttons.button(QDialogButtonBox.StandardButton.Ok)

    def accept(self) -> None:
        """Close the dialog if a name was typed."""
        if self.name():
            super().accept()


def new_tag(parent: QWidget | None, store: TagStore) -> str | None:
    """Ask for a new tag and create it; give its name, or None if cancelled."""
    dialog = TagNameDialog(parent, store, "New tag")
    if not dialog.exec():
        return None
    existing = store.find(dialog.name())
    name = store.create(dialog.name())
    if existing is None and dialog.color():
        store.set_color(name, dialog.color())  # type: ignore[arg-type]
    return name


class NoteDialog(QDialog):
    def __init__(self, parent: QWidget | None, label: str, text: str = "") -> None:
        """Build the dialog that edits the note of an item."""
        super().__init__(parent)
        self.setWindowTitle("Note")
        self.setMinimumWidth(scaled(NOTE_WIDTH))
        self.editor = QPlainTextEdit(text)
        self.editor.setPlaceholderText("Your observations about this item — stored in the case file and included in reports")
        self.editor.setMinimumHeight(scaled(NOTE_HEIGHT))
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        about = QLabel(label)
        about.setWordWrap(True)
        layout.addWidget(about)
        layout.addWidget(self.editor)
        layout.addWidget(self.buttons)

    def text(self) -> str:
        """Give the text of the note."""
        return self.editor.toPlainText()


def edit_note(parent: QWidget | None, store: TagStore, key: str, label: str = "") -> None:
    """Ask for the note of an item and save it."""
    dialog = NoteDialog(parent, label or key, store.note(key))
    if dialog.exec():
        store.set_note(key, dialog.text())


def fill_tag_menu(menu: QMenu, store: TagStore, keys: Sequence[str], parent: QWidget | None) -> None:
    """Fill a menu with a checkable entry for each tag, for putting tags on the items with these keys."""
    counts = Counter(name for key in keys for name in store.items.get(key, ()))
    for name in store.names:
        have = counts[name]
        everything = have == len(keys)
        action = menu.addAction(name.replace("&", "&&") if everything or not have else f"{name.replace('&', '&&')}  ({have} of {len(keys)})")
        action.setCheckable(True)
        action.setChecked(everything)
        if store.color(name):
            action.setIcon(swatch(store.color(name)))  # type: ignore[arg-type]
        action.triggered.connect(lambda _=False, name=name, on=not everything: store.assign(keys, name, on))
    if store.names:
        menu.addSeparator()
    menu.addAction("New tag…").triggered.connect(lambda: _tag_rows(parent, store, keys))
    remove = menu.addAction("Remove all tags from the selection")
    remove.setEnabled(bool(counts))
    remove.triggered.connect(lambda: store.clear_keys(keys))
    if len(keys) == 1:
        menu.addSeparator()
        menu.addAction("Edit note…" if store.note(keys[0]) else "Add note…").triggered.connect(lambda: edit_note(parent, store, keys[0]))


def _tag_rows(parent: QWidget | None, store: TagStore, keys: Sequence[str]) -> None:
    """Ask for a new tag and put it on the items with these keys."""
    name = new_tag(parent, store)
    if name:
        store.assign(keys, name, True)


class ManageDialog(QDialog):
    def __init__(self, parent: QWidget | None, store: TagStore) -> None:
        """Build the dialog that renames, recolours and deletes tags."""
        super().__init__(parent)
        self.setWindowTitle("Manage tags")
        self.resize(380, 320)
        self.store = store
        self.names = QListWidget()
        rename, self.color_button, delete, close = QPushButton("Rename…"), QPushButton("Color"), QPushButton("Delete…"), QPushButton("Close")
        rename.clicked.connect(self._rename)
        self.color_button.clicked.connect(self._color)
        delete.clicked.connect(self._delete)
        close.clicked.connect(self.accept)
        buttons = QHBoxLayout()
        for button in (rename, self.color_button, delete):
            buttons.addWidget(button)
        buttons.addStretch(1)
        buttons.addWidget(close)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Renaming a tag to the name of another tag merges the two."))
        layout.addWidget(self.names, 1)
        layout.addLayout(buttons)
        store.changed.connect(self._fill)
        self._fill()

    def _fill(self) -> None:
        """List the tags with the number of items of each."""
        current = self._current()
        self.names.clear()
        for name in self.store.names:
            item = QListWidgetItem(f"{name}  ({self.store.count(name):,} {'item' if self.store.count(name) == 1 else 'items'})")
            item.setData(NAME_ROLE, name)
            item.setIcon(swatch(self.store.color(name) or CLEAR_COLOR))
            self.names.addItem(item)
            if name == current:
                self.names.setCurrentItem(item)

    def _current(self) -> str | None:
        """Give the chosen tag, or None."""
        item = self.names.currentItem()
        return item.data(NAME_ROLE) if item else None

    def _rename(self) -> None:
        """Ask for a new name for the chosen tag."""
        name = self._current()
        if name is None:
            return
        dialog = TagNameDialog(self, self.store, "Rename tag", text=name, with_color=False, renaming=name)
        if dialog.exec():
            self.store.rename(name, dialog.name())

    def _color(self) -> None:
        """Show the menu that sets the colour of the chosen tag."""
        name = self._current()
        if name is not None:
            color_menu(self, self.store, name).exec(self.color_button.mapToGlobal(self.color_button.rect().bottomLeft()))

    def _delete(self) -> None:
        """Delete the chosen tag after asking."""
        name = self._current()
        if name is None:
            return
        answer = QMessageBox.question(self, "Delete tag", f"Delete the tag “{name}”? It will be removed from {self.store.count(name):,} items.")
        if answer == QMessageBox.StandardButton.Yes:
            self.store.delete(name)
