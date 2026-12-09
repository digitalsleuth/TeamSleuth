"""Small helpers shared by the page views."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QUrl, Qt
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QMessageBox, QWidget

from teamsleuth import columns as cols
from teamsleuth.aliases import Row
from teamsleuth.idb import CURRENT, UNVERIFIED
from teamsleuth.profiles import PROFILE
from teamsleuth.render import row_details


DELETION_COLUMN_NOTE = "Deleted by is filled in only where the record names someone."
SOURCE_LAYOUT = "_sources"


def detail_for(columns: Sequence[Any]) -> Callable[[Row, Any], str]:
    """Give a function that builds the details of a row for the given columns."""
    return lambda row, colors: row_details(row, columns, colors)


def best_version(row: Row) -> tuple[bool, bool]:
    """Give a sort key that puts the current version of a record first and an unverified one last."""
    return row["state"] == UNVERIFIED, row["state"] != CURRENT


def original_message(messages: Iterable[Row], row: Row) -> Row | None:
    """Find the message that a row refers to, preferring its current version."""
    found = [
        message
        for message in messages
        if row["message_id"] and message["id"] == row["message_id"] and message["conversation_id"] == row["conversation_id"] and message.get(PROFILE) == row.get(PROFILE)
    ]
    return min(found, key=best_version, default=None)


def show_saved(parent: QWidget | None, title: str, text: str, folder: str | Path | None, file: str | Path | None = None, warning: bool = False) -> None:
    """Tell where something was saved, with buttons that open its folder or file."""
    box = QMessageBox(QMessageBox.Icon.Warning if warning else QMessageBox.Icon.Information, title, text, QMessageBox.StandardButton.Ok, parent)
    box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    box.setDefaultButton(QMessageBox.StandardButton.Ok)
    box.setEscapeButton(QMessageBox.StandardButton.Ok)
    targets: dict[Any, str | Path] = {box.addButton(label, QMessageBox.ButtonRole.ActionRole): target for label, target in (("Open Folder", folder), ("Open File", file)) if target}
    box.exec()
    if box.clickedButton() in targets:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(targets[box.clickedButton()])))


def with_source(several: object, columns: Sequence[Any], key: str) -> tuple[list[Any], str]:
    """Add the source column and a layout key when the case has several sources."""
    if not several:
        return list(columns), key
    return [cols.SOURCE_COLUMN, *columns], f"{key}{SOURCE_LAYOUT}"
