"""The table header with a funnel button in each column for filtering it."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QMouseEvent, QPainter, QPainterPath, QPalette, QPen
from PyQt6.QtWidgets import QHeaderView, QStyle, QStyleOptionHeader, QToolTip, QWidget

BOX = 18
GRIP = 6
RESERVE = BOX + GRIP + 2
INSET = 4
HOVER_ALPHA = 45
IDLE_ALPHA = 170
ARROW_GAP = 2
SHAPE = ((0.0, 0.0), (1.0, 0.0), (0.62, 0.48), (0.62, 1.0), (0.38, 0.82), (0.38, 0.48))


class FilterHeader(QHeaderView):
    filter_requested = pyqtSignal(int)
    pressed: Any  # type: ignore[assignment, misc]

    def __init__(self, parent: QWidget | None, is_filtered: Callable[[int], bool], tip: Callable[[int], str]) -> None:
        """Build the header; is_filtered tells whether a column is filtered, tip gives the tooltip of its funnel."""
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.is_filtered = is_filtered
        self.tip = tip
        self.hovered = self.pressed = -1
        self.setSectionsClickable(True)
        self.setHighlightSections(True)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)

    def title(self, logical: int) -> str:
        """Give the title of a column."""
        return str(self.model().headerData(logical, Qt.Orientation.Horizontal) or "")

    def width_for(self, logical: int) -> int:
        """Give the width a column needs to show its title and funnel."""
        return self.fontMetrics().horizontalAdvance(self.title(logical)) + 2 * self.style().pixelMetric(QStyle.PixelMetric.PM_HeaderMargin, None, self) + RESERVE

    def section_rect(self, logical: int) -> QRect:
        """Give the rectangle of a column's header."""
        return QRect(self.sectionViewportPosition(logical), 0, self.sectionSize(logical), self.height())

    @staticmethod
    def funnel_in(section: QRect) -> QRect | None:
        """Give the funnel's rectangle within a header section, or None if the section is too narrow."""
        if section.width() < BOX + 2 * GRIP:
            return None
        height = min(BOX, section.height())
        return QRect(section.x() + section.width() - GRIP - BOX, section.y() + (section.height() - height) // 2, BOX, height)

    def funnel_rect(self, logical: int) -> QRect | None:
        """Give the funnel's rectangle of a column."""
        return self.funnel_in(self.section_rect(logical))

    def funnel_at(self, position: QPoint) -> int:
        """Give the column whose funnel is at a position, or -1."""
        logical = self.logicalIndexAt(position)
        funnel = self.funnel_rect(logical) if logical >= 0 else None
        return logical if funnel is not None and funnel.contains(position) else -1

    def sectionSizeFromContents(self, logical: int) -> QSize:
        """Make each section wider to leave room for the funnel."""
        size = super().sectionSizeFromContents(logical)
        size.setWidth(size.width() + RESERVE)
        return size

    def paintSection(self, painter: QPainter | None, rect: QRect, logical: int) -> None:
        """Draw a header section with its title, sort arrow and funnel."""
        if not rect.isValid():
            return
        painter.save()
        style = self.style()
        option = QStyleOptionHeader()
        self.initStyleOption(option)
        option.rect = rect
        option.section = logical
        option.state |= QStyle.StateFlag.State_Raised
        style.drawControl(QStyle.ControlElement.CE_HeaderSection, option, painter, self)
        funnel = self.funnel_in(rect)
        margin = style.pixelMetric(QStyle.PixelMetric.PM_HeaderMargin, None, self)
        reserve = RESERVE if funnel is not None else margin
        sorted_here = self.isSortIndicatorShown() and self.sortIndicatorSection() == logical
        mark = style.pixelMetric(QStyle.PixelMetric.PM_HeaderMarkSize, None, self) if sorted_here else 0
        if mark:
            reserve += mark + ARROW_GAP
        area = rect.adjusted(margin, 0, -reserve, 0)
        text = self.title(logical)
        painter.setPen(self.palette().color(QPalette.ColorRole.ButtonText))
        if self.fontMetrics().horizontalAdvance(text) <= rect.width() - 2 * reserve:
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        elif area.width() > 0:
            painter.drawText(area, Qt.AlignmentFlag.AlignCenter, self.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, area.width()))
        if mark:
            option.rect = QRect(area.x() + area.width(), rect.y() + (rect.height() - mark) // 2, mark, mark)
            ascending = self.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder
            option.sortIndicator = QStyleOptionHeader.SortIndicator.SortDown if ascending else QStyleOptionHeader.SortIndicator.SortUp
            style.drawPrimitive(QStyle.PrimitiveElement.PE_IndicatorHeaderArrow, option, painter, self)
        if funnel is not None:
            self._paint_funnel(painter, funnel, logical)  # type: ignore[arg-type]
        painter.restore()

    def _paint_funnel(self, painter: QPainter, box: QRect, logical: int) -> None:
        """Draw the funnel of a column."""
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        filtered = self.is_filtered(logical)
        text = self.palette().color(QPalette.ColorRole.ButtonText)
        accent = self.palette().color(QPalette.ColorGroup.Active, QPalette.ColorRole.Highlight)
        if filtered or logical == self.hovered:
            shade = QColor(accent if filtered else text)
            shade.setAlpha(HOVER_ALPHA * (2 if filtered else 1))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(shade)
            painter.drawRoundedRect(QRectF(box), 3, 3)
        outline = QColor(text)
        if not filtered:
            outline.setAlpha(IDLE_ALPHA)
        inner = QRectF(box).adjusted(INSET, INSET, -INSET, -INSET)
        path = QPainterPath()
        points = [QPointF(inner.x() + x * inner.width(), inner.y() + y * inner.height()) for x, y in SHAPE]
        path.moveTo(points[0])
        for point in points[1:]:
            path.lineTo(point)
        path.closeSubpath()
        painter.setPen(QPen(outline, 1.2))
        painter.setBrush(outline if filtered else Qt.BrushStyle.NoBrush)
        painter.drawPath(path)

    def mousePressEvent(self, event: QMouseEvent | None) -> None:
        """Start a click on a funnel, or pass the click on."""
        logical = self.funnel_at(event.position().toPoint()) if event.button() == Qt.MouseButton.LeftButton else -1
        if logical < 0:
            super().mousePressEvent(event)
            return
        self.pressed = logical
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent | None) -> None:
        """Finish a click on a funnel by asking for its filter, or pass the release on."""
        if self.pressed < 0 or event.button() != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return
        logical, self.pressed = self.pressed, -1
        event.accept()
        if self.funnel_at(event.position().toPoint()) == logical:
            self.filter_requested.emit(logical)

    def mouseDoubleClickEvent(self, event: QMouseEvent | None) -> None:
        """Ignore a double click on a funnel, and pass on others."""
        if self.funnel_at(event.position().toPoint()) < 0:
            super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent | None) -> None:
        """Highlight the funnel under the mouse."""
        if self.pressed >= 0:
            event.accept()
            return
        super().mouseMoveEvent(event)
        self._hover(self.funnel_at(event.position().toPoint()) if event.buttons() == Qt.MouseButton.NoButton else -1)

    def _hover(self, logical: int) -> None:
        """Mark a column's funnel as hovered, or none with -1."""
        if logical >= 0:
            self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        elif self.hovered >= 0:
            self.viewport().unsetCursor()
        if logical != self.hovered:
            self.hovered = logical
            self.viewport().update()

    def viewportEvent(self, event: Any) -> bool:
        """Show the tooltip of a funnel and clear the hover when the mouse leaves."""
        if event.type() == QEvent.Type.ToolTip:
            logical = self.funnel_at(event.pos())
            if logical >= 0:
                QToolTip.showText(event.globalPos(), self.tip(logical), self)
                return True
        elif event.type() == QEvent.Type.Leave:
            self._hover(-1)
        return super().viewportEvent(event)
