"""Draws a whiteboard from its stored data, as it stood at each stored edit, in a window that can step through the edits and save the drawing."""

from __future__ import annotations

import html
import re
from collections.abc import Sequence
from pathlib import Path
from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QBrush, QColor, QFont, QFontMetricsF, QImage, QPainter, QPen, QPolygonF, QWheelEvent
from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QGraphicsItem,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMessageBox,
    QPushButton,
    QSlider,
    QSplitter,
    QStyleOptionGraphicsItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from teamsleuth import audit, cache, log, sources
from teamsleuth import whiteboard as wb
from teamsleuth.aliases import Row
from teamsleuth.gui.fonts import scaled
from teamsleuth.profiles import PROFILE
from teamsleuth.util import fmt_ts, norm_path

TITLE = "Board view: {name}"
CAPTION = (
    "<b>Drawn by TeamSleuth from the stored data. This is not a screenshot.</b> Places, sizes, colours and text are as stored; "
    "fonts, text wrapping, shapes, ink thickness and emoji size are approximate. Items outlined in <span style='color:#d02020'>red dashes</span> have parts whose state at this point is not stored; "
    "the item changed in the step shown is outlined in <span style='color:#f08000'>orange</span>. Click an item for its details."
)
ITEM_INFO = "<b>{kind}</b><br>{text}<br>Colour: {colour}<br>Place: {x}, {y}<br>Size: {size}<br>Rotation: {rotation}<br>Node ID: {ident}{unknown}"
UNKNOWN_INFO = "<br><span style='color:#d02020'>Not stored at this point: {parts}</span>"
NO_ITEM = "Click an item on the board to see its details."
PICKED_HEADING = "<b>Picked item</b>"
STEPS_HEADING = "<b>Steps</b>"
NAMED = "{name} ({origin})"
ORIGIN_PART = "Data source: {origin}"
STORED_PART = "Stored in: {stored}"
UNSAFE_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
BOARD_INFO = (
    "<b>{name}</b>{where}<br>Created: {created}<br>Last edit: {last}<br>Stored board: sequence {sequence}, {items:,} item(s)<br>"
    "Stored edits: {edits:,} change(s) in {steps:,} step(s){later}{unread}{note}"
)
LATER_INFO = ", {count:,} of them after the stored board"
UNREAD_INFO = "<br>{count:,} stored message(s) could not be read as edits."
UNKNOWN = "unknown"
START_ENTRY = "Before the first stored edit"
STORED_ENTRY = "The board as stored"
STEP_ENTRY = "{sequence}  {time}  {what}"
ENTRY_TEXT = 60
TIME_OF_DAY = slice(11, 19)
NO_NUMBER = "–"
NUMBER_PLACES = 2
SIDE_WIDTH = 380
IMAGE_CAPTION = "Drawn by TeamSleuth from stored data, not a screenshot. {board}. {step}"
SAVE_TITLE = "Save the drawing"
SAVE_FILTER = "PNG image (*.png)"
SAVE_NAME = "{board} at sequence {sequence}.png"
SAVE_FAILED = "The drawing could not be saved to {path}."
OPEN_FAILED = "This board could not be read again from where it was found ({error})."
NO_ROW = "Select a row of the board to draw first."
STEP_COUNT = "Step {number:,} of {total:,}"
UNKNOWN_TEXT = "[text at this point not stored]"
UNKNOWN_TIP = "Not stored at this point: {parts}"
OTHER_LABEL = "{kind}\n(not drawn)"
BOARD_BACKGROUND = QColor(250, 250, 248)
INK = QColor(32, 32, 32)
UNKNOWN_COLOUR = QColor(208, 32, 32)
TOUCHED_COLOUR = QColor(240, 128, 0)
SELECTED_COLOUR = QColor(0, 120, 215)
OTHER_COLOUR = QColor(120, 120, 120)
STICKY_EDGE = QColor(0, 0, 0, 40)
DEFAULT_FONT = "Segoe UI"
DEFAULT_SIZE = 24.0
SMALLEST_SIZE = 6.0
SHRINK = 0.9
STICKY_PADDING = 0.08
OTHER_SIZE = (160.0, 100.0)
TEXT_HEIGHT_LINES = 1.4
MARK_WIDTH = 6.0
MARGIN = 200.0
ZOOM_STEP = 1.15
WHEEL_NOTCH = 120
LARGEST_IMAGE = 8000
CAPTION_LINES = 4
CAPTION_SHARE = 90
CAPTION_FONT_PX = 22
WINDOW_SIZE = (1500, 950)
WEIGHTS = {"bold": QFont.Weight.Bold, "semi-bold": QFont.Weight.DemiBold, "semibold": QFont.Weight.DemiBold, "light": QFont.Weight.Light}
ALIGNS = {"center": Qt.AlignmentFlag.AlignCenter, "topLeft": Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop}
WRAP = Qt.TextFlag.TextWordWrap.value
EMOJI_FONT = "Segoe UI Emoji"
EMOJI_SHARE = 0.8
PICTURE_ADDRESS = "/attachments/{stored}/content"
PICTURE_INFO = "<br>Picture from the web cache: {address}"
Pictures = dict[str, tuple[QImage, str]]


