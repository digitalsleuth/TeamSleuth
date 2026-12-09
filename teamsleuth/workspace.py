"""Reads the sync state, contacts, team tags and channel tabs that the Teams workspace records hold into table rows."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from teamsleuth.aliases import Row, Rows
from teamsleuth.util import clean_name, dumps, fmt_ts, parse_time, ts_key

THREAD_PREFIXES = ("19:", "48:")
SYNC_FIELDS = ("lastSyncTime", "lastWrittenAt", "lastPrunedRetentionHorizon", "syncStatePruneHistory", "chatServiceStartOfSyncWindow", "_isSyncedToStartOfTime")
CONTACT_LISTS = ("addresses", "positions", "websites", "webAccounts", "relationships", "anniversaries", "notes")
CONTACT_VALUE_KEYS = ("address", "number", "phoneNumber", "value", "url")


def _when(value: Any) -> str:
    """Give a stored time as text, or an empty text if it is not a time."""
    return fmt_ts(value) if parse_time(value) else ""


def _as_stored(value: Any) -> str:
    """Give a stored true or false as text, or an empty text for anything else."""
    return {True: "true", False: "false"}.get(value, "") if isinstance(value, bool) else ""


def sync_fields(value: Row, titles: Mapping[str, str], cached: Mapping[str, Sequence[tuple[Any, Any]]]) -> Row | None:
    """Read the sync state of a conversation record, or None if the record holds none."""
    ident = str(value.get("id") or "")
    if not ident.startswith(THREAD_PREFIXES) or not any(name in value for name in SYNC_FIELDS):
        return None
    pruned = [(item.get("time"), str(item.get("reason") or "")) for item in value.get("syncStatePruneHistory") or [] if isinstance(item, dict)]
    jobs = Counter(reason for _, reason in pruned)
    times = sorted(filter(None, (when for when, _ in cached.get(ident, ()))))
    last = value.get("lastSyncTime") if parse_time(value.get("lastSyncTime")) else value.get("lastWrittenAt")
    return {
        "time": _when(last),
        "_time": ts_key(last),
        "conversation": titles.get(ident) or ident,
        "conversation_id": ident,
        "last_sync": _when(value.get("lastSyncTime")),
        "written": _when(value.get("lastWrittenAt")),
        "window_start": _when(value.get("chatServiceStartOfSyncWindow")),
        "window_end": _when(value.get("chatServiceEndOfSyncWindow")),
        "to_start": _as_stored(value.get("_isSyncedToStartOfTime")),
        "gap": _as_stored(value.get("isGapDetected")),
        "horizon": _when(value.get("lastPrunedRetentionHorizon")),
        "prunings": "; ".join(f"{reason or '(no reason)'} ×{count}" for reason, count in sorted(jobs.items())),
        "last_pruned": max((_when(when) for when, _ in pruned), default=""),
        "pruning_list": [(_when(when), reason) for when, reason in pruned],
        "cached_messages": len(cached.get(ident, ())),
        "first_cached": times[0] if times else "",
    }


def cached_times(messages: Iterable[Row]) -> dict[str, list[tuple[Any, Any]]]:
    """List the time and ID of each cached message of each conversation."""
    found: dict[str, dict[Any, tuple[Any, Any]]] = {}
    for row in messages:
        found.setdefault(row["conversation_id"], {}).setdefault(row["id"], (row["time"], row["id"]))
    return {conversation: list(entries.values()) for conversation, entries in found.items()}


def _entry(item: Row) -> str:
    """Give a contact detail, such as an address or a number, as text."""
    value = next((item[key] for key in CONTACT_VALUE_KEYS if item.get(key)), None)
    if value:
        return f"{value} ({item['type']})" if item.get("type") else str(value)
    detail = item.get("detail")
    if isinstance(detail, dict):
        return ", ".join(f"{key}: {part if isinstance(part, str) else dumps(part, indent=None)}" for key, part in detail.items() if part not in (None, "", [], {}))
    return dumps(item, indent=None)


def _listed(items: Any) -> str:
    """Give a list of contact details as text, joined with semicolons."""
    return "; ".join(filter(None, (_entry(item) if isinstance(item, dict) else str(item or "") for item in (items if isinstance(items, list) else []))))


def contact_fields(key_text: str, value: Row) -> Row:
    """Read a contact record into a row."""
    name: Any = value.get("name") if isinstance(value.get("name"), dict) else {}
    shown = clean_name(name.get("displayName") or " ".join(filter(None, (name.get("first"), name.get("last")))))
    modified = value.get("lastModifiedDateTime")
    return {
        "time": _when(modified),
        "_time": ts_key(modified),
        "name": shown,
        "emails": _listed(value.get("emails")),
        "phones": _listed(value.get("phones")),
        "other": "; ".join(f"{title}: {found}" for title in CONTACT_LISTS if (found := _listed(value.get(title)))),
        "labels": "; ".join(str(item.get("displayName")) for item in value.get("systemTags") or [] if isinstance(item, dict) and item.get("displayName")),
        "created": _when(value.get("createdDateTime")),
        "modified": _when(modified),
        "contact_id": str(value.get("id") or key_text),
        "mri": str(value.get("mri") or ""),
    }


def tag_fields(value: Row, label: Callable[[Any], str], titles: Mapping[str, str]) -> Row | None:
    """Read a team tag record into a row, or give None if the record is not a tag."""
    if not value.get("tagName") and not value.get("tagId"):
        return None
    thread = str(value.get("threadId") or "")
    members = [str(item) for item in value.get("memberIds") or [] if item]
    return {
        "time": "",
        "_time": 0.0,
        "name": str(value.get("tagName") or ""),
        "tag_type": str(value.get("tagType") or ""),
        "conversation": str(value.get("threadName") or titles.get(thread) or thread),
        "members": "; ".join(label(item) or item for item in members),
        "listed": len(members),
        "member_count": value.get("memberCount"),
        "tag_id": str(value.get("tagId") or ""),
        "conversation_id": thread,
        "member_ids": "; ".join(members),
    }


def tab_rows(value: Row, titles: Mapping[str, str]) -> Rows:
    """Read the tabs of a conversation record into rows."""
    thread = str(value.get("cacheKey") or "")
    cached = value.get("cachedAt")
    found: Rows = []
    for item in value.get("items") or []:
        if not isinstance(item, dict):
            continue
        configuration: Any = item.get("configuration") if isinstance(item.get("configuration"), dict) else {}
        found.append(
            {
                "time": _when(cached),
                "_time": ts_key(cached),
                "conversation": titles.get(thread) or thread,
                "name": str(item.get("name") or ""),
                "tab_type": str(item.get("tabType") or ""),
                "url": str(configuration.get("contentUrl") or configuration.get("websiteUrl") or ""),
                "pin": str(item.get("tabPinState") or ""),
                "app_id": str(item.get("appId") or ""),
                "tab_id": str(item.get("id") or ""),
                "entity_id": str(configuration.get("entityId") or ""),
                "conversation_id": thread,
            }
        )
    return found
