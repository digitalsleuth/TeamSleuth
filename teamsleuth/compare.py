"""Compares two cases table by table and lists the rows added, removed or changed."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Sequence
from typing import TYPE_CHECKING, Any

from teamsleuth.aliases import Cancel, Row
from teamsleuth.idb import check_cancel

if TYPE_CHECKING:
    from teamsleuth.teamsbase import TeamsCase

ADDED, REMOVED, CHANGED = "Added", "Removed", "Changed"
CHECK_EVERY = 2000
SKIPPED_PREFIX = "(no entry)"
SPECS = {
    "conversations": (("id",), ("title", "members", "last_message", "messages", "hidden", "deleted", "folders")),
    "messages": (("conversation_id", "id"), ("content", "system", "subject", "edited", "deleted", "deleted_by", "files_text", "reaction_text", "saved", "thread_follow")),
    "notifications": (("notice_id", "conversation_id"), ("time", "kind", "what", "actor", "preview", "read", "count")),
    "missing_threads": (("conversation_id", "thread_id"), ("latest",)),
    "user_profiles": (("user_id",), ("name", "email", "upn", "organization", "tenant_id", "client", "job_title", "department", "company", "phone", "account_type", "domains", "other", "found", "messages_sent")),
    "people": (("mri", "object_id"), ("name", "email", "job_title", "department", "company", "phone", "tenant_admin")),
    "calendar": (("start", "subject", "organizer"), ("end", "location", "response", "cancelled", "attendees", "modified", "recurrence")),
    "calls": (("call_id", "start"), ("end", "seconds", "call_state", "caller", "callee")),
    "meetings": (("conversation_id", "message_id", "kind", "time", "url"), ("subject", "start", "end", "organizer", "call_length", "participants", "details", "cancelled")),
    "files": (("name", "who", "time"), ("size", "url", "detail", "conversation")),
    "links": (("conversation_id", "message_id", "url", "title"), ("who", "found", "cached", "download")),
    "downloads": (("guid", "time", "target_path"), ("outcome", "received_bytes", "ended", "opened", "last_access")),
    "activity": (("time", "category", "kind", "subtype", "thread", "message_id"), ("read",)),
    "reactions": (("message_time", "message_from", "user", "reaction"), ()),
    "markers": (("conversation", "source"), ("read_before", "read_after", "last_message")),
    "events": (("time", "kind", "message"), ()),
    "search_history": (("kind", "target"), ("time", "name")),
    "sync_history": (("conversation_id",), ("last_sync", "written", "window_start", "window_end", "horizon", "prunings", "last_pruned", "to_start", "gap")),
    "contacts": (("contact_id",), ("name", "emails", "phones", "other", "modified")),
    "team_tags": (("tag_id", "conversation_id"), ("name", "member_ids", "member_count")),
    "tabs": (("conversation_id", "tab_id"), ("name", "url", "pin")),
    "loop_texts": (("document_id", "channel"), ("text", "removed", "authors", "edited", "newest", "conversation_id")),
    "whiteboards": (("board", "row_type", "sequence", "node", "time", "kind"), ("text", "before", "item", "by", "colour", "x", "y", "width", "height", "rotation", "note")),
    "app_visits": (("time", "url", "transition"), ()),
    "log_events": (("time", "event", "message"), ()),
    "cards": (("conversation_id", "message_id", "card_index"), ("last_used", "text", "links")),
    "app_state": (("time", "kind", "name"), ("summary",)),
    "tokens": (("fingerprint", "profile"), ("kind", "user", "audience", "scopes", "expires", "seen", "when_seen", "found_in")),
    "cache_entries": (("url",), ("status", "content_type", "body_size", "last_modified")),
    "log_files": (("name",), ("size", "lines", "first", "last")),
}


def norm(value: Any) -> str:
    """Give a value as text in a form that can be compared."""
    if value is None:
        return ""
    if isinstance(value, (list, dict, tuple, set)):
        return json.dumps(value, sort_keys=True, default=str, ensure_ascii=False)
    return str(value)


def values(row: Row, fields: Iterable[str]) -> tuple[str, ...]:
    """Give the compared texts of some fields of a row."""
    return tuple(norm(row.get(field)) for field in fields)


def preferred(rows: Sequence[Row]) -> Row:
    """Pick the current row among versions of one item, or the first."""
    return next((row for row in rows if row.get("state") == "current"), rows[0])


def grouped(rows: Iterable[Row], identity: Iterable[str], compared: Iterable[str], scope: str, who: Callable[[Row], Any] | None = None) -> defaultdict[tuple[Any, ...], dict[tuple[str, ...], list[Row]]]:
    """Group rows by what identifies an item, then by what is compared."""
    groups: defaultdict[tuple[Any, ...], dict[tuple[str, ...], list[Row]]] = defaultdict(dict)
    for row in rows:
        if scope == "cache_entries" and str(row.get("url", "")).startswith(SKIPPED_PREFIX):
            continue
        key = values(row, identity)
        if who and any(key):
            key = (*key, who(row))
        if any(key):
            groups[key].setdefault(values(row, compared), []).append(row)
    return groups


def differences(before: Row, after: Row, compared: Iterable[str]) -> list[tuple[str, str, str]]:
    """List the compared fields that differ between two rows, with their old and new texts."""
    return [(field, norm(before.get(field)), norm(after.get(field))) for field in compared if norm(before.get(field)) != norm(after.get(field))]


def source_key(case: TeamsCase, shared: Collection[Any]) -> Callable[[Row], Any]:
    """Give a function that names the data source of a row so that rows of the same account in two cases match."""
    return lambda row: row.get("profile") if row.get("profile") in shared else norm((case.accounts.get(row.get("profile")) or {}).get("me"))  # type: ignore[arg-type]


def compare_scope(scope: str, old_rows: Iterable[Row], new_rows: Iterable[Row], cancel: Cancel | None = None, old_who: Callable[[Row], Any] | None = None, new_who: Callable[[Row], Any] | None = None) -> list[Row]:
    """Compare the rows of one table in two cases."""
    identity, compared = SPECS[scope]
    old, new = grouped(old_rows, identity, compared, scope, old_who), grouped(new_rows, identity, compared, scope, new_who)
    changes: list[Row] = []
    before: Any
    after: Any
    for number, key in enumerate(sorted(old.keys() | new.keys())):
        if number % CHECK_EVERY == 0:
            check_cancel(cancel)
        before, after = old.get(key), new.get(key)
        if before is None:
            changes.append({"scope": scope, "change": ADDED, "before": None, "after": preferred([row for rows in after.values() for row in rows]), "fields": [], "versions": (0, len(after))})
        elif after is None:
            changes.append({"scope": scope, "change": REMOVED, "before": preferred([row for rows in before.values() for row in rows]), "after": None, "fields": [], "versions": (len(before), 0)})
        elif before.keys() != after.keys():
            lost = [row for signature, rows in before.items() if signature not in after for row in rows]
            gained = [row for signature, rows in after.items() if signature not in before for row in rows]
            old_row = preferred(lost or [row for rows in before.values() for row in rows])
            new_row = preferred(gained or [row for rows in after.values() for row in rows])
            changes.append(
                {"scope": scope, "change": CHANGED, "before": old_row, "after": new_row, "fields": differences(old_row, new_row, compared), "versions": (len(before), len(after))}
            )
    return changes


def compare_cases(old: TeamsCase, new: TeamsCase, cancel: Cancel | None = None) -> list[Row]:
    """Compare every table of two cases."""
    changes: list[Row] = []
    several = bool(old.accounts and new.accounts)
    shared = set(old.accounts or {}) & set(new.accounts or {})
    old_who: Callable[[Row], Any] | None
    new_who: Callable[[Row], Any] | None
    old_who, new_who = (source_key(old, shared), source_key(new, shared)) if several else (None, None)
    for scope in SPECS:
        changes.extend(compare_scope(scope, getattr(old, scope), getattr(new, scope), cancel, old_who, new_who))
    return changes


def summarize(changes: Iterable[Row]) -> dict[str, dict[str, int]]:
    """Count the added, removed and changed rows of each table."""
    counts: defaultdict[str, dict[str, int]] = defaultdict(lambda: {ADDED: 0, REMOVED: 0, CHANGED: 0})
    for change in changes:
        counts[change["scope"]][change["change"]] += 1
    return dict(counts)
