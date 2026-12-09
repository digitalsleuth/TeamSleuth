"""The dialogs and the page-top browser that show the Overview text and its warnings."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from PyQt6.QtCore import QUrl
from PyQt6.QtGui import QGuiApplication, QResizeEvent
from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QHBoxLayout, QPushButton, QStyle, QTextBrowser, QVBoxLayout, QWidget

MIN_WIDTH = 420
MAX_WIDTH = 800
MIN_HEIGHT = 160
SCREEN_SHARE = 0.9
STRIP_MARGINS = (4, 4, 4, 4)
WARNINGS_TITLE = "Warnings"
STATES_TITLE = "Record states"
WARNINGS_TIP = "Show what the program warns about for this case"


class HtmlDialog(QDialog):
    def __init__(self, parent: QWidget | None, title: str, html: str, follow: Callable[[QUrl], Any] | None = None) -> None:
        """Build a dialog that shows some HTML and passes clicked links to a function."""
        super().__init__(parent)
        self.setWindowTitle(title)
        self.browser = QTextBrowser()
        self.browser.setOpenLinks(False)
        self.browser.setHtml(html)
        if follow:
            self.browser.anchorClicked.connect(lambda url: (self.accept(), follow(url)))  # type: ignore[func-returns-value]
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self.browser, 1)
        layout.addWidget(buttons)
        self._fit(buttons)

    def _fit(self, buttons: QDialogButtonBox) -> None:
        """Size the dialog to its text, within the screen."""
        screen = (self.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        document, frame, margins = self.browser.document(), self.browser.frameWidth() * 2, self.layout().contentsMargins()
        spare = self.browser.verticalScrollBar().sizeHint().width() + frame + margins.left() + margins.right()
        document.setTextWidth(-1)
        width = min(max(round(document.idealWidth()) + spare, MIN_WIDTH), MAX_WIDTH, int(screen.width() * SCREEN_SHARE))
        document.setTextWidth(width - spare)
        height = round(document.size().height()) + frame + buttons.sizeHint().height() + self.layout().spacing() + margins.top() + margins.bottom()
        self.resize(width, min(max(height, MIN_HEIGHT), int(screen.height() * SCREEN_SHARE)))


class WarningsDialog(HtmlDialog):
    def __init__(self, parent: QWidget | None, html: str, follow: Callable[[QUrl], Any]) -> None:
        """Build the dialog that lists the warnings."""
        super().__init__(parent, WARNINGS_TITLE, html, follow)


class RecordStatesDialog(HtmlDialog):
    def __init__(self, parent: QWidget | None, html: str) -> None:
        """Build the dialog that explains the record states."""
        super().__init__(parent, STATES_TITLE, html)


class OverviewBrowser(QTextBrowser):
    def __init__(self, follow: Callable[[QUrl], Any], parent: QWidget | None = None) -> None:
        """Build the browser with a hidden warnings strip on top."""
        super().__init__(parent)
        self.setOpenLinks(False)
        self.follow = follow
        self.warnings = ""
        self.strip = QWidget(self)
        self.button = QPushButton(self.strip)
        self.button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning))
        self.button.setToolTip(WARNINGS_TIP)
        self.button.clicked.connect(self.show_warnings)
        row = QHBoxLayout(self.strip)
        row.setContentsMargins(*STRIP_MARGINS)
        row.addWidget(self.button)
        row.addStretch(1)
        self.strip.hide()

    def set_warnings(self, count: int, html: str, colors: Mapping[str, str]) -> None:
        """Set the warnings the strip offers, or hide the strip when there are none."""
        self.warnings = html
        self.button.setText(f"{WARNINGS_TITLE} ({count})" if count != 1 else "Warning (1)")
        self.button.setStyleSheet(f"QPushButton {{ color: {colors['warn']}; font-weight: bold; }}")
        self.strip.setHidden(not count)
        self._place()

    def _place(self) -> None:
        """Put the strip along the top of the page."""
        height = 0 if self.strip.isHidden() else self.strip.sizeHint().height()
        self.setViewportMargins(0, height, 0, 0)
        self.strip.setGeometry(self.frameWidth(), self.frameWidth(), self.viewport().width(), height)

    def resizeEvent(self, event: QResizeEvent | None) -> None:
        """Keep the strip in place when the page is resized."""
        super().resizeEvent(event)
        self._place()

    def show_warnings(self, _checked: bool = False) -> None:
        """Open the dialog that lists the warnings."""
        WarningsDialog(self, self.warnings, self.follow).exec()
