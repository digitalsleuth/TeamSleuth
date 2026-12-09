"""Names the "Jump to" menu entries that open an item in its own page."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import QMenu

PREFIX = "Jump to "
NOUNS = {
    "conversations": "Conversation",
    "messages": "Message",
    "notifications": "Notification",
    "missing_threads": "Missing thread",
    "user_profiles": "Profile in User Profile",
    "people": "Person in People",
    "calendar": "Calendar event",
    "calls": "Call",
    "meetings": "Meeting record",
    "files": "File in Files",
    "links": "Link",
    "downloads": "Download",
    "activity": "Activity entry",
    "reactions": "Reaction",
    "markers": "Read marker",
    "events": "App event",
    "search_history": "Search history entry",
    "sync_history": "Sync history entry",
    "contacts": "Contact",
    "team_tags": "Team tag",
    "tabs": "Conversation tab",
    "loop_texts": "Note or Loop text",
    "whiteboards": "Whiteboard row",
    "app_visits": "App visit",
    "log_events": "Log event",
    "cards": "Adaptive card",
    "app_state": "App state entry",
    "cache_entries": "Web cache entry",
    "tokens": "Token",
    "timeline": "Timeline entry",
    "raw": "Raw record",
    "blobs": "Blob file",
    "inventory": "Inventory entry",
    "log_files": "Log file",
}
OTHER_SCOPE = "other"
LOG_LINE = "Log line"
IN_OTHER = "{kind} in Other artifacts"
CONVERSATION_TEXT = "Jump to Conversation"
RAW_TEXT = "Jump to Raw record"


def noun(scope: str, kind: str | None = None) -> str:
    """Name the kind of item a jump leads to."""
    if scope == OTHER_SCOPE:
        return IN_OTHER.format(kind=kind) if kind else "Other artifact"
    if scope == "log_files" and kind == LOG_LINE:
        return LOG_LINE
    return NOUNS.get(scope, kind or scope)


def text(scope: str, kind: str | None = None) -> str:
    """Give the text of a jump menu entry."""
    return PREFIX + noun(scope, kind)


def action(menu: QMenu | None, label: str, run: Callable[..., Any]) -> QAction | None:
    """Add a menu entry that calls a function."""
    found = menu.addAction(label)
    found.triggered.connect(lambda _=False: run())
    return found


def add(menu: QMenu | None, scope: str, kind: str | None, run: Callable[..., Any]) -> QAction | None:
    """Add a separator and a jump entry to a menu."""
    menu.addSeparator()
    return action(menu, text(scope, kind), run)
