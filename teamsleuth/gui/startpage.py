import re
from html import escape
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout, QWidget

from teamsleuth import __assets__, zone
from teamsleuth.util import human_size

CONTENT_WIDTH = 380
BREAK_AFTER = re.compile(r"([\\/])")
ZERO_WIDTH_SPACE = "\\1&#8203;"
TITLE_STYLE = "font-size: 16pt; font-weight: 500;"
INTRO = (
    "Choose the folder that holds the extracted data, for example the <code>LocalCache\\Microsoft\\MSTeams</code> folder "
    "in the <code>AppData\\Local\\Packages\\MSTeams_8wekyb3d8bbwe</code> parent folder. You can also drop a folder, or a saved case file, onto this window."
)
BUTTON_TIPS = (
    "Parse a folder and save the result as a case file that can be reopened without the source folder",
    "Reopen a saved case file",
    "Parse a folder for a quick look without creating a case file",
)
NOTE = (
    "The folder is only read, never modified. Older, edited and deleted versions of records are kept and clearly marked "
    "so they can be reviewed."
)


def lockup_label(widget):
    label = QLabel()
    ratio = widget.devicePixelRatioF()
    lockup = QPixmap(str(__assets__ / "lockup_dark.png")).scaledToWidth(round(CONTENT_WIDTH * ratio), Qt.TransformationMode.SmoothTransformation)
    lockup.setDevicePixelRatio(ratio)
    label.setPixmap(lockup)
    return label


class StartPage(QWidget):
    def __init__(self, on_new, on_open_case, on_folder, parent=None):
        super().__init__(parent)
        icon = lockup_label(self)
        self.title = QLabel("Open a Teams data folder")
        self.title.setStyleSheet(TITLE_STYLE)
        intro = QLabel(INTRO)
        self.note = QLabel(NOTE)
        self.buttons = [QPushButton(text) for text in ("New case…", "Open case…", "Open folder…")]
        for button, handler, tip in zip(self.buttons, (on_new, on_open_case, on_folder), BUTTON_TIPS):
            button.clicked.connect(handler)
            button.setToolTip(tip)
        self.buttons[0].setDefault(True)
        buttons = QHBoxLayout()
        for button in self.buttons:
            buttons.addWidget(button)
        column = QWidget()
        column.setFixedWidth(CONTENT_WIDTH)
        layout = QVBoxLayout(column)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        for label in (self.title, intro, self.note):
            label.setWordWrap(True)
            label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            label.setMinimumHeight(label.heightForWidth(CONTENT_WIDTH))
        layout.addWidget(icon, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self.title)
        layout.addWidget(intro)
        layout.addLayout(buttons)
        layout.addWidget(self.note)
        outer = QVBoxLayout(self)
        outer.addStretch(1)
        outer.addWidget(column, 0, Qt.AlignmentFlag.AlignHCenter)
        outer.addStretch(2)

    def set_colors(self, colors):
        self.title.setStyleSheet(f"{TITLE_STYLE} color: {colors['text']};")
        self.note.setStyleSheet(f"color: {colors['dim']}; font-size: 9pt;")


class LoadingPage(QWidget):
    def __init__(self, on_cancel, parent=None):
        super().__init__(parent)
        self.colors = None
        self.fields = []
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
        column = QWidget()
        column.setFixedWidth(CONTENT_WIDTH)
        layout = QVBoxLayout(column)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        layout.addWidget(lockup_label(self), 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self.heading)
        layout.addWidget(self.name)
        layout.addWidget(self.details)
        layout.addWidget(self.bar)
        layout.addWidget(self.step)
        layout.addWidget(self.cancel, 0, Qt.AlignmentFlag.AlignHCenter)
        outer = QVBoxLayout(self)
        outer.addStretch(1)
        outer.addWidget(column, 0, Qt.AlignmentFlag.AlignHCenter)
        outer.addStretch(2)

    def show_case(self, path, meta):
        info = Path(path)
        self.fields = [
            ("Number", meta.get("case_number", "")),
            ("Examiner", meta.get("case_examiner", "")),
            ("Location", str(info)),
            ("Size", human_size(info.stat().st_size) if info.exists() else ""),
            ("Created", f"{zone.convert(meta['created_utc'])} {zone.suffix()}" if meta.get("created_utc") else ""),
            ("Source folder", meta.get("root", "")),
        ]
        self.name.setText(meta.get("case_name") or info.stem)
        self.bar.setRange(0, 0)
        self.step.setText("")
        self._render()

    def progress(self, text, value, maximum):
        self.bar.setRange(0, maximum)
        self.bar.setValue(value)
        self.step.setText(text)

    def set_colors(self, colors):
        self.colors = colors
        self.heading.setStyleSheet(f"color: {colors['dim']}; font-size: 9pt;")
        self.name.setStyleSheet(f"{TITLE_STYLE} color: {colors['text']};")
        self.step.setStyleSheet(f"color: {colors['dim']}; font-size: 9pt;")
        self._render()

    def _render(self):
        if self.colors is None:
            return
        rows = "".join(
            f"<tr><td style='color:{self.colors['dim']}; padding-right:10px' valign='top'>{escape(key)}</td>"
            f"<td>{BREAK_AFTER.sub(ZERO_WIDTH_SPACE, escape(value))}</td></tr>"
            for key, value in self.fields
            if value
        )
        self.details.setText(f"<table cellspacing='2'>{rows}</table>")
        self.name.setMinimumHeight(self.name.heightForWidth(CONTENT_WIDTH))
        self.details.setMinimumHeight(self.details.heightForWidth(CONTENT_WIDTH))