def _colour(value: tuple[int, int, int, int] | None) -> QColor | None:
    """Give a Qt colour for stored red, green, blue and alpha."""
    return QColor(*value) if value is not None else None


def _short(text: str) -> str:
    """Give the start of a text on one line."""
    line = " / ".join(part for part in text.splitlines() if part)
    return line if len(line) <= ENTRY_TEXT else line[: ENTRY_TEXT - 1] + "…"


def _number(value: float | None) -> str:
    """Write a number briefly; a dash when there is none."""
    return NO_NUMBER if value is None else f"{value:.{NUMBER_PLACES}f}".rstrip("0").rstrip(".")


def _font(item: wb.Drawn, size: float) -> QFont:
    """Give the font an item's text is drawn in, at a size."""
    font = QFont()
    font.setFamilies([*filter(None, (name.strip() for name in item.font_family.split(","))), DEFAULT_FONT])
    font.setPixelSize(max(1, round(size)))
    font.setWeight(WEIGHTS.get(item.font_weight, QFont.Weight.Normal))
    return font


def fitted_font(item: wb.Drawn, text: str, area: QRectF) -> QFont:
    """Give the largest font, up to the stored size, at which the text fits the area."""
    size = item.font_size or DEFAULT_SIZE
    while size > SMALLEST_SIZE:
        font = _font(item, size)
        needed = QFontMetricsF(font).boundingRect(QRectF(0, 0, area.width(), 1e6), WRAP, text)
        if needed.height() <= area.height() and needed.width() <= area.width():
            return font
        size *= SHRINK
    return _font(item, SMALLEST_SIZE)


