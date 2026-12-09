"""Draws TeamSleuth's own title bars and window edges under Wayland when Qt leaves windows undecorated, as GNOME gives Qt windows no frame and Qt's own title bars have no edge; also quiets a harmless Wayland warning when menus close."""

from __future__ import annotations

import os
import sys

from PyQt6.QtCore import QEvent, QMessageLogContext, QObject, QPoint, QPointF, QRect, QRectF, Qt, QtMsgType, qInstallMessageHandler
from PyQt6.QtGui import QColor, QGuiApplication, QMouseEvent, QPainter, QPaintEvent, QPalette, QPen
from PyQt6.QtWidgets import QAbstractButton, QApplication, QDialog, QHBoxLayout, QWidget

from teamsleuth.gui.fonts import scaled
from teamsleuth.scheme import mix

NO_DECORATION = "QT_WAYLAND_DISABLE_WINDOWDECORATION"
TITLE_HEIGHT = 30
EDGE = 4
GRAB_WARNING = "This plugin supports grabbing the mouse only for popup windows"


def pass_qt_message(kind: QtMsgType, context: QMessageLogContext, message: str | None) -> None:
    """Print Qt's messages as Qt would, except Wayland's harmless warning when a menu closes."""
    if message != GRAB_WARNING and sys.stderr is not None:
        sys.stderr.write(f"{message}\n")


def quiet_grab_warning() -> None:
    """Stop Qt's Wayland plugin printing a warning each time a menu is closed by clicking its title again."""
    qInstallMessageHandler(pass_qt_message)


def ask_for_no_decorations() -> None:
    """Before Qt starts on GNOME, ask its Wayland support to leave windows undecorated, unless a Qt title bar style was chosen."""
    desktops = os.environ.get("XDG_CURRENT_DESKTOP", "").casefold().split(":")
    if "gnome" in desktops and "QT_WAYLAND_DECORATION" not in os.environ:
        os.environ.setdefault(NO_DECORATION, "1")


def wants_own_frames() -> bool:
    """Tell whether windows are shown undecorated under Wayland, so TeamSleuth has to draw their title bars and edges."""
    return QGuiApplication.platformName().startswith("wayland") and os.environ.get(NO_DECORATION) == "1"


def line_color(palette: QPalette) -> QColor:
    """Give the colour of a window's edge: between the text and the background."""
    return mix(palette.color(QPalette.ColorRole.WindowText), palette.color(QPalette.ColorRole.Window), 0.6)


def is_full(window: QWidget) -> bool:
    """Tell whether a window fills the screen, maximised or full screen, and so needs no edge."""
    return bool(window.windowState() & (Qt.WindowState.WindowMaximized | Qt.WindowState.WindowFullScreen))


def can_resize(window: QWidget) -> bool:
    """Tell whether a window can be resized by dragging its edge."""
    return window.minimumSize() != window.maximumSize() and not is_full(window)


def edges_at(window: QWidget, point: QPoint) -> Qt.Edge:
    """Give the edges of a window a point lies on, within the band that resizes it."""
    band = scaled(EDGE)
    edges = Qt.Edge(0)
    if point.x() < band:
        edges |= Qt.Edge.LeftEdge
    if point.x() >= window.width() - band:
        edges |= Qt.Edge.RightEdge
    if point.y() < band:
        edges |= Qt.Edge.TopEdge
    if point.y() >= window.height() - band:
        edges |= Qt.Edge.BottomEdge
    return edges


def resize_cursor(edges: Qt.Edge) -> Qt.CursorShape | None:
    """Give the pointer shape for resizing at some edges, or None away from them."""
    if edges in (Qt.Edge.LeftEdge | Qt.Edge.TopEdge, Qt.Edge.RightEdge | Qt.Edge.BottomEdge):
        return Qt.CursorShape.SizeFDiagCursor
    if edges in (Qt.Edge.RightEdge | Qt.Edge.TopEdge, Qt.Edge.LeftEdge | Qt.Edge.BottomEdge):
        return Qt.CursorShape.SizeBDiagCursor
    if edges in (Qt.Edge.LeftEdge, Qt.Edge.RightEdge):
        return Qt.CursorShape.SizeHorCursor
    if edges in (Qt.Edge.TopEdge, Qt.Edge.BottomEdge):
        return Qt.CursorShape.SizeVerCursor
    return None


def follow_edge(window: QWidget, widget: QWidget, point: QPointF) -> Qt.Edge:
    """Show the resize pointer on a widget when a point on it is at a resizable window's edge, and give those edges."""
    edges = edges_at(window, widget.mapTo(window, point.toPoint())) if can_resize(window) else Qt.Edge(0)
    shape = resize_cursor(edges)
    if shape is None:
        widget.unsetCursor()
    else:
        widget.setCursor(shape)
    return edges


