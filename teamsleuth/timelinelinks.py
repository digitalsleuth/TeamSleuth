"""Finds the table row and the conversation that a timeline row was taken from."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from teamsleuth import notifications, profiles
from teamsleuth.aliases import Row
from teamsleuth.links import row_records
from teamsleuth.teams import CALL_CATEGORIES, MESSAGE_CATEGORIES, SUMMARY_LIMIT
from teamsleuth.util import shorten

LOG_PREFIX = "Log: "
ACTIVITY_PREFIX = "Activity: "
NOTIFICATION_PREFIX = "Notification: "
BY_CATEGORY = {
    "Reaction": ("reactions", "time"),
    "Call": ("calls", "start"),
    "Meeting content shared": ("meetings", "time"),
    "Calendar event": ("calendar", "start"),
    "File activity": ("files", "time"),
    "Read marker": ("markers", "time"),
    "Conversation created": ("conversations", "created"),
    "Search history": ("search_history", "time"),
}
MESSAGE_FIELDS = ("time", "edited", "deleted")
LOG_KINDS = ("log_events", "_time")
THREAD_FIELDS = ("conversation_id", "thread_id", "thread")


def table_of(row: Row) -> tuple[Any, Any]:
    """Give the table and time field a timeline row comes from, going by its category."""
    category = row.get("category", "")
    for names in (MESSAGE_CATEGORIES, CALL_CATEGORIES):
        if category in names:
            return "messages", MESSAGE_FIELDS[names.index(category)]
    if category.startswith(LOG_PREFIX):
        return LOG_KINDS
    if category.startswith(ACTIVITY_PREFIX):
        return "activity", "time"
    if category.startswith(NOTIFICATION_PREFIX):
        return "notifications", "time"
    return BY_CATEGORY.get(category, (None, None))


def _same_text(item: Row, row: Row) -> bool:
    """Tell whether a table row holds the text that a timeline row summarises."""
    return any(isinstance(value, str) and value and shorten(value, SUMMARY_LIMIT) == row["summary"] for value in item.values())


def source_of(case_tables: Mapping[str, Sequence[Row]], row: Row) -> tuple[int, str] | None:
    """Find the table row a timeline row was taken from, giving its position and table."""
    scope, field = table_of(row)
    if scope is None:
        return None
    mine = {id(record) for record in row_records(row)}
    found: list[tuple[int, Row]] = []
    for position, item in enumerate(case_tables.get(scope, ())):
        if item.get(field) != (row["_time"] if field == "_time" else row["time"]):
            continue
        if profiles.PROFILE in item and profiles.PROFILE in row and item[profiles.PROFILE] != row[profiles.PROFILE]:
            continue
        if field == "_time":
            if item.get("path") != row.get("path"):
                continue
        elif mine and not mine & {id(record) for record in row_records(item)}:
            continue
        found.append((position, item))
    if not found:
        return None
    return next(((position for position, item in found if _same_text(item, row))), found[0][0]), scope


def conversation_of(case_tables: Mapping[str, Sequence[Row]], row: Row, source: tuple[int, str] | None) -> Row | None:
    """Find the conversation of the table row a timeline row was taken from."""
    if source is None:
        return None
    item = case_tables[source[1]][source[0]]
    if source[1] == "conversations":
        return item
    wanted = next((item[name] for name in THREAD_FIELDS if item.get(name)), None)
    if wanted is None or wanted == notifications.THREAD:
        return None
    return next((other for other in case_tables["conversations"] if other["id"] == wanted and other.get(profiles.PROFILE) == item.get(profiles.PROFILE)), None)
