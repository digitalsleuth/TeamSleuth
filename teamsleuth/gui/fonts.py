"""Gives the fixed-width font used for logs, file text and the hex view, sizes that grow with the program's font, a font with a real bold face, and colour emoji."""

from __future__ import annotations

import re

from PyQt6.QtCore import qVersion
from PyQt6.QtGui import QFont, QFontDatabase, QFontInfo, QFontMetrics
from PyQt6.QtWidgets import QApplication

MONO_FAMILIES = ("Consolas", "Menlo", "DejaVu Sans Mono", "Liberation Mono", "Courier New")
REFERENCE_LINE_HEIGHT = 16
REFERENCE_POINTS = 9.0
BOLD_FACE_RE = re.compile(r"bold|black|heavy|demi", re.IGNORECASE)
BOLD_FAMILIES = ("Noto Sans", "DejaVu Sans", "Liberation Sans", "Ubuntu", "Cantarell", "Helvetica Neue", "Arial")
EMOJI_FAMILIES = ("Noto Color Emoji", "Twemoji", "JoyPixels", "EmojiOne Color", "Apple Color Emoji", "Segoe UI Emoji")


def mono_font() -> QFont:
    """Give a fixed-width font: Consolas where it exists, otherwise a fixed-width font the system has."""
    font = QFont()
    font.setFamilies([*MONO_FAMILIES, QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).family()])
    font.setStyleHint(QFont.StyleHint.TypeWriter)
    font.setFixedPitch(True)
    return font


def font_scale() -> float:
    """Give how much taller a line of the program's font is than one of Segoe UI 9 pt, the size the layout was made for, but never less than 1."""
    return max(1.0, QFontMetrics(QApplication.font()).height() / REFERENCE_LINE_HEIGHT)


def scaled(pixels: int) -> int:
    """Give a size in pixels grown in step with the program's font."""
    return round(pixels * font_scale())


def bold_face(family: str) -> tuple[str, str]:
    """Give the family and the face Qt draws bold text of a family with."""
    font = QFont(QApplication.font())
    font.setFamilies([family])
    font.setBold(True)
    info = QFontInfo(font)
    return info.family(), info.styleName()


def has_real_bold(family: str) -> bool:
    """Tell whether Qt draws bold text of a family with a bold face of that family, rather than thickening its regular one."""
    found, face = bold_face(family)
    return found.casefold() == family.casefold() and bool(BOLD_FACE_RE.search(face))


def use_real_bold() -> str:
    """Switch the program's font to an installed one with a bold face if Qt would thicken the desktop font's regular face for bold, and describe what was found."""
    font = QApplication.font()
    family, size = font.family(), f"{font.pointSizeF():g} pt"
    if has_real_bold(family):
        return f"Font: {family} {size}; bold text uses its {bold_face(family)[1]} face"
    for other in BOLD_FAMILIES:
        if has_real_bold(other):
            font.setFamilies([other])
            QApplication.setFont(font)
            return f"Font: {family} {size} has no bold face Qt can use, so its bold text would be thickened by hand; using {other} {size} instead"
    return f"Font: {family} {size} has no bold face Qt can use, and none of {', '.join(BOLD_FAMILIES)} is installed with one, so bold text is thickened by hand"


def use_color_emoji() -> str:
    """Have emoji drawn with an installed colour emoji font rather than whatever plain font has the symbol, and describe what was found."""
    installed = {family.casefold() for family in QFontDatabase.families()}
    found = [family for family in EMOJI_FAMILIES if family.casefold() in installed]
    if not found:
        return f"Emoji: none of {', '.join(EMOJI_FAMILIES)} is installed, so emoji may be drawn plain or as boxes (on Ubuntu or Debian, install fonts-noto-color-emoji)"
    if hasattr(QFontDatabase, "setApplicationEmojiFontFamilies"):
        QFontDatabase.setApplicationEmojiFontFamilies(found)
        return f"Emoji: drawn with {found[0]}"
    font = QApplication.font()
    font.setFamilies([*(font.families() or [font.family()]), *found])
    QApplication.setFont(font)
    return f"Emoji: Qt {qVersion()} cannot be told which font draws emoji (Qt 6.9 can), so {found[0]} only draws those the program's font lacks"


def font_size(points: float) -> str:
    """Give a style sheet font size for a size chosen beside a 9 pt font, kept in the same proportion to the program's font."""
    base = QApplication.font().pointSizeF()
    return f"font-size: {points * (base if base > 0 else REFERENCE_POINTS) / REFERENCE_POINTS:.1f}pt;"
