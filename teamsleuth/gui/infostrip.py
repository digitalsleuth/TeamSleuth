"""The title strip above a page, with a button that pops up more information about the page."""

from __future__ import annotations

from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtGui import QFont, QGuiApplication
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QStyle, QVBoxLayout, QWidget

from teamsleuth.gui.fonts import scaled
from teamsleuth.gui.pages import FittingLabel

POPUP_WIDTH = 560
POPUP_MARGIN = 12
STRIP_MARGINS = (2, 2, 2, 4)
INFO_TIP = "Show more about this page"
BUTTON_TEXT = "Info"
INFO_TRIMMED_PER_SIDE = 4


class InfoPopup(QFrame):
    def __init__(self, parent: QWidget | None, html: str) -> None:
        """Build the popup around the information text."""
        super().__init__(parent, Qt.WindowType.Popup)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setAutoFillBackground(True)
        self.label = QLabel(html)
        self.label.setTextFormat(Qt.TextFormat.RichText)
        self.label.setWordWrap(True)
        self.label.setFixedWidth(scaled(POPUP_WIDTH))
        self.label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(POPUP_MARGIN, POPUP_MARGIN, POPUP_MARGIN, POPUP_MARGIN)
        layout.addWidget(self.label)

    def show_below(self, widget: QWidget) -> None:
        """Show the popup under a widget, kept inside the screen."""
        self.adjustSize()
        spot = widget.mapToGlobal(QPoint(0, widget.height()))
        screen = QGuiApplication.screenAt(spot) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        spot.setX(max(area.left(), min(spot.x(), area.right() - self.width())))
        if spot.y() + self.height() > area.bottom():
            spot.setY(max(area.top(), widget.mapToGlobal(QPoint(0, 0)).y() - self.height()))
        self.move(spot)
        self.show()


class InfoStrip(QWidget):
    def __init__(self, title: str, info: str, name: str, parent: QWidget | None = None) -> None:
        """Build the strip with a bold title and an Info button."""
        super().__init__(parent)
        self.setObjectName(name)
        self.title, self.info = title, info
        self.popup: InfoPopup | None = None
        self.label = FittingLabel()
        self.label.setText(title)
        bold = QFont(self.label.font())
        bold.setBold(True)
        self.label.setFont(bold)
        self.button = QPushButton(BUTTON_TEXT, self)
        self.button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxInformation))
        self.button.setMaximumWidth(self.button.sizeHint().width() - 2 * INFO_TRIMMED_PER_SIDE)
        self.button.setToolTip(INFO_TIP)
        self.button.setAccessibleName(f"{BUTTON_TEXT}: {title}")
        self.button.clicked.connect(self.show_info)
        self.button.setVisible(bool(info))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(*STRIP_MARGINS)
        layout.addWidget(self.label)
        layout.addWidget(self.button)
        layout.addStretch(1)

    def show_info(self, _checked: bool = False) -> None:
        """Pop up the information text."""
        self.popup = InfoPopup(self, self.info)
        self.popup.show_below(self.button)
