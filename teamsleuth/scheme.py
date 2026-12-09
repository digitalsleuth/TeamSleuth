"""Colour schemes: the built-in ones and those from the vendored theme list, with the contrast maths that keeps text readable."""

import os
import shutil
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtGui import QColor, QGuiApplication, QPalette

try:
    from _vendor.qt_themes import get_themes, update_palette
except ModuleNotFoundError:
    from teamsleuth._vendor.qt_themes import get_themes, update_palette

NAME_WORDS = {"github": "GitHub"}
DEFAULT_SCHEME = "Nord"
READABLE_CONTRAST = 4.5
FAINT_CONTRAST = 3
DEEPEN_STEPS = 100
BUBBLE_OTHER_MIX = 0.10
BUBBLE_ME_MIX = 0.30
STATE_COLORS = {"historical": "#8a8a8a", "deleted": "#cc3333", "tombstone": "#cc7a00", "recovered": "#2a8f8f", "unverified": "#c44dc4"}
WARN_COLOR = "#cc7a00"
BAD_COLOR = "#d13438"
TEXT_BACKGROUNDS = (QPalette.ColorRole.Base, QPalette.ColorRole.AlternateBase, QPalette.ColorRole.Window)
LIGHTNESS_STEPS = 100
SETTINGS_ORGANIZATION = "digitalsleuth"
SETTINGS_APPLICATION = "teamsleuth"
LEGACY_SETTINGS_APPLICATION = "teamsparser"
THEME_KEY = "appearance/theme"
NATIVE_TITLE_BAR_PLATFORMS = ("darwin", "win32")
DARK_WINDOW_BELOW = 128


@dataclass(frozen=True)
class Scheme:
    window: str
    base: str
    alternate: str
    text: str
    highlight: str
    highlight_text: str
    match: str
    match_text: str
    link: str = ""
    handle: str = ""
    handle_hover: str = ""
    theme: Any = field(default=None, compare=False, repr=False)


CLASSIC = Scheme(
    window="#f0f0f0",
    base="white",
    alternate="#f5f5f5",
    text="black",
    highlight="#0078d7",
    highlight_text="white",
    match="lightgreen",
    match_text="black",
)
ORIGINAL = Scheme(
    window="white",
    base="white",
    alternate="#d9ebfb",
    text="black",
    highlight="#d9ebfb",
    highlight_text="black",
    match="lightgreen",
    match_text="black",
    link="#1644b9",
    handle="#a0a0a0",
    handle_hover="#808080",
)


def mix(first: QColor, second: QColor, amount: float) -> QColor:
    """Blend two colours; amount 0 gives the first and 1 the second."""
    return QColor.fromRgbF(
        first.redF() * (1 - amount) + second.redF() * amount,
        first.greenF() * (1 - amount) + second.greenF() * amount,
        first.blueF() * (1 - amount) + second.blueF() * amount,
    )


def luminance(color: QColor) -> float:
    """Give a colour's relative luminance."""
    channels = [value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4 for value in (color.redF(), color.greenF(), color.blueF())]
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def contrast(first: QColor, second: QColor) -> float:
    """Give the contrast ratio of two colours."""
    low, high = sorted((luminance(first), luminance(second)))
    return (high + 0.05) / (low + 0.05)


@lru_cache(maxsize=None)
def readable_name(color: Any, backgrounds: Any) -> str:
    """Give a colour, lightened or darkened if needed, that can be read on all the backgrounds."""
    color, backgrounds = QColor(color), [QColor(behind) for behind in backgrounds]

    def faintest(found: QColor) -> float:
        """Give the lowest contrast of a colour against the backgrounds."""
        return min(contrast(found, behind) for behind in backgrounds)

    if faintest(color) >= FAINT_CONTRAST:
        return color.name()
    target = 1.0 if contrast(QColor("white"), backgrounds[0]) > contrast(QColor("black"), backgrounds[0]) else 0.0
    hue, saturation, lightness, _ = color.getHslF()
    for step in range(1, LIGHTNESS_STEPS + 1):
        found = QColor(QColor.fromHslF(hue, saturation, lightness + (target - lightness) * step / LIGHTNESS_STEPS).name())
        if faintest(found) >= READABLE_CONTRAST:
            break
    return found.name()


def text_colour(color: str, palette: QPalette) -> str:
    """Give a colour that can be read on the palette's text backgrounds."""
    return readable_name(color, tuple(palette.color(QPalette.ColorGroup.Active, role).name() for role in TEXT_BACKGROUNDS))


def own_bubble(base: QColor, tint: QColor, link: QColor) -> QColor:
    """Give the fill of the signed-in user's message bubbles: the deepest tint on which links can still be read."""
    for step in range(round(BUBBLE_ME_MIX * DEEPEN_STEPS), 0, -1):
        fill = QColor(mix(base, tint, step / DEEPEN_STEPS).name())
        if contrast(link, fill) >= FAINT_CONTRAST:
            return fill
    return base


def deepened(color: QColor, towards: QColor, backgrounds: Iterable[QColor]) -> QColor:
    """Shift a colour towards another until it can be read on all the backgrounds."""
    for step in range(DEEPEN_STEPS):
        found = QColor(mix(color, towards, step / DEEPEN_STEPS).name())
        if min(contrast(found, behind) for behind in backgrounds) >= READABLE_CONTRAST:
            return found
    return towards


