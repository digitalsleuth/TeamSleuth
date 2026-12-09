"""Turns the app-state records of Teams (search, cards, settings, presence) into table rows."""

import re
from collections.abc import Callable, Iterator
from typing import Any

from teamsleuth.aliases import Row
from teamsleuth.util import dumps, fmt_ts, html_to_text, loads_loose, shorten, ts_key

SUGGESTION_STORE = "zeroquerysuggestions"
TYPED_SEARCH = "SEARCH"
ENTITY_LABELS = {"GROUPCHAT": "group chat", "CHAT": "chat", "PEOPLE": "person", "PERSON": "person", "CHANNEL": "channel", "TEAM": "team", "FILE": "file", "MESSAGE": "message"}
CARD_KEY_RE = re.compile(r"^(?P<conversation>.+)_(?P<message>\d+)_(?P<index>\d+)$")
CARD_TEXT_KEYS = ("title", "subtitle", "label", "text", "altText", "placeholder")
CARD_SKIPPED_KEYS = ("data", "msteams")
CHAT_PREFIXES = ("19:", "48:")
SEPARATOR = " · "
SUMMARY_LIMIT = 600
VALUE_LIMIT = 80
MILLIS_SUFFIX = "_epoch_millis"


def entity_label(kind: Any) -> str:
    """Name the kind of a search suggestion."""
    return ENTITY_LABELS.get(str(kind or "").upper(), str(kind or "").lower() or "item")


def _text(value: Any) -> str:
    """Show a stored name or text value as text."""
    return value.get("displayName") or value.get("text") or "" if isinstance(value, dict) else str(value or "")


def search_fields(store: str, value: Row, label: Callable[[str], str]) -> Row:
    """Make a search-history row from a stored search or suggestion."""
    entity = value.get("autoSuggestEntity")
    target = str(value.get("uniqueId") or (entity if isinstance(entity, str) else "") or "")
    detail = []
    if store == SUGGESTION_STORE:
        entity = entity if isinstance(entity, dict) else {}
        kind = f"Suggestion shown by Teams ({entity_label((entity.get('metaData') or {}).get('entityType'))})"
        target = str(entity.get("id") or target)
        name = _text(entity.get("title")) or label(target)
        detail = [_text(item) for item in entity.get("subTitles") or []]
    elif value.get("entityType") == TYPED_SEARCH:
        kind = "Search query"
        name = str((entity.get("searchQuery") if isinstance(entity, dict) else entity) or target)
    else:
        kind = f"Selected from search ({entity_label(value.get('entityType'))})"
        name = (_text(entity.get("title")) or _text(entity)) if isinstance(entity, dict) else ""
        name = name or label(target)
    return {
        "time": fmt_ts(value.get("lastClickedTime")),
        "_time": ts_key(value.get("lastClickedTime")),
        "kind": kind,
        "name": name or target,
        "detail": SEPARATOR.join(filter(None, detail)),
        "position": value.get("position", ""),
        "target": target,
        "conversation_id": target if target.startswith(CHAT_PREFIXES) else "",
    }


def card_content(node: Any, texts: list[str], urls: list[str]) -> None:
    """Collect the visible text and links of an adaptive card."""
    if isinstance(node, list):
        for item in node:
            card_content(item, texts, urls)
    elif isinstance(node, dict) and node.get("isVisible") is not False:
        for key, item in node.items():
            if key in CARD_TEXT_KEYS and isinstance(item, str) and item.strip():
                texts.append(" ".join(item.split()))
            elif key == "url" and isinstance(item, str):
                urls.append(item)
            elif key not in CARD_SKIPPED_KEYS:
                card_content(item, texts, urls)


def card_fields(key_text: str, value: Row, label: Callable[[str], str]) -> Row:
    """Make an adaptive-card row from a stored card."""
    key = str(value.get("cacheKey") or key_text)
    found = CARD_KEY_RE.match(key)
    conversation_id = found["conversation"] if found else ""
    data = value.get("data")
    texts: list[str] = []
    urls: list[str] = []
    card_content(loads_loose(data) if isinstance(data, str) else data, texts, urls)
    return {
        "created": fmt_ts(value.get("createdOn")),
        "_time": ts_key(value.get("createdOn")),
        "last_used": fmt_ts(value.get("lastUsedOn")),
        "conversation_id": conversation_id,
        "conversation": label(conversation_id) or conversation_id,
        "message_id": found["message"] if found else "",
        "card_index": found["index"] if found else "",
        "text": SEPARATOR.join(texts),
        "links": SEPARATOR.join(urls),
        "key": key,
    }


def setting_changes(node: Any, path: tuple[str, ...] = ()) -> Iterator[tuple[str, Any, Any]]:
    """Walk a settings tree and give each setting with its old and new value."""
    if isinstance(node, dict) and ("oldValue" in node or "newValue" in node):
        yield ".".join(path), node.get("oldValue"), node.get("newValue")
    elif isinstance(node, dict) and node:
        for key, item in node.items():
            yield from setting_changes(item, (*path, str(key)))
    elif path:
        yield ".".join(path), None, node


def _short(value: Any) -> str:
    """Show a value as short JSON."""
    return shorten(dumps(value, indent=None), VALUE_LIMIT)


def _state_row(kind: str, name: str, summary: str, stamp: Any = None) -> Row:
    """Make an app-state row."""
    return {"time": fmt_ts(stamp), "_time": ts_key(stamp), "kind": kind, "name": shorten(name, SUMMARY_LIMIT), "summary": shorten(summary, SUMMARY_LIMIT)}


