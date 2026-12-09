"""A Fusion-based application style that draws crisp rounded check boxes and check marks."""

from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen, QPalette
from PyQt6.QtWidgets import QProxyStyle, QStyle, QStyleOption, QWidget

BASE_STYLE = "Fusion"
INDICATOR_SIZE = 18
BOX_INSET = 1
CORNER_RADIUS = 4.5
CORNER_RATIO = 0.28
BORDER_WIDTH = 1.2
TICK_WIDTH = 2.0
BORDER_MIX = 0.45
HOVER_MIX = 0.35
DISABLED_BORDER_MIX = 0.2
DISABLED_ACCENT_MIX = 0.35
DARK_INK_ABOVE = 0.6
LIGHT_INK = "#ffffff"
DARK_INK = "#111111"
TICK_POINTS = ((0.24, 0.53), (0.43, 0.72), (0.77, 0.30))
DASH_INSET = 0.28


def mix(first: QColor, second: QColor, amount: float) -> QColor:
    """Blend two colours; amount is the share of the second."""
    return QColor.fromRgbF(
        first.redF() * (1 - amount) + second.redF() * amount,
        first.greenF() * (1 - amount) + second.greenF() * amount,
        first.blueF() * (1 - amount) + second.blueF() * amount,
    )


class ModernStyle(QProxyStyle):
    def __init__(self) -> None:
        """Build the style on top of the base style."""
        super().__init__(BASE_STYLE)

    def pixelMetric(self, metric: QStyle.PixelMetric, option: QStyleOption | None = None, widget: QWidget | None = None) -> int:
        """Give the larger size of check box indicators, and the base style's size of anything else."""
        if metric in (QStyle.PixelMetric.PM_IndicatorWidth, QStyle.PixelMetric.PM_IndicatorHeight):
            return INDICATOR_SIZE
        return super().pixelMetric(metric, option, widget)

    def drawPrimitive(self, element: QStyle.PrimitiveElement, option: QStyleOption | None, painter: QPainter | None, widget: QWidget | None = None) -> None:
        """Draw check boxes and menu check marks in this style, and anything else in the base style."""
        primitives = QStyle.PrimitiveElement
        if element in (primitives.PE_IndicatorCheckBox, primitives.PE_IndicatorItemViewItemCheck):
            self._box(option, painter)
        elif element == primitives.PE_IndicatorMenuCheckMark:
            self._menu_tick(option, painter)
        else:
            super().drawPrimitive(element, option, painter, widget)

    @staticmethod
    def _colors(option: QStyleOption | None) -> tuple[QColor, QColor, QColor, QColor]:
        """Give the accent, background, border and mark colours of an indicator."""
        flags, palette = QStyle.StateFlag, option.palette
        accent, base, text = palette.color(QPalette.ColorGroup.Active, QPalette.ColorRole.Highlight), palette.color(QPalette.ColorRole.Base), palette.color(QPalette.ColorRole.Text)
        border = mix(base, text, BORDER_MIX)
        if not option.state & flags.State_Enabled:
            accent, border = mix(base, accent, DISABLED_ACCENT_MIX), mix(base, text, DISABLED_BORDER_MIX)
        elif option.state & flags.State_MouseOver:
            border = mix(border, text, HOVER_MIX)
        return accent, base, border, ModernStyle._ink(accent)

    @staticmethod
    def _ink(accent: QColor) -> QColor:
        """Give a dark or light colour that can be read on the accent."""
        brightness = 0.299 * accent.redF() + 0.587 * accent.greenF() + 0.114 * accent.blueF()
        return QColor(DARK_INK if brightness > DARK_INK_ABOVE else LIGHT_INK)

    @staticmethod
    def _tick(painter: QPainter | None, rect: QRectF, color: QColor) -> None:
        """Draw a check mark in a rectangle."""
        path = QPainterPath()
        for number, (across, down) in enumerate(TICK_POINTS):
            point = QPointF(rect.left() + rect.width() * across, rect.top() + rect.height() * down)
            path.moveTo(point) if number == 0 else path.lineTo(point)
        painter.setPen(QPen(color, TICK_WIDTH, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)

    @staticmethod
    def _dash(painter: QPainter | None, rect: QRectF, color: QColor) -> None:
        """Draw the dash of a partly checked box in a rectangle."""
        painter.setPen(QPen(color, TICK_WIDTH, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(rect.left() + rect.width() * DASH_INSET, rect.center().y()), QPointF(rect.right() - rect.width() * DASH_INSET, rect.center().y()))

    def _box(self, option: QStyleOption | None, painter: QPainter | None) -> None:
        """Draw a check box."""
        flags = QStyle.StateFlag
        accent, base, border, ink = self._colors(option)
        on, partial = bool(option.state & flags.State_On), bool(option.state & flags.State_NoChange)
        rect = QRectF(option.rect).adjusted(BOX_INSET, BOX_INSET, -BOX_INSET, -BOX_INSET)
        radius = min(CORNER_RADIUS, rect.width() * CORNER_RATIO)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(accent if on or partial else base)
        painter.setPen(QPen(accent if on or partial else border, BORDER_WIDTH))
        painter.drawRoundedRect(rect, radius, radius)
        inner = rect.adjusted(BOX_INSET, BOX_INSET, -BOX_INSET, -BOX_INSET)
        if on:
            self._tick(painter, inner, ink)
        elif partial:
            self._dash(painter, inner, ink)
        painter.restore()

    def _menu_tick(self, option: QStyleOption | None, painter: QPainter | None) -> None:
        """Draw the check mark of a menu entry."""
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._tick(painter, QRectF(option.rect), self._ink(option.palette.color(QPalette.ColorRole.Highlight)))
        painter.restore()