def toggle_maximized(window: QWidget) -> None:
    """Maximise a window, or give it back its own size if it is maximised."""
    if window.isMaximized():
        window.showNormal()
    else:
        window.showMaximized()


class Edge(QWidget):
    def __init__(self, window: QWidget) -> None:
        """Lay a see-through layer over a window that draws a line around its edge and lets clicks through."""
        super().__init__(window)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def paintEvent(self, event: QPaintEvent | None) -> None:
        """Draw a one-pixel line around the window."""
        painter = QPainter(self)
        painter.setPen(line_color(self.palette()))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))


class TitleButton(QAbstractButton):
    def __init__(self, kind: str, tip: str, parent: QWidget) -> None:
        """Make a minimise, maximise or close button for a title bar."""
        super().__init__(parent)
        self.kind = kind
        self.setToolTip(tip)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setFixedSize(scaled(40), scaled(TITLE_HEIGHT))

    def paintEvent(self, event: QPaintEvent | None) -> None:
        """Draw the button's symbol, on a highlight while the pointer is over it."""
        painter = QPainter(self)
        palette = self.palette()
        text = palette.color(QPalette.ColorRole.WindowText)
        if self.underMouse():
            hover = QColor("#c42b1c") if self.kind == "close" else mix(palette.color(QPalette.ColorRole.Window), text, 0.15)
            painter.fillRect(self.rect(), hover)
            if self.kind == "close":
                text = QColor("white")
        elif not self.window().isActiveWindow():
            text = mix(text, palette.color(QPalette.ColorRole.Window), 0.5)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(text, max(1.0, scaled(10) / 10)))
        size = scaled(10)
        box = QRectF(self.width() / 2 - size / 2, self.height() / 2 - size / 2, size, size)
        if self.kind == "minimize":
            painter.drawLine(QPointF(box.left(), box.center().y()), QPointF(box.right(), box.center().y()))
        elif self.kind == "maximize" and self.window().isMaximized():
            gap = size / 4
            painter.drawRect(box.adjusted(0, gap, -gap, 0))
            painter.drawPolyline(*[QPointF(box.left() + gap, box.top() + gap), QPointF(box.left() + gap, box.top()), box.topRight(), QPointF(box.right(), box.bottom() - gap), QPointF(box.right() - gap, box.bottom() - gap)])
        elif self.kind == "maximize":
            painter.drawRect(box)
        else:
            painter.drawLine(box.topLeft(), box.bottomRight())
            painter.drawLine(box.topRight(), box.bottomLeft())


