"""Adds TeamSleuth to a Linux desktop's application list, with its own icon, for the current user only."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from teamsleuth import __assets__

DESKTOP_NAME = "teamsleuth"


def data_folder() -> Path:
    """Give the folder the desktop reads per-user entries and icons from, past the private one a snap's terminal points to."""
    if os.environ.get("SNAP"):
        return Path(os.environ.get("SNAP_REAL_HOME") or Path.home(), ".local", "share")
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


def launch_command() -> list[str]:
    """Give the command that starts this TeamSleuth: the built executable, or Python with the launcher when run from source."""
    if getattr(sys, "frozen", False):
        return [str(Path(sys.executable).resolve())]
    return [str(Path(sys.executable).resolve()), str(Path(__file__).resolve().parents[1] / "teamsleuth.py")]


def quoted(argument: str) -> str:
    """Quote one argument for an Exec line, escaped as the desktop entry specification asks."""
    return ('"' + re.sub(r'([\\"`$])', r"\\\1", argument).replace("%", "%%") + '"').replace("\\", "\\\\")


def entry_text(command: list[str]) -> str:
    """Give the contents of the desktop entry that starts a command."""
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=TeamSleuth\n"
        "Comment=Parser for Microsoft Teams data\n"
        f"Exec={' '.join(quoted(argument) for argument in command)} %f\n"
        f"Icon={DESKTOP_NAME}\n"
        f"StartupWMClass={DESKTOP_NAME}\n"
        "Terminal=false\n"
        "Categories=Utility;\n"
    )


def add_desktop_entry() -> Path:
    """Write the desktop entry and icon for this TeamSleuth, ask the desktop to read them again, and give the entry's path."""
    data = data_folder()
    entry = data / "applications" / f"{DESKTOP_NAME}.desktop"
    icons = data / "icons" / "hicolor" / "512x512" / "apps"
    entry.parent.mkdir(parents=True, exist_ok=True)
    icons.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(__assets__ / "logo.png", icons / f"{DESKTOP_NAME}.png")
    entry.write_text(entry_text(launch_command()), encoding="utf-8")
    for refresh in (["update-desktop-database", str(entry.parent)], ["gtk-update-icon-cache", "--quiet", str(data / "icons" / "hicolor")]):
        if shutil.which(refresh[0]):
            try:
                subprocess.run(refresh, check=False, capture_output=True, timeout=10)
            except (OSError, subprocess.SubprocessError):
                pass
    return entry