def from_theme(theme: Any) -> Scheme:
    """Make a scheme from a vendored theme."""
    dark = theme.is_dark_theme()
    base, alternate = (theme.mantle, theme.base) if dark else (theme.crust, theme.mantle)
    link = ""
    if contrast(theme.secondary, base) < FAINT_CONTRAST:
        bubbles = (mix(base, theme.text, BUBBLE_OTHER_MIX), mix(base, theme.secondary, BUBBLE_ME_MIX))
        link = deepened(theme.secondary, theme.text, (base, alternate, theme.base, *bubbles)).name()
    highlight_text = max((theme.text, theme.mantle), key=lambda color: contrast(color, theme.primary))
    match_text = theme.mantle if theme.green.valueF() > 0.5 else theme.text
    return Scheme(
        window=theme.base.name(),
        base=base.name(),
        alternate=alternate.name(),
        text=theme.text.name(),
        highlight=theme.primary.name(),
        highlight_text=highlight_text.name(),
        match=theme.green.name(),
        match_text=match_text.name(),
        link=link,
        theme=theme,
    )


def display_name(name: str) -> str:
    """Turn a theme's file-style name into the name shown."""
    return " ".join(NAME_WORDS.get(word, word.title()) for word in name.split("_"))


def themed_schemes() -> dict[str, Scheme]:
    """Make a scheme of every vendored theme, sorted by name."""
    schemes = {
        display_name(name): from_theme(theme) for name, theme in get_themes().items()
    }
    return dict(sorted(schemes.items()))


SCHEMES = {"Classic": CLASSIC, "Original": ORIGINAL, **themed_schemes()}
TINT_SOURCES = {item.link: item.theme.secondary.name() for item in SCHEMES.values() if item.theme is not None and item.link}


def tint_source(link: QColor) -> QColor:
    """Give the colour a scheme's link colour was deepened from, or the link colour itself."""
    return QColor(TINT_SOURCES.get(link.name(), link.name()))


def available_schemes() -> dict[str, Scheme]:
    """Give all the schemes by name."""
    return dict(SCHEMES)


def default_scheme() -> Scheme:
    """Give the scheme used when none is saved."""
    return SCHEMES.get(DEFAULT_SCHEME, CLASSIC)


def _ini(application: str) -> QSettings:
    """Open an application's settings file."""
    return QSettings(QSettings.Format.IniFormat, QSettings.Scope.UserScope, SETTINGS_ORGANIZATION, application)


def settings() -> QSettings:
    """Open the settings file, first copying over the file of the program's former name."""
    current, legacy = _ini(SETTINGS_APPLICATION).fileName(), _ini(LEGACY_SETTINGS_APPLICATION).fileName()
    if not os.path.exists(current) and os.path.exists(legacy):
        shutil.copyfile(legacy, current)
    return _ini(SETTINGS_APPLICATION)


def saved_scheme() -> Scheme:
    """Give the scheme saved in the settings."""
    name = settings().value(THEME_KEY)
    return (
        available_schemes().get(name, default_scheme())
        if isinstance(name, str)
        else default_scheme()
    )


def save_scheme_name(name: str) -> None:
    """Save the name of the chosen scheme."""
    store = settings()
    store.setValue(THEME_KEY, name)
    store.sync()


def match_title_bars(palette: QPalette) -> None:
    """Have the system draw the title bars light or dark to suit a palette, where windows have the system's own title bars."""
    hints = QGuiApplication.styleHints()
    if sys.platform in NATIVE_TITLE_BAR_PLATFORMS and hints is not None and hasattr(hints, "setColorScheme"):
        dark = palette.color(QPalette.ColorRole.Window).lightness() < DARK_WINDOW_BELOW
        hints.setColorScheme(Qt.ColorScheme.Dark if dark else Qt.ColorScheme.Light)


def build_palette(scheme: Scheme, base_palette: QPalette | None = None) -> QPalette:
    """Make a palette from a scheme."""
    if scheme.theme is not None:
        palette = QPalette(base_palette) if base_palette is not None else QPalette()
        update_palette(palette, scheme.theme)
        palette.setColor(QPalette.ColorGroup.Active, QPalette.ColorRole.HighlightedText, QColor(scheme.highlight_text))
        if scheme.link:
            for role in (QPalette.ColorRole.Link, QPalette.ColorRole.LinkVisited):
                palette.setColor(QPalette.ColorGroup.Active, role, QColor(scheme.link))
        palette.setColor(QPalette.ColorGroup.Inactive, QPalette.ColorRole.HighlightedText, palette.color(QPalette.ColorGroup.Inactive, QPalette.ColorRole.Text))
        return palette
    window, base, alternate = (
        QColor(scheme.window),
        QColor(scheme.base),
        QColor(scheme.alternate),
    )
    text = QColor(scheme.text)
    highlight, highlight_text = QColor(scheme.highlight), QColor(scheme.highlight_text)
    link = QColor(scheme.link or scheme.highlight)
    dim = mix(text, window, 0.5)
    palette = QPalette(window, window)
    roles = QPalette.ColorRole
    for role, color in (
        (roles.Window, window),
        (roles.WindowText, text),
        (roles.Base, base),
        (roles.AlternateBase, alternate),
        (roles.Text, text),
        (roles.Button, window),
        (roles.ButtonText, text),
        (roles.BrightText, text),
        (roles.ToolTipBase, base),
        (roles.ToolTipText, text),
        (roles.Highlight, highlight),
        (roles.HighlightedText, highlight_text),
        (roles.Link, link),
        (roles.LinkVisited, link),
        (roles.PlaceholderText, dim),
    ):
        palette.setColor(role, color)
    for role in (roles.WindowText, roles.Text, roles.ButtonText, roles.PlaceholderText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, dim)
    return palette
