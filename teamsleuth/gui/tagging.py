import re
from collections import Counter

from PyQt6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QPainter, QPalette, QPixmap
from PyQt6.QtWidgets import (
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

    def __init__(self, parent=None):
        super().__init__(parent)
        self.names = []
        self.items = {}
        self.colors = {}
        self.notes = {}
        self.selected = set()
        self.match_all = False

    def note(self, key):
        return self.notes.get(key, "")

    def set_note(self, key, text):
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

    def color(self, name):
        return self.colors.get(name)

    def set_color(self, name, color):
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

    def names_for(self, key):
        tags = self.items.get(key)
        return [name for name in self.names if name in tags] if tags else []

    @staticmethod
    def clean(name):
        return " ".join(name.split())[:TAG_LIMIT]

    def find(self, name):
        wanted = self.clean(name).casefold()
        return next((existing for existing in self.names if existing.casefold() == wanted), None)

    def create(self, name):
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

    def count(self, name):
        return sum(1 for tags in self.items.values() if name in tags)

    def label(self, key):
        return ", ".join(self.names_for(key))

    def assign(self, keys, name, on):
        changed = []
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

    def clear_keys(self, keys):
        removed = [key for key in keys if self.items.pop(key, None)]
        if removed:
            audit.record("All tags removed", f"{len(removed):,} item(s): {audit.keys_text(removed)}")
            self.changed.emit()

    def rename(self, old, new):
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

    def delete(self, name):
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

    def select(self, name, on):
        self.selected.add(name) if on else self.selected.discard(name)
        self.filter_changed.emit()

    def select_none(self):
        self.selected = set()
        self.filter_changed.emit()

    def set_match_all(self, on):
        self.match_all = on
        self.filter_changed.emit()

    def matches(self, key):
        tags = self.items.get(key, ())
        return self.selected.issubset(tags) if self.match_all else not self.selected.isdisjoint(tags)

    def to_data(self):
        data = {
            "format": FORMAT,
            "tags": list(self.names),
            "items": {key: [name for name in self.names if name in tags] for key, tags in self.items.items()},
        }
        if self.colors:
            data["colors"] = dict(self.colors)
        if self.notes:
            data["notes"] = dict(self.notes)
        return data

    def load(self, data):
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

    def reset(self):
        self.load(None)


def swatch(color):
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


def text_on(color):
    brightness = 0.299 * color.redF() + 0.587 * color.greenF() + 0.114 * color.blueF()
    return QColor("#000000") if brightness > DARK_TEXT_ABOVE else QColor("#ffffff")


class TagBubbleDelegate(QStyledItemDelegate):
    def __init__(self, store, parent=None):
        super().__init__(parent)
        self.store = store

    def paint(self, painter, option, index):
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

    def layout(self, names, rect, metrics):
        height = min(rect.height() - 2 * BUBBLE_MARGIN, metrics.height() + 2 * BUBBLE_MARGIN)
        top = rect.top() + (rect.height() - height) / 2
        dot_top = rect.top() + (rect.height() - DOT_SIZE) / 2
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

    def helpEvent(self, event, view, option, index):
        if event.type() == QEvent.Type.ToolTip and index.data(TAGS_ROLE):
            spot = QPointF(event.pos())
            for name, shape, dot in self.layout(index.data(TAGS_ROLE), option.rect, option.fontMetrics):
                if dot and shape.adjusted(-DOT_HIT_PADDING, -DOT_HIT_PADDING, DOT_HIT_PADDING, DOT_HIT_PADDING).contains(spot):
                    QToolTip.showText(event.globalPos(), name, view)
                    return True
        return super().helpEvent(event, view, option, index)


def dots_width(count):
    return GRID_LINE + BUBBLE_GAP + count * (DOT_SIZE + BUBBLE_GAP) if count else 0


def color_menu(parent, store, name):
    menu = QMenu(parent)
    for title, color in PRESET_COLORS:
        menu.addAction(swatch(color), title).triggered.connect(lambda _=False, color=color: store.set_color(name, color))
    menu.addSeparator()
    menu.addAction("Custom…").triggered.connect(lambda: _pick_color(parent, store, name))
    clear = menu.addAction("No color")
    clear.setEnabled(store.color(name) is not None)
    clear.triggered.connect(lambda: store.set_color(name, None))
    return menu


def _pick_color(parent, store, name):
    chosen = QColorDialog.getColor(QColor(store.color(name) or PRESET_COLORS[0][1]), parent, f"Color for “{name}”")
    if chosen.isValid():
        store.set_color(name, chosen.name())


class StickyMenu(QMenu):
    def mouseReleaseEvent(self, event):
        action = self.activeAction()
        if action is not None and action.isCheckable() and action.isEnabled():
            action.trigger()
            return
        super().mouseReleaseEvent(event)


class TagNameDialog(QDialog):
    def __init__(self, parent, store, title, text="", with_color=True, renaming=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(DIALOG_WIDTH)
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
        self.colors = {}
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

    def _button(self, text, color, tip):
        button = QToolButton()
        button.setCheckable(True)
        button.setToolTip(tip)
        if text:
            button.setText(text)
        else:
            button.setIcon(swatch(color))
            button.setIconSize(QSize(SWATCH_BUTTON, SWATCH_BUTTON))
        self.colors[button] = color
        self.group.addButton(button)
        return button

    def _chosen(self, button):
        if button is not self.custom:
            self.previous = button
        self._update()

    def _custom(self):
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

    def name(self):
        return TagStore.clean(self.name_box.text())

    def color(self):
        button = self.group.checkedButton()
        return self.colors.get(button) if button else None

    def _update(self):
        name = self.name()
        existing = self.store.find(name) if name else None
        taken = existing is not None and existing != self.renaming
        self.ok().setEnabled(bool(name))
        self.swatches.setEnabled(not (taken and self.renaming is None))
        self.hint.setText(
            "" if not taken else (f"A tag named “{existing}” already exists; the two will be merged." if self.renaming else f"The tag “{existing}” already exists and will be used as it is.")
        )
        color = self.color() if self.swatches.isEnabled() else self.store.color(existing)
        palette = self.palette()
        fill = QColor(color) if color else palette.color(QPalette.ColorRole.Mid)
        ink = text_on(fill) if color else palette.color(QPalette.ColorRole.WindowText)
        self.preview.setText(name or "Tag name")
        self.preview.setStyleSheet(f"background: {fill.name()}; color: {ink.name()}; border-radius: {PREVIEW_RADIUS}px; padding: 3px 12px;")
        self.preview.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)

    def ok(self):
        return self.buttons.button(QDialogButtonBox.StandardButton.Ok)

    def accept(self):
        if self.name():
            super().accept()


def new_tag(parent, store):
    dialog = TagNameDialog(parent, store, "New tag")
    if not dialog.exec():
        return None
    existing = store.find(dialog.name())
    name = store.create(dialog.name())
    if existing is None and dialog.color():
        store.set_color(name, dialog.color())
    return name


class NoteDialog(QDialog):
    def __init__(self, parent, label, text=""):
        super().__init__(parent)
        self.setWindowTitle("Note")
        self.setMinimumWidth(NOTE_WIDTH)
        self.editor = QPlainTextEdit(text)
        self.editor.setPlaceholderText("Your observations about this item — stored in the case file and included in reports")
        self.editor.setMinimumHeight(NOTE_HEIGHT)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        about = QLabel(label)
        about.setWordWrap(True)
        layout.addWidget(about)
        layout.addWidget(self.editor)
        layout.addWidget(self.buttons)

    def text(self):
        return self.editor.toPlainText()


def edit_note(parent, store, key, label=""):
    dialog = NoteDialog(parent, label or key, store.note(key))
    if dialog.exec():
        store.set_note(key, dialog.text())


def fill_tag_menu(menu, store, keys, parent):
    counts = Counter(name for key in keys for name in store.items.get(key, ()))
    for name in store.names:
        have = counts[name]
        everything = have == len(keys)
        action = menu.addAction(name.replace("&", "&&") if everything or not have else f"{name.replace('&', '&&')}  ({have} of {len(keys)})")
        action.setCheckable(True)
        action.setChecked(everything)
        if store.color(name):
            action.setIcon(swatch(store.color(name)))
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


def _tag_rows(parent, store, keys):
    name = new_tag(parent, store)
    if name:
        store.assign(keys, name, True)


class ManageDialog(QDialog):
    def __init__(self, parent, store):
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

    def _fill(self):
        current = self._current()
        self.names.clear()
        for name in self.store.names:
            item = QListWidgetItem(f"{name}  ({self.store.count(name):,} {'item' if self.store.count(name) == 1 else 'items'})")
            item.setData(NAME_ROLE, name)
            item.setIcon(swatch(self.store.color(name) or CLEAR_COLOR))
            self.names.addItem(item)
            if name == current:
                self.names.setCurrentItem(item)

    def _current(self):
        item = self.names.currentItem()
        return item.data(NAME_ROLE) if item else None

    def _rename(self):
        name = self._current()
        if name is None:
            return
        dialog = TagNameDialog(self, self.store, "Rename tag", text=name, with_color=False, renaming=name)
        if dialog.exec():
            self.store.rename(name, dialog.name())

    def _color(self):
        name = self._current()
        if name is not None:
            color_menu(self, self.store, name).exec(self.color_button.mapToGlobal(self.color_button.rect().bottomLeft()))

    def _delete(self):
        name = self._current()
        if name is None:
            return
        answer = QMessageBox.question(self, "Delete tag", f"Delete the tag “{name}”? It will be removed from {self.store.count(name):,} items.")
        if answer == QMessageBox.StandardButton.Yes:
            self.store.delete(name)
