"""The start page and the loading page of the main window."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping
from html import escape
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QMargins, QSize, Qt
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout, QWidget

from teamsleuth import __assets__, zone
from teamsleuth.gui.fonts import font_size, scaled
from teamsleuth.util import human_size

CONTENT_WIDTH = 380
PAGE_MARGINS = QMargins(30, 30, 30, 19)
BREAK_AFTER = re.compile(r"([\\/])")
ZERO_WIDTH_SPACE = "\\1&#8203;"
TITLE_POINTS = 16
SMALL_POINTS = 9
INTRO = (
    "Create a new case, open a saved case, or open a folder containing Teams data. You can also drop a folder, or a saved case file, onto this window."
    "\n\nAll folders are only read, no files are modified during analysis."
)
HELP_WIDTH = 480
PLACES_TITLE = "Common places for Teams data"
PLACES = (
    (
        "Windows",
        (
            "AppData\\Local\\Packages\\MSTeams_8wekyb3d8bbwe",
            "AppData\\Roaming\\Microsoft\\Teams (classic Teams)",
            "AppData\\Local\\Microsoft\\Edge and AppData\\Local\\Google\\Chrome (browsers)",
            "AppData\\Roaming\\Mozilla\\Firefox\\Profiles\\*\\storage\\default (Firefox)",
        ),
    ),
    (
        "Linux",
        (
            "~/.config/google-chrome/Default/IndexedDB (Chrome)",
            "~/.config/google-chrome/Profile*/IndexedDB (Chrome)",
            "~/.mozilla/firefox/*/storage/default (Firefox)",
        ),
    ),
    (
        "Mac",
        (
            "Library/Containers/com.microsoft.teams2",
            "Library/Group Containers/*.com.microsoft.teams",
            "Library/Containers/com.apple.Safari (Safari)",
            "Library/Application Support/Google/Chrome/*/IndexedDB (Chrome)",
            "Library/Application Support/Firefox/Profiles/*/storage/default (Firefox)",
        ),
    ),
)
BUTTON_TIPS = (
    "Parse a folder and save the result as a case file that can be reopened without the source folder",
    "Reopen a saved case file",
    "Parse a folder for a quick look without creating a case file",
)


def places_dialog(parent: QWidget | None) -> QDialog:
    """Make the dialog that lists the common places for Teams data on each system, with text that can be copied."""
    dialog = QDialog(parent)
    dialog.setWindowTitle(PLACES_TITLE)
    dialog.setMinimumWidth(scaled(HELP_WIDTH))
    text = QLabel("".join(f"<p><b>{system}</b><br>{'<br>'.join(map(escape, paths))}</p>" for system, paths in PLACES))
    text.setWordWrap(True)
    text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
    buttons.rejected.connect(dialog.reject)
    layout = QVBoxLayout(dialog)
    layout.addWidget(text)
    layout.addWidget(buttons)
    return dialog


def title_style(color: str) -> str:
    """Give the style of a page title."""
    return f"{font_size(TITLE_POINTS)} font-weight: 500; color: {color};"


def small_style(color: str) -> str:
    """Give the style of the small dim text under and over the content."""
    return f"{font_size(SMALL_POINTS)} color: {color};"


def fit_heights(labels: tuple[QLabel, ...], width: int) -> None:
    """Make word-wrapped labels at least as tall as their text needs at a width, in their current font."""
    for label in labels:
        label.ensurePolished()
        label.setMinimumHeight(max(0, label.heightForWidth(width)))


def lockup_label(widget: QWidget, width: int) -> QLabel:
    """Make a label with the logo at a width, sharp at the widget's pixel ratio."""
    label = QLabel()
    ratio = widget.devicePixelRatioF()
    lockup = QPixmap(str(__assets__ / "lockup_dark.png")).scaledToWidth(round(width * ratio), Qt.TransformationMode.SmoothTransformation)
    lockup.setDevicePixelRatio(ratio)
    label.setPixmap(lockup)
    return label