def setting_fields(key_text: str, value: Row, label: Callable[[str], str]) -> Row:
    """Make an app-state row from a settings change."""
    changes = list(setting_changes(value.get("settings")))
    return _state_row(
        f"Settings change ({len(changes):,})",
        ", ".join(path for path, _, _ in changes),
        "; ".join(f"{path}: {_short(old)} → {_short(new)}" for path, old, new in changes),
        value.get("timestamp"),
    )


def request_fields(key_text: str, value: Row, label: Callable[[str], str]) -> Row:
    """Make an app-state row from an app request list."""
    items = value.get("items")
    count = len(items) if isinstance(items, (list, dict)) else 0
    return _state_row("App request list", str(value.get("cacheKey") or key_text), f"{count:,} item(s)" + (f": {_short(items)}" if count else ""), value.get("lastUpdateTime"))


def offline_fields(key_text: str, value: Row, label: Callable[[str], str]) -> Row:
    """Make an app-state row from an offline action."""
    items = value.get("oamObject")
    return _state_row(
        "Offline action queue",
        f"action {value.get('oamId', key_text)} (type {value.get('oamDataType', '?')})",
        dumps(items, indent=None) if items else "no pending objects",
    )


def layout_fields(key_text: str, value: Row, label: Callable[[str], str]) -> Row:
    """Make an app-state row from a layout preference."""
    return _state_row("Layout preference", str(value.get("layoutName") or key_text), _short(value.get("value")))


def _mapping(value: Any) -> Row:
    """Give the value if it is a dictionary, otherwise an empty one."""
    return value if isinstance(value, dict) else {}


def presence_fields(key_text: str, value: Row, label: Callable[[str], str]) -> Row:
    """Make an app-state row from a cached presence."""
    outer = _mapping(value.get("presence"))
    status = _mapping(outer.get("presence"))
    person = str(outer.get("mri") or value.get("sourceEncodedMri") or key_text)
    away = _mapping(status.get("calendarData")).get("isOutOfOffice")
    note = _mapping(status.get("note"))
    capabilities = status.get("capabilities")
    details = [
        *(f"{title}: {status[name]}" for title, name in (("availability", "availability"), ("activity", "activity"), ("device", "deviceType"), ("source network", "sourceNetwork")) if status.get(name)),
        "" if away is None else f"out of office: {'yes' if away else 'no'}",
        f"capabilities: {', '.join(map(str, capabilities))}" if isinstance(capabilities, list) and capabilities else "",
        f"ID: {person}",
        "Time = when this person was last active, as reported" if status.get("lastActiveTime") else "no last-active time",
        f"status message: {html_to_text(note.get('message')) or '(empty)'}" if note else "",
        *(f"message {word}: {fmt_ts(note[name])} UTC" for word, name in (("published", "publishTime"), ("expires", "expiry")) if note.get(name)),
    ]
    return _state_row("Cached presence of a person", label(person) or person, "; ".join(filter(None, details)), status.get("lastActiveTime"))


def endpoint_fields(key_text: str, value: Row, label: Callable[[str], str]) -> Row:
    """Make an app-state row from a presence endpoint."""
    user = str(value.get("loginUserMri") or "")
    return _state_row(
        "Presence endpoint ID",
        str(value.get("endpointId") or key_text),
        f"login user: {label(user) or user} ({user}); Time = the record's last-active time",
        value.get("lastActiveTimestamp"),
    )


def tenant_sync_fields(key_text: str, value: Row, label: Callable[[str], str]) -> Row:
    """Make an app-state row from a tenant directory sync entry."""
    name, stored = str(value.get("id") or key_text), value.get("value")
    return _state_row("Tenant directory sync", name, f"value: {_short(stored)}", stored if name.endswith(MILLIS_SUFFIX) else None)


def channel_fields(key_text: str, value: Row, label: Callable[[str], str]) -> Row:
    """Make an app-state row from an entry of the all-channels list."""
    thread = str(value.get("threadId") or key_text)
    team = str(value.get("teamThreadId") or "")
    details = [
        *(f"{title}: {value[name]}" for title, name in (("type", "channelType"), ("state", "channelState"), ("archive state", "archiveState")) if value.get(name)),
        f"created: {fmt_ts(value['createdTime'])} UTC" if value.get("createdTime") else "",
        "Time = the channel's last activity, as stored" if value.get("lastActivity") else "no last-activity time",
        f"team thread ID: {team}" if team and team != thread else "",
        f"ID: {thread}",
        *(f"{title}: {value[name]}" for title, name in (("files", "sharepointUrl"), ("link", "webUrl"), ("description", "description")) if value.get(name)),
    ]
    return {**_state_row("Channel in the all-channels list", str(value.get("displayName") or thread), "; ".join(filter(None, details)), value.get("lastActivity")), "conversation_id": thread}


STATE_SOURCES: dict[tuple[str, str], Callable[[str, Row, Callable[[str], str]], Row]] = {
    ("tenant-directory-manager", "internaldata"): tenant_sync_fields,
    ("settings-tracker-manager", "settings-tracker"): setting_fields,
    ("usr-app-request-manager", "usr-app-request-map"): request_fields,
    ("offline-actions-manager", "OAMData"): offline_fields,
    ("teams-grid-view-manager", "teams-grid-layout"): layout_fields,
    ("presence-manager", "user-presence-store"): presence_fields,
    ("presence-manager", "user_presence_endpoint_ids"): endpoint_fields,
    ("get-all-channels-manager", "get-all-channels-manager-cache-store"): channel_fields,
}