class TitleBar(QWidget):
    def __init__(self, window: QWidget) -> None:
        """Make a title bar for a window: its icon and title, which drag the window, and its buttons; a dialog gets only a close button."""
        super().__init__(window)
        self.owner = window
        self.setFixedHeight(scaled(TITLE_HEIGHT))
        self.setMouseTracking(True)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addStretch()
        self.buttons: list[TitleButton] = []
        if not isinstance(window, QDialog):
            self.buttons += [TitleButton("minimize", "Minimise", self), TitleButton("maximize", "Maximise or restore", self)]
            self.buttons[0].clicked.connect(window.showMinimized)
            self.buttons[1].clicked.connect(lambda: toggle_maximized(window))
        self.buttons.append(TitleButton("close", "Close", self))
        self.buttons[-1].clicked.connect(window.close)
        for button in self.buttons:
            row.addWidget(button)

    def paintEvent(self, event: QPaintEvent | None) -> None:
        """Draw the bar in a shade of the window's colour, with the icon at the left and the title in the middle."""
        painter = QPainter(self)
        palette = self.palette()
        window_color, text = palette.color(QPalette.ColorRole.Window), palette.color(QPalette.ColorRole.WindowText)
        painter.fillRect(self.rect(), mix(window_color, text, 0.06))
        painter.setPen(text if self.owner.isActiveWindow() else mix(text, window_color, 0.5))
        icon_size, margin = scaled(18), scaled(8)
        self.owner.windowIcon().paint(painter, QRect(margin, (self.height() - icon_size) // 2, icon_size, icon_size))
        reserve = max(margin * 2 + icon_size, sum(button.width() for button in self.buttons)) + margin
        title = painter.fontMetrics().elidedText(self.owner.windowTitle(), Qt.TextElideMode.ElideRight, max(0, self.width() - 2 * reserve))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, title)

    def mousePressEvent(self, event: QMouseEvent | None) -> None:
        """Resize the window from its top edge, or move it by the bar."""
        if event is None or event.button() != Qt.MouseButton.LeftButton or (handle := self.owner.windowHandle()) is None:
            return
        edges = follow_edge(self.owner, self, event.position())
        if edges:
            handle.startSystemResize(edges)
        else:
            handle.startSystemMove()

    def mouseMoveEvent(self, event: QMouseEvent | None) -> None:
        """Show the resize pointer along the window's top edge."""
        if event is not None and event.buttons() == Qt.MouseButton.NoButton:
            follow_edge(self.owner, self, event.position())

    def leaveEvent(self, event: QEvent | None) -> None:
        """Put the usual pointer back when it leaves the bar."""
        self.unsetCursor()

    def mouseDoubleClickEvent(self, event: QMouseEvent | None) -> None:
        """Maximise or restore a window, though not a dialog, on a double click."""
        if event is not None and event.button() == Qt.MouseButton.LeftButton and not isinstance(self.owner, QDialog):
            toggle_maximized(self.owner)


def frame_parts(window: QWidget) -> tuple[TitleBar | None, Edge | None]:
    """Give the title bar and edge TeamSleuth gave a window, if any."""
    direct = Qt.FindChildOption.FindDirectChildrenOnly
    return window.findChild(TitleBar, options=direct), window.findChild(Edge, options=direct)


def fit_frame(window: QWidget) -> None:
    """Place a window's title bar and edge for its size and state, and keep its contents clear of them."""
    bar, edge = frame_parts(window)
    if bar is None or edge is None:
        return
    full = is_full(window)
    line = 0 if full else 1
    band = 0 if full else scaled(EDGE)
    bar.setVisible(not window.windowState() & Qt.WindowState.WindowFullScreen)
    bar.setGeometry(line, line, window.width() - 2 * line, bar.height())
    window.setContentsMargins(band, line + (bar.height() if bar.isVisibleTo(window) else 0), band, band)
    edge.setVisible(not full)
    edge.setGeometry(window.rect())
    edge.raise_()


def add_frame(window: QWidget) -> None:
    """Give a window about to appear a title bar and edge, grown by their size so its contents keep the room they were given."""
    before = window.contentsMargins()
    TitleBar(window)
    Edge(window)
    window.setMouseTracking(True)
    fit_frame(window)
    after = window.contentsMargins()
    grown = window.size().grownBy(after - before)
    if window.minimumSize() == window.maximumSize():
        window.setFixedSize(grown)
    else:
        window.resize(grown)


class FrameAdder(QObject):
    def eventFilter(self, watched: QObject | None, event: QEvent | None) -> bool:
        """Give each window and dialog a title bar and edge as it is first shown, keep them fitted, and resize it from its edge."""
        if event is None or not isinstance(watched, QWidget) or not watched.isWindow() or watched.windowType() not in (Qt.WindowType.Window, Qt.WindowType.Dialog):
            return False
        kind = event.type()
        if kind == QEvent.Type.Show and frame_parts(watched)[0] is None:
            add_frame(watched)
        elif kind in (QEvent.Type.Resize, QEvent.Type.WindowStateChange, QEvent.Type.ChildAdded):
            fit_frame(watched)
        elif kind in (QEvent.Type.WindowTitleChange, QEvent.Type.WindowIconChange, QEvent.Type.ActivationChange):
            if (bar := frame_parts(watched)[0]) is not None:
                bar.update()
                for button in bar.buttons:
                    button.update()
        elif kind == QEvent.Type.MouseMove and isinstance(event, QMouseEvent) and event.buttons() == Qt.MouseButton.NoButton:
            follow_edge(watched, watched, event.position())
        elif kind == QEvent.Type.MouseButtonPress and isinstance(event, QMouseEvent) and event.button() == Qt.MouseButton.LeftButton:
            edges = follow_edge(watched, watched, event.position())
            if edges and (handle := watched.windowHandle()) is not None:
                handle.startSystemResize(edges)
                return True
        elif kind == QEvent.Type.Leave:
            watched.unsetCursor()
        return False


def frame_windows(app: QApplication) -> str:
    """Have TeamSleuth draw every window's title bar and edge when Qt leaves them undecorated, stopping before the windows are taken down, and describe the choice."""
    found = f"Qt platform {QGuiApplication.platformName()!r}, desktop {os.environ.get('XDG_CURRENT_DESKTOP', '')!r}, Qt title bar {os.environ.get('QT_WAYLAND_DECORATION', 'default')!r}"
    if not wants_own_frames():
        return f"Window frames: drawn by the desktop or Qt ({found})"
    adder = FrameAdder(app)
    app.installEventFilter(adder)
    app.aboutToQuit.connect(lambda: app.removeEventFilter(adder))
    return f"Window frames: drawn by TeamSleuth, with an edge around each window ({found})"
