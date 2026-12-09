"""Draws the chevron icons of the buttons that step back and forward, or move an item up and down."""

from PyQt6.QtCore import QPointF, QSize, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPalette, QPen, QPixmap, QPolygonF

ICON_SIZE = QSize(16, 16)
DRAW_SCALE = 4
LINE_WIDTH = 2.0
POINTS = ((6, 3), (11, 8), (6, 13))
UPRIGHT_TURN = -90


def _pixmap(left: bool, color: QColor, upright: bool = False) -> QPixmap:
    """Draw a chevron pointing left or right in a colour; upright turns it to point up (right) or down (left)."""
    side = ICON_SIZE.width()
    pixmap = QPixmap(side * DRAW_SCALE, side * DRAW_SCALE)
    pixmap.setDevicePixelRatio(DRAW_SCALE)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    if upright:
        painter.translate(side / 2, side / 2)
        painter.rotate(UPRIGHT_TURN)
        painter.translate(-side / 2, -side / 2)
    if left:
        painter.translate(side, 0)
        painter.scale(-1, 1)
    painter.setPen(QPen(color, LINE_WIDTH, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.drawPolyline(QPolygonF([QPointF(*point) for point in POINTS]))
    painter.end()
    return pixmap


def _icon(left: bool, palette: QPalette, upright: bool) -> QIcon:
    """Make a chevron icon in the palette's enabled and disabled button text colours."""
    icon = QIcon()
    icon.addPixmap(_pixmap(left, palette.color(QPalette.ColorGroup.Active, QPalette.ColorRole.ButtonText), upright), QIcon.Mode.Normal)
    icon.addPixmap(_pixmap(left, palette.color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText), upright), QIcon.Mode.Disabled)
    return icon


def chevron(left: bool, palette: QPalette) -> QIcon:
    """Make a chevron icon pointing left or right, drawn in the palette's enabled and disabled button text colours."""
    return _icon(left, palette, False)


def upright_chevron(up: bool, palette: QPalette) -> QIcon:
    """Make a chevron icon pointing up or down, drawn in the palette's enabled and disabled button text colours."""
    return _icon(not up, palette, True)
