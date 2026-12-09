"""The case object that holds every table, and the helpers that read Teams records."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from teamsleuth import notifications, threadmarks
from teamsleuth.aliases import Row, Rows
from teamsleuth.columns import TABLES
from teamsleuth.idb import CURRENT, RECOVERED, TOMBSTONE, UNVERIFIED, IdbDump, IdbRecord
from teamsleuth.util import loads_loose

if TYPE_CHECKING:
    from teamsleuth.discover import Artifact
    from teamsleuth.teamsmessages import Directory

MANAGER_RE = re.compile(r"^Teams:(?P<manager>[^:]+):(?P<client>[\w-]+-client):(?P<rest>.+)$")
MAIN_CLIENT = "react-web-client"
CLIENTS_KEY = "Other Teams client databases read"
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
MRI_ORG_RE = re.compile(r"8:orgid:([0-9a-f-]{36})", re.I)
ACCOUNT_PAIR_RE = re.compile(rf"\|({UUID_RE.pattern})\.({UUID_RE.pattern})\|", re.I)
TENANT_SOURCE_KEY = "Tenant ID taken from"
TENANT_SOURCE = "the names of the signed-in account’s sign-in entries in Local Storage"
SPECIAL_THREADS = {
    "48:notes": "Notes (self chat)",
    "48:drafts": "Drafts",
    "48:mentions": "Mentions",
    "48:saved": "Saved messages",
    "48:calllogs": "Call logs",
    "48:notifications": "Notifications",
    "48:annotations": "Annotations",
}
MESSAGE_STORES = {
    ("replychain-manager", "replychains"),
    ("replychain-manager", "replychains-2"),
    ("streams-replychain-manager", "drafts"),
    ("streams-replychain-manager", "mentions"),
    ("streams-replychain-manager", "saved"),
}
THREAD_STORES = {("replychain-manager", "replychains"), ("replychain-manager", "replychains-2")}
MESSAGE_SOURCE_LABELS = {
    "replychains": "reply chains",
    "replychains-2": "reply chains",
    "drafts": "drafts",
    "mentions": "mentions",
    "saved": "saved",
}
SYSTEM_TYPES = ("ThreadActivity/", "Event/", "Control/", "Notification")
TEMPORARY_ID = "-1"
TEMPORARY_COPY = f"temporary copy, stored with ID {TEMPORARY_ID}"
NOT_SET = (None, "", 0, "0", False, "false")
LOCALE_RE = re.compile(r"^[a-z]{2}(-[a-z]{2,4})?$", re.I)
PREVIEW = 160
QUOTE_LIMIT = 100
SUMMARY_LIMIT = 240
SHARED_STORE = ("p2p-shared-manager", "p2p-shared")
TENANT_USERS = ("tenant-directory-manager", "tenant-users")
MESSAGE_CATEGORIES = ("Message", "Message edited", "Message deleted")
CALL_CATEGORIES = (notifications.CALL_RECORD, f"{notifications.CALL_RECORD} edited", f"{notifications.CALL_RECORD} deleted")
PEOPLE_STORES = (("profiles", "profiles"), ("substrate-suggestions-manager", "people"), TENANT_USERS)
SHARED_FILES = "Shared in chat (files)"
SHARED_MEDIA = "Shared in chat (media)"
IN_LIST, IN_MESSAGE, IN_BOTH = "Shared list", "Message", "Message and shared list"
PROFILE_INFO = ("Display name", "E-mail", "User principal name", "User object ID", "Tenant ID", "Teams client version(s)")
TABLE_COLUMNS = {name: columns for name, _, columns in TABLES}
VERSION_COLUMNS = ("state", "version_note")


def _by(field: str) -> Callable[[Row], Any]:
    """Give a sort key that reads one column."""
    return lambda row: row[field]


TABLE_ORDER: dict[str, tuple[Callable[[Row], Any], bool]] = {
    "conversations": (_by("last_message"), True),
    "messages": (lambda row: (row["_time"], row["conversation_id"], row["id"]), False),
    "people": (lambda row: row["name"].lower(), False),
    "calendar": (_by("start"), True),
    "files": (_by("time"), True),
    "missing_threads": (lambda row: (row["_time"], row["latest"]), True),
    **{name: (_by("_time"), True) for name in ("notifications","activity", "calls", "meetings", "links", "downloads", "reactions", "markers", "events", "search_history", "cards", "app_state", "sync_history", "contacts", "tabs", "app_visits", "log_events", "loop_texts")},
    "whiteboards": (lambda row: (row["path"], row.get("document_id", ""), row.get("_copy", 0), row["_board"], row["_order"]), False),
    "team_tags": (lambda row: row["name"].lower(), False),
    "user_profiles": (lambda row: (not row["is_me"], row["name"].lower(), row["user_id"]), False),
    "timeline": (_by("_time"), False),
    "tokens": (lambda row: (row["_expires"], row["kind"], row["fingerprint"]), True),
}


@dataclass
class TeamsCase:
    root: str = ""
    artifacts: list[Artifact] = field(default_factory=list)
    dumps: list[IdbDump] = field(default_factory=list)
    info: dict[str, Any] = field(default_factory=dict)
    conversations: Rows = field(default_factory=list)
    messages: Rows = field(default_factory=list)
    notifications: Rows = field(default_factory=list)
    missing_threads: Rows = field(default_factory=list)
    user_profiles: Rows = field(default_factory=list)
    people: Rows = field(default_factory=list)
    calendar: Rows = field(default_factory=list)
    files: Rows = field(default_factory=list)
    links: Rows = field(default_factory=list)
    downloads: Rows = field(default_factory=list)
    activity: Rows = field(default_factory=list)
    calls: Rows = field(default_factory=list)
    meetings: Rows = field(default_factory=list)
    reactions: Rows = field(default_factory=list)
    markers: Rows = field(default_factory=list)
    events: Rows = field(default_factory=list)
    search_history: Rows = field(default_factory=list)
    sync_history: Rows = field(default_factory=list)
    contacts: Rows = field(default_factory=list)
    team_tags: Rows = field(default_factory=list)
    tabs: Rows = field(default_factory=list)
    loop_texts: Rows = field(default_factory=list)
    whiteboards: Rows = field(default_factory=list)
    app_visits: Rows = field(default_factory=list)
    log_events: Rows = field(default_factory=list)
    cards: Rows = field(default_factory=list)
    app_state: Rows = field(default_factory=list)
    tokens: Rows = field(default_factory=list)
    cache_entries: Rows = field(default_factory=list)
    timeline: Rows = field(default_factory=list)
    log_files: Rows = field(default_factory=list)
    directory: Directory | None = None
    accounts: dict[str, Row] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)
    tags: dict[str, Any] = field(default_factory=dict)
    searches: list[Any] = field(default_factory=list)
    file_problems: list[Any] = field(default_factory=list)
    compressed: bool = False


def pick(mapping: Any, *names: str) -> Any:
    """Give the first of the named fields that has a value."""
    if not isinstance(mapping, dict):
        return None
    for name in names:
        value = mapping.get(name)
        if value not in (None, ""):
            return value
    return None


def db_parts(database: str | None) -> tuple[str, str]:
    """Split a Teams database name into its manager and its locale."""
    match = MANAGER_RE.match(database or "")
    if not match:
        return "", ""
    rest = match.group("rest")
    locale = rest.rsplit(":", 1)[-1]
    return match.group("manager"), locale if LOCALE_RE.match(locale) else ""


def store_key(record: IdbRecord) -> tuple[str, str]:
    """Give the manager and store a record belongs to."""
    return db_parts(record.database)[0], record.store


def other_client(database: str | None) -> str:
    """Name the Teams client of a database when it is not the main web client."""
    match = MANAGER_RE.match(database or "")
    return match.group("client") if match and match.group("client") != MAIN_CLIENT else ""


def client_info(records: Iterable[IdbRecord]) -> dict[str, str]:
    """Note the other Teams clients whose databases were read."""
    clients = sorted({other_client(record.database) for record in records if record.state != UNVERIFIED} - {""})
    return {CLIENTS_KEY: ", ".join(clients)} if clients else {}


def database_owner(database: str | None) -> str | None:
    """Give the account that a database belongs to."""
    match = MANAGER_RE.match(database or "")
    if not match:
        return database
    head, _, tail = match.group("rest").rpartition(":")
    owner = head if LOCALE_RE.match(tail) else match.group("rest")
    found = UUID_RE.findall(owner)
    return found[-1].lower() if found else owner


def mark_threads(rows: Rows, records: list[IdbRecord]) -> None:
    """Mark which threads are saved or followed."""
    threads = [record for record in records if record.state != TOMBSTONE and store_key(record) in THREAD_STORES and isinstance(record.value, dict)]
    threadmarks.apply(with_folded(rows), threads, database_owner)


def _json(value: Any) -> Any:
    """Read a value that may be JSON text; give an empty list when there is nothing."""
    parsed = loads_loose(value) if isinstance(value, str) else value
    return parsed if parsed is not None else []


def row_rank(row: Row) -> tuple[bool, bool, bool, bool]:
    """Rank copies of a row so that the best one is kept."""
    return (row["state"] == CURRENT, not row.get("temporary"), row["state"] != RECOVERED, not any("last message" in source for source in row["sources"]))


def merge_rows(rows: Rows, key_of: Callable[[Row], Any]) -> Rows:
    """Merge rows with the same key, keeping the best one and folding the others into it."""
    merged: dict[Any, Row] = {}
    for row in rows:
        key = key_of(row)
        existing = merged.get(key)
        if existing is None:
            merged[key] = row
            continue
        keep, other = (row, existing) if row_rank(row) > row_rank(existing) else (existing, row)
        keep["sources"] = list(dict.fromkeys(keep["sources"] + other["sources"]))
        keep["folded"] = keep.get("folded", []) + [other] + other.get("folded", [])
        merged[key] = keep
    return list(merged.values())


def _sources(record: IdbRecord, extra: str = "") -> list[str]:
    """Describe where a record was found."""
    manager, store = store_key(record)
    label = f"{manager or record.database} / {store}".strip(" /")
    client = other_client(record.database)
    if client:
        label += f" ({client})"
    return [f"{label}{' · ' + extra if extra else ''}"]


def _live(records: Iterable[IdbRecord], manager: str | None = None, *stores: str) -> Iterator[IdbRecord]:
    """Give the records that are not tombstones and hold a dictionary, from the chosen manager and stores."""
    for record in records:
        if record.state == TOMBSTONE or not isinstance(record.value, dict):
            continue
        record_manager, store = store_key(record)
        if (manager is None or record_manager == manager) and (not stores or store in stores):
            yield record


def _row(record: IdbRecord, **fields: Any) -> Row:
    """Start a table row from a record."""
    return {"state": record.state, "rec": record, "sources": _sources(record), **fields}


def title_map(conversations: Rows) -> dict[str, str]:
    """Map conversation IDs to their titles."""
    titles = {notifications.THREAD: SPECIAL_THREADS[notifications.THREAD]}
    for item in sorted(conversations, key=lambda row: (row["state"] != UNVERIFIED, row["state"] == CURRENT)):
        titles[item["id"]] = item["title"]
    return titles


def with_folded(rows: Rows) -> Iterator[Row]:
    """Give each row followed by the copies folded into it."""
    for row in rows:
        yield row
        yield from row.get("folded", [])


def teams_records(dumps: list[IdbDump]) -> list[IdbRecord]:
    """Give the records of every IndexedDB dump."""
    return [record for dump in dumps if dump.kind == "indexeddb" for record in dump.records]
