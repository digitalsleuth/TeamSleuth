"""Builds the timeline of a case, one entry for each dated event in its tables."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from teamsleuth import meetings, notifications, profiles
from teamsleuth.aliases import Row, Rows
from teamsleuth.idb import CURRENT
from teamsleuth.util import fmt_ts, shorten, ts_key
from teamsleuth.teamsbase import CALL_CATEGORIES, MESSAGE_CATEGORIES, SUMMARY_LIMIT, TeamsCase, title_map


def timeline_entry(time: Any, category: str, actor: str, conversation: str, summary: str, row: Row) -> Row:
    """Build a timeline entry for a row."""
    return {
        "time": fmt_ts(time),
        "_time": ts_key(time),
        "category": category,
        "actor": actor,
        "conversation": conversation,
        "summary": shorten(summary, SUMMARY_LIMIT),
        "state": row["state"],
        "sources": row["sources"],
        "rec": row["rec"],
        **({"more_recs": [item["rec"] for item in row["folded"]]} if row.get("folded") else {}),
    }


def log_event_entry(row: Row) -> Row:
    """Build a timeline entry for a client log event."""
    entry: Row = {
        "time": fmt_ts(row["_time"] * 1000),
        "_time": row["_time"],
        "category": f"Log: {row['event']}",
        "actor": "",
        "conversation": "",
        "summary": shorten(row["message"], SUMMARY_LIMIT),
        "state": CURRENT,
        "sources": [f"client log {row['log']}, line {row['line']}"],
        "rec": None,
        "path": row["path"],
    }
    if profiles.PROFILE in row:
        entry[profiles.PROFILE] = row[profiles.PROFILE]
    return entry


def notification_entry(row: Row) -> Row:
    """Build a timeline entry for a notification."""
    entry = timeline_entry(row["time"], f"Notification: {row['kind']}", row["actor"], row["conversation"], notifications.summary(row), row)
    if row.get("more_recs"):
        entry["more_recs"] = [*entry.get("more_recs", []), *row["more_recs"]]
    if profiles.PROFILE in row:
        entry[profiles.PROFILE] = row[profiles.PROFILE]
    return entry


def message_categories(message: Row) -> tuple[str, str, str]:
    """Give the timeline categories for a message, by whether it is a call record."""
    return CALL_CATEGORIES if message["conversation_id"] == notifications.CALL_THREAD else MESSAGE_CATEGORIES


def build_timeline(case: TeamsCase, titles: Mapping[str, str] | None = None) -> Rows:
    """Build the timeline of a case, oldest first."""
    rows: Rows = []

    def add(time: Any, category: str, actor: str, conversation: str, summary: str, row: Row) -> None:
        """Add an entry to the timeline if the row has a time."""
        if time:
            rows.append(timeline_entry(time, category, actor, conversation, summary, row))

    titles = titles or title_map(case.conversations)
    for message in case.messages:
        title = titles.get(message["conversation_id"]) or message["conversation_id"]
        categories = message_categories(message)
        add(message["time"], categories[0], message["from_name"], title, message["body"], message)
        if message["edited"]:
            add(message["edited"], categories[1], "" if message["conversation_id"] == notifications.CALL_THREAD else message["from_name"], title, message["body"], message)
        if message["deleted"]:
            add(message["deleted"], categories[2], message["deleted_by_name"], title, message["body"], message)
    for item in case.reactions:
        add(item["time"], "Reaction", item["user"], item["conversation"], f"{item['reaction']} to “{item['message']}” by {item['message_from']}", item)
    for item in case.activity:
        add(item["time"], f"Activity: {item['category']}", item["actor"], item["thread"], f"{item['kind']} {item['subtype']}".strip(), item)
    for item in case.calls:
        add(item["start"], "Call", item["caller"], item["callee"], f"{item['direction']} {item['call_type']} call, {item['call_state']}, {item['seconds']}s", item)
    for item in case.meetings:
        if item["kind"] == meetings.SHARED:
            add(item["time"], "Meeting content shared", item["actor"], item["conversation"], item["details"], item)
    for item in case.calendar:
        add(item["start"], "Calendar event", item["organizer"], item["location"], f"{item['subject']} ({'cancelled' if item['cancelled'] else item['response'] or 'scheduled'})", item)
    for item in case.files:
        if item["origin"] != "Chat attachment":
            add(item["time"], "File activity", item["who"], item["conversation"], f"{item['name']} — {item['origin']}", item)
    for item in case.markers:
        add(item["time"], "Read marker", "", item["conversation"], f"read={item['read_after']} up to {item['horizon_after']} via {item['source']}", item)
    for item in case.conversations:
        add(item["created"], "Conversation created", "", item["title"], f"{item['kind']}: {item['title']}", item)
    for item in case.search_history:
        add(item["time"], "Search history", "", item["name"], f"{item['kind']}: {item['name']}", item)
    rows += [notification_entry(item) for item in case.notifications if item["time"]]
    rows.sort(key=lambda row: row["_time"])
    return rows