class BoardItem(QGraphicsItem):
    def __init__(self, drawn: wb.Drawn, picture: tuple[QImage, str] | None = None) -> None:
        """Set up one item of the board, placed where it is stored."""
        super().__init__()
        self.drawn = drawn
        self.picture = picture[0] if picture else None
        self.text = UNKNOWN_TEXT if "text" in drawn.unknown else drawn.text
        width, height = drawn.width, drawn.height
        if drawn.kind == wb.OTHER_KIND or width is None:
            width, height = (width, height) if width is not None and height is not None else OTHER_SIZE
        if height is None:
            font = _font(drawn, drawn.font_size or DEFAULT_SIZE)
            height = max(QFontMetricsF(font).boundingRect(QRectF(0, 0, width, 1e6), WRAP, self.text or " ").height(), (drawn.font_size or DEFAULT_SIZE) * TEXT_HEIGHT_LINES)
        self.box = QRectF(0, 0, width, height)
        self.setPos(drawn.x, drawn.y)
        self.setTransformOriginPoint(self.box.center())
        self.setRotation(drawn.rotation)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        tip =[drawn.kind, drawn.text] + ([UNKNOWN_TIP.format(parts=", ".join(sorted(drawn.unknown)))] if drawn.unknown else [])
        self.setToolTip("\n".join(filter(None, tip)))

    def boundingRect(self) -> QRectF:
        """Give the area the item draws in, with room for its outline."""
        return self.box.adjusted(-MARK_WIDTH, -MARK_WIDTH, MARK_WIDTH, MARK_WIDTH)

    def paint(self, painter: QPainter | None, option: QStyleOptionGraphicsItem | None, widget: QWidget | None = None) -> None:
        """Draw the item: its shape or note, its text, and any marks."""
        if painter is None:
            return
        drawn = self.drawn
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if drawn.strokes:
            painter.setPen(QPen(_colour(drawn.stroke) or INK, drawn.stroke_width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            for points in drawn.strokes:
                painter.drawPolyline(QPolygonF([QPointF(*point) for point in points]))
        elif self.picture is not None:
            painter.drawImage(self.box, self.picture)
        elif drawn.kind == "Emoji":
            font = QFont(EMOJI_FONT)
            font.setPixelSize(max(1, round(self.box.height() * EMOJI_SHARE)))
            painter.setFont(font)
            painter.setPen(UNKNOWN_COLOUR)
            painter.drawText(self.box, Qt.AlignmentFlag.AlignCenter, self.text)
        elif drawn.kind in (wb.OTHER_KIND, "Ink", "Picture"):
            painter.setPen(QPen(OTHER_COLOUR, 2, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(self.box)
            painter.setFont(_font(drawn, DEFAULT_SIZE))
            painter.drawText(self.box, Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, OTHER_LABEL.format(kind=drawn.kind))
        else:
            fill = _colour(drawn.fill)
            stroke = _colour(drawn.stroke)
            painter.setBrush(QBrush(fill) if fill is not None else Qt.BrushStyle.NoBrush)
            if drawn.kind == "Sticky note":
                painter.setPen(QPen(STICKY_EDGE, 1))
            elif stroke is not None and stroke.alpha() and drawn.stroke_width:
                painter.setPen(QPen(stroke, drawn.stroke_width))
            else:
                painter.setPen(Qt.PenStyle.NoPen)
            if drawn.kind != "Text":
                if drawn.shape == "ellipse":
                    painter.drawEllipse(self.box)
                else:
                    painter.drawRect(self.box)
            self._paint_text(painter)
        if drawn.unknown:
            painter.setPen(QPen(UNKNOWN_COLOUR, MARK_WIDTH / 2, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(self.box)
        for show, colour, style in ((drawn.touched, TOUCHED_COLOUR, Qt.PenStyle.SolidLine), (self.isSelected(), SELECTED_COLOUR, Qt.PenStyle.DotLine)):
            if show:
                painter.setPen(QPen(colour, MARK_WIDTH, style))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(self.box.adjusted(-MARK_WIDTH / 2, -MARK_WIDTH / 2, MARK_WIDTH / 2, MARK_WIDTH / 2))

    def _paint_text(self, painter: QPainter) -> None:
        """Draw the item's text, made smaller where it would not fit."""
        if not self.text:
            return
        padding = self.box.width() * STICKY_PADDING if self.drawn.kind == "Sticky note" else 0.0
        area = self.box.adjusted(padding, padding, -padding, -padding)
        painter.setFont(fitted_font(self.drawn, self.text, area))
        unknown = "text" in self.drawn.unknown
        painter.setPen(OTHER_COLOUR if unknown else _colour(self.drawn.text_colour) or INK)
        align = ALIGNS.get(self.drawn.align, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        painter.drawText(area, align | Qt.TextFlag.TextWordWrap, self.text)


def board_scene(state: wb.BoardState, pictures: Pictures | None = None) -> QGraphicsScene:
    """Build the scene of a board as it stood at one step."""
    scene = QGraphicsScene()
    for drawn in state.items:
        scene.addItem(BoardItem(drawn, (pictures or {}).get(drawn.picture)))
    area = scene.itemsBoundingRect().adjusted(-MARGIN, -MARGIN, MARGIN, MARGIN)
    scene.setSceneRect(area)
    scene.setBackgroundBrush(QBrush(BOARD_BACKGROUND))
    return scene


def board_image(state: wb.BoardState, board: str, pictures: Pictures | None = None) -> QImage:
    """Draw a board step as a picture, with a caption saying it was drawn, not captured."""
    scene = board_scene(state, pictures)
    area = scene.sceneRect()
    scale = min(1.0, LARGEST_IMAGE / max(area.width(), area.height(), 1.0))
    width = round(area.width() * scale)
    font = QFont(DEFAULT_FONT)
    font.setPixelSize(max(CAPTION_FONT_PX, width // CAPTION_SHARE))
    caption = font.pixelSize() * CAPTION_LINES
    image = QImage(width, round(area.height() * scale) + caption, QImage.Format.Format_ARGB32)
    image.fill(BOARD_BACKGROUND)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setFont(font)
    painter.setPen(INK)
    painter.drawText(QRectF(font.pixelSize(), 0, width - 2 * font.pixelSize(), caption), Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap, IMAGE_CAPTION.format(board=board, step=state.label))
    scene.render(painter, QRectF(0, caption, width, image.height() - caption), area)
    painter.end()
    return image


class BoardCanvas(QGraphicsView):
    def __init__(self, parent: QWidget | None = None) -> None:
        """Set up a view that pans by dragging and zooms with the wheel."""
        super().__init__(parent)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)

    def wheelEvent(self, event: QWheelEvent | None) -> None:
        """Zoom in or out around the pointer."""
        if event is None:
            return
        factor = ZOOM_STEP ** (event.angleDelta().y() / WHEEL_NOTCH)
        self.scale(factor, factor)

    def fit(self) -> None:
        """Show the whole board."""
        if self.scene() is not None:
            self.fitInView(self.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)


class BoardWindow(QDialog):
    def __init__(self, board: wb.Board, name: str, parent: QWidget | None = None, origin: str = "", stored: str = "", pictures: Pictures | None = None) -> None:
        """Build the window that draws a board and steps through its stored edits, naming the data source and place it came from."""
        super().__init__(parent)
        self.board, self.name, self.origin = board, name, origin
        self.pictures: Pictures = pictures or {}
        self.named = NAMED.format(name=name, origin=origin) if origin else name
        self.where = [part for part, value in ((ORIGIN_PART.format(origin=origin), origin), (STORED_PART.format(stored=stored), stored)) if value]
        self.setWindowTitle(TITLE.format(name=self.named))
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(*WINDOW_SIZE)
        self.tree = wb.stored_tree(board)
        self.changes, unread = wb.changes_in(board, self.tree)
        self.steps: Sequence[int] = wb.step_sequences(board, self.changes)
        self.state: wb.BoardState | None = None
        caption = QLabel(CAPTION)
        caption.setWordWrap(True)
        self.canvas = BoardCanvas()
        later = sum(board.sequence is not None and change.sequence > board.sequence for change in self.changes)
        last = board.last_edit or {}
        self.info = QLabel(
            BOARD_INFO.format(
                name=html.escape(name),
                where="".join(f"<br>{html.escape(part)}" for part in self.where),
                created=fmt_ts(board.created) or UNKNOWN,
                last=html.escape(" by ".join(filter(None, (fmt_ts(last.get("timestamp")), wb.person(last.get("user") or {})))) or UNKNOWN),
                sequence=board.sequence if board.sequence is not None else UNKNOWN,
                items=len(wb.items(self.tree)),
                edits=len(self.changes),
                steps=len(self.steps),
                later=LATER_INFO.format(count=later) if later else "",
                unread=UNREAD_INFO.format(count=unread) if unread else "",
                note=f"<br>{html.escape(board.note)}" if board.note else "",
            )
        )
        self.info.setWordWrap(True)
        self.info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.step_list = QListWidget()
        self.step_list.addItems([self._entry(sequence) for sequence in self.steps])
        self.step_list.currentRowChanged.connect(lambda row: self.slider.setValue(row) if row >= 0 else None)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, len(self.steps) - 1)
        self.slider.setPageStep(1)
        self.count = QLabel()
        self.step = QLabel()
        self.step.setWordWrap(True)
        self.step.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.notes = QLabel()
        self.notes.setWordWrap(True)
        self.buttons: dict[str, QPushButton] = {}
        moves = QHBoxLayout()
        for label, move in (("First", lambda: 0), ("Previous", lambda: self.slider.value() - 1), ("Next", lambda: self.slider.value() + 1), ("Last", lambda: len(self.steps) - 1), ("As stored", self.stored_index)):
            button = QPushButton(label)
            button.clicked.connect(lambda _=False, move=move: self.slider.setValue(move()))
            self.buttons[label] = button
            moves.addWidget(button)
        moves.addWidget(self.slider, 1)
        moves.addWidget(self.count)
        tools = QHBoxLayout()
        for label, action in (("Fit to window", self.canvas.fit), ("Save PNG…", self.save), ("Close", self.close)):
            button = QPushButton(label)
            button.clicked.connect(lambda _=False, action=action: action())
            self.buttons[label] = button
            tools.addWidget(button)
        tools.insertStretch(2)
        self.details = QTextBrowser()
        self.details.setHtml(NO_ITEM)
        side = QWidget()
        column = QVBoxLayout(side)
        column.setContentsMargins(0, 0, 0, 0)
        for widget, stretch in ((self.info, 0), (QLabel(STEPS_HEADING), 0), (self.step_list, 3), (QLabel(PICKED_HEADING), 0), (self.details, 2)):
            column.addWidget(widget, stretch)
        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self.canvas)
        split.addWidget(side)
        split.setStretchFactor(0, 1)
        split.setSizes([WINDOW_SIZE[0] - scaled(SIDE_WIDTH), scaled(SIDE_WIDTH)])
        layout = QVBoxLayout(self)
        layout.addWidget(caption)
        layout.addWidget(split, 1)
        layout.addLayout(moves)
        layout.addWidget(self.step)
        layout.addWidget(self.notes)
        layout.addLayout(tools)
        self.slider.valueChanged.connect(self.show_step)
        self.slider.setValue(self.stored_index())
        self.show_step(self.slider.value())
        self.canvas.fit()

    def _entry(self, sequence: int) -> str:
        """Give the line that lists a step."""
        now = [change for change in self.changes if change.sequence == sequence]
        if not now:
            return START_ENTRY if self.changes else STORED_ENTRY
        what = "; ".join(dict.fromkeys(f"{kind}: {_short(value or wb.item_label(wb.item_of_change(change, self.tree)))}" for change in now for kind, value in [wb.described(change, self.board)]))
        return STEP_ENTRY.format(sequence=sequence, time=fmt_ts(now[0].time)[TIME_OF_DAY], what=what)

    def stored_index(self) -> int:
        """Give the step that shows the board as stored."""
        stored = self.board.sequence
        indexes = [number for number, sequence in enumerate(self.steps) if stored is None or sequence <= stored]
        return indexes[-1] if indexes else 0

    def show_step(self, number: int) -> None:
        """Draw the board as it stood at a step, keeping the zoom and place."""
        self.state = wb.state_at(self.board, self.tree, self.changes, self.steps[number])
        transform, centre = self.canvas.transform(), self.canvas.mapToScene(self.canvas.viewport().rect().center())
        kept = self._drop_scene()
        scene = board_scene(self.state, self.pictures)
        scene.selectionChanged.connect(self.show_item)
        self.canvas.setScene(scene)
        if kept:
            self.canvas.setTransform(transform)
            self.canvas.centerOn(centre)
        self.details.setHtml(NO_ITEM)
        self.count.setText(STEP_COUNT.format(number=number + 1, total=len(self.steps)))
        self.step.setText(self.state.label)
        self.notes.setText(" ".join(self.state.notes))
        self.notes.setVisible(bool(self.state.notes))
        self.step_list.blockSignals(True)
        self.step_list.setCurrentRow(number)
        self.step_list.blockSignals(False)
        for label, off in (("First", number == 0), ("Previous", number == 0), ("Next", number == len(self.steps) - 1), ("Last", number == len(self.steps) - 1)):
            self.buttons[label].setEnabled(not off)

    def _drop_scene(self) -> bool:
        """Take the drawn step off the canvas and let it go, cut off first so its last signals reach nothing; tell whether there was one."""
        old = self.canvas.scene()
        if old is None:
            return False
        old.selectionChanged.disconnect(self.show_item)
        self.canvas.setScene(None)
        old.deleteLater()
        return True

    def show_item(self) -> None:
        """Show the details of the item picked on the board."""
        scene = self.canvas.scene()
        picked = [item for item in scene.selectedItems() if isinstance(item, BoardItem)] if scene is not None else []
        if not picked:
            self.details.setHtml(NO_ITEM)
            return
        drawn = picked[0].drawn
        self.details.setHtml(
            ITEM_INFO.format(
                kind=html.escape(drawn.kind),
                text=html.escape(picked[0].text).replace("\n", "<br>") or "<i>no text</i>",
                colour=html.escape(drawn.colour) or NO_NUMBER,
                x=_number(drawn.x),
                y=_number(drawn.y),
                size=f"{_number(drawn.width)} × {_number(drawn.height)}",
                rotation=_number(drawn.rotation),
                ident=NO_NUMBER if drawn.ident in (None, wb.NO_VALUE) else html.escape(str(drawn.ident)),
                unknown=UNKNOWN_INFO.format(parts=", ".join(sorted(drawn.unknown))) if drawn.unknown else "",
            )
            + (PICTURE_INFO.format(address=html.escape(self.pictures[drawn.picture][1])) if drawn.picture in self.pictures else "")
        )

    def save(self) -> None:
        """Save the drawing of the step shown as a PNG picture."""
        if self.state is None:
            return
        stem = NAMED.format(name=Path(self.name).stem, origin=self.origin) if self.origin else Path(self.name).stem
        chosen, _ = QFileDialog.getSaveFileName(self, SAVE_TITLE, SAVE_NAME.format(board=UNSAFE_NAME.sub("_", stem), sequence=self.state.sequence), SAVE_FILTER)
        if not chosen:
            return
        target = norm_path(chosen)
        described = "; ".join([self.name, *self.where])
        if not board_image(self.state, described, self.pictures).save(target, "PNG"):
            QMessageBox.warning(self, SAVE_TITLE, SAVE_FAILED.format(path=target))
            return
        audit.record("Whiteboard drawing saved", f"{described}; at sequence {self.state.sequence} to {target}")


def board_pictures(board: wb.Board, entries: Sequence[Row]) -> Pictures:
    """Find the board's picture files in the web cache, each with the address it was cached from."""
    found: Pictures = {}
    for blob, stored in board.redirects.items():
        for entry in entries:
            if PICTURE_ADDRESS.format(stored=stored) in str(entry.get("url")):
                image = QImage.fromData(cache.read_body(entry))
                if not image.isNull():
                    found[blob] = (image, str(entry["url"]))
                    break
    return found


def open_board(row: Row | None, parent: QWidget | None, entries: Sequence[Row] = ()) -> BoardWindow | None:
    """Open the board view for the board a table row belongs to."""
    if row is None:
        QMessageBox.information(parent, TITLE.format(name=""), NO_ROW)
        return None
    try:
        board = wb.row_board(row, lambda path: wb.file_boards(sources.resolve(path)))
        window = BoardWindow(board, str(row.get("board") or ""), parent, str(row.get(PROFILE) or ""), str(row.get("source") or ""), board_pictures(board, entries))
    except (OSError, wb.Unreadable, KeyError, TypeError, AttributeError) as failure:
        log.warning("The whiteboard of %s could not be drawn: %s", row.get("board"), failure)
        QMessageBox.warning(parent, TITLE.format(name=row.get("board") or ""), OPEN_FAILED.format(error=failure))
        return None
    window.show()
    return window