class StartPage(QWidget):
    def __init__(self, on_new: Callable[..., Any], on_open_case: Callable[..., Any], on_folder: Callable[..., Any], parent: QWidget | None = None) -> None:
        """Build the page with the logo, an introduction, the three buttons."""
        super().__init__(parent)
        self.width_used = scaled(CONTENT_WIDTH)
        icon = lockup_label(self, self.width_used)
        self.intro = QLabel(INTRO)
        self.buttons = [QPushButton(text) for text in ("New case…", "Open case…", "Open folder…")]
        for button, handler, tip in zip(self.buttons, (on_new, on_open_case, on_folder), BUTTON_TIPS):
            button.clicked.connect(handler)
            button.setToolTip(tip)
        self.buttons[0].setDefault(True)
        buttons = QHBoxLayout()
        for button in self.buttons:
            buttons.addWidget(button)
        column = QWidget()
        layout = QVBoxLayout(column)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self.intro.setWordWrap(True)
        self.intro.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(icon, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self.intro)
        layout.addLayout(buttons)
        self.width_used = max(self.width_used, layout.totalMinimumSize().width())
        column.setFixedWidth(self.width_used)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(PAGE_MARGINS)
        outer.addStretch(1)
        outer.addWidget(column, 0, Qt.AlignmentFlag.AlignHCenter)
        outer.addStretch(2)

    def set_colors(self, colors: Mapping[str, str]) -> None:
        """Fit the introduction to its text; it takes its colour from the palette."""
        fit_heights((self.intro,), self.width_used)


class LoadingPage(QWidget):
    def __init__(self, on_cancel: Callable[..., Any], parent: QWidget | None = None) -> None:
        """Build the page with the logo, the case details, a progress bar and a Cancel button."""
        super().__init__(parent)
        self.colors: Mapping[str, str] | None = None
        self.fields: list[tuple[str, str]] = []
        self.heading = QLabel("Opening case")
        self.name = QLabel()
        self.details = QLabel()
        self.bar = QProgressBar()
        self.step = QLabel()
        self.cancel = QPushButton("Cancel")
        self.cancel.clicked.connect(on_cancel)
        for label in (self.heading, self.name, self.details, self.step):
            label.setWordWrap(True)
        for label in (self.heading, self.name, self.step):
            label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.details.setTextFormat(Qt.TextFormat.RichText)
        self.width_used = scaled(CONTENT_WIDTH)
        self.column = column = QWidget()
        column.setFixedWidth(self.width_used)
        layout = QVBoxLayout(column)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        layout.addWidget(lockup_label(self, self.width_used), 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self.heading)
        layout.addWidget(self.name)
        layout.addWidget(self.details)
        layout.addWidget(self.bar)
        layout.addWidget(self.step)
        layout.addWidget(self.cancel, 0, Qt.AlignmentFlag.AlignHCenter)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(PAGE_MARGINS)
        outer.addStretch(1)
        outer.addWidget(column, 0, Qt.AlignmentFlag.AlignHCenter)
        outer.addStretch(2)

    def fitted_size(self) -> QSize:
        """Give the size that just holds the page."""
        return QSize(self.width_used, self.column.layout().totalHeightForWidth(self.width_used)).grownBy(PAGE_MARGINS)

    def show_case(self, path: str, meta: Mapping[str, Any]) -> None:
        """Show the details of the case file being opened."""
        info = Path(path)
        self.fields = [
            ("Number", meta.get("case_number", "")),
            ("Examiner", meta.get("case_examiner", "")),
            ("Location", str(info)),
            ("Size", human_size(os.path.getsize(info)) if os.path.isfile(info) else ""),
            ("Created", f"{zone.convert(meta['created_utc'])} {zone.suffix()}" if meta.get("created_utc") else ""),
            ("Source folder", meta.get("root", "")),
        ]
        self.name.setText(meta.get("case_name") or info.stem)
        self.bar.setRange(0, 0)
        self.step.setText("")
        self._render()

    def progress(self, text: str, value: int, maximum: int) -> None:
        """Show the progress of the loading."""
        self.bar.setRange(0, maximum)
        self.bar.setValue(value)
        self.step.setText(text)

    def set_colors(self, colors: Mapping[str, str]) -> None:
        """Colour the page and draw the case details again."""
        self.colors = colors
        self.heading.setStyleSheet(small_style(colors["dim"]))
        self.name.setStyleSheet(title_style(colors["text"]))
        self.step.setStyleSheet(small_style(colors["dim"]))
        self._render()

    def _render(self) -> None:
        """Draw the case details as a table."""
        if self.colors is None:
            return
        rows = "".join(
            f"<tr><td style='color:{self.colors['dim']}; padding-right:10px' valign='top'>{escape(key)}</td>"
            f"<td>{BREAK_AFTER.sub(ZERO_WIDTH_SPACE, escape(value))}</td></tr>"
            for key, value in self.fields
            if value
        )
        self.details.setText(f"<table cellspacing='2'>{rows}</table>")
        fit_heights((self.name, self.details), self.width_used)
