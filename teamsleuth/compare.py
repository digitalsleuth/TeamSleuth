import json
from collections import defaultdict

from teamsleuth.idb import check_cancel

ADDED, REMOVED, CHANGED = "Added", "Removed", "Changed"
CHECK_EVERY = 2000
SKIPPED_PREFIX = "(no entry)"
SPECS = {
    "conversations": (("id",), ("title", "members", "last_message", "messages", "hidden", "deleted", "folders")),
    "messages": (("conversation_id", "id"), ("content", "system", "subject", "edited", "deleted", "deleted_by", "files_text", "reaction_text")),
    "people": (("mri", "object_id"), ("name", "email", "job_title", "department", "company", "phone")),
    "calendar": (("start", "subject", "organizer"), ("end", "location", "response", "cancelled", "attendees", "modified", "recurrence")),
    "calls": (("call_id", "start"), ("end", "seconds", "call_state", "caller", "callee")),
    "files": (("name", "who", "time"), ("size", "url", "detail", "conversation")),
    "activity": (("time", "category", "kind", "subtype", "thread", "message_id"), ("read",)),
    "reactions": (("message_time", "message_from", "user", "reaction"), ()),
    "markers": (("conversation", "source"), ("read_before", "read_after", "last_message")),
    "events": (("time", "kind", "message"), ()),
    "cache_entries": (("url",), ("status", "content_type", "body_size", "last_modified")),
    "log_files": (("name",), ("size", "lines", "first", "last")),
}


def norm(value):
    if value is None:
        return ""
    if isinstance(value, (list, dict, tuple, set)):
        return json.dumps(value, sort_keys=True, default=str, ensure_ascii=False)
    return str(value)


def values(row, fields):
    return tuple(norm(row.get(field)) for field in fields)


def preferred(rows):
    return next((row for row in rows if row.get("state") == "current"), rows[0])


def grouped(rows, identity, compared, scope):
    groups = defaultdict(dict)
    for row in rows:
        if scope == "cache_entries" and str(row.get("url", "")).startswith(SKIPPED_PREFIX):
            continue
        key = values(row, identity)
        if any(key):
            groups[key].setdefault(values(row, compared), []).append(row)
    return groups


def differences(before, after, compared):
    return [(field, norm(before.get(field)), norm(after.get(field))) for field in compared if norm(before.get(field)) != norm(after.get(field))]


def compare_scope(scope, old_rows, new_rows, cancel=None):
    identity, compared = SPECS[scope]
    old, new = grouped(old_rows, identity, compared, scope), grouped(new_rows, identity, compared, scope)
    changes = []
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


def compare_cases(old, new, cancel=None):
    changes = []
    for scope in SPECS:
        changes.extend(compare_scope(scope, getattr(old, scope), getattr(new, scope), cancel))
    return changes


def summarize(changes):
    counts = defaultdict(lambda: {ADDED: 0, REMOVED: 0, CHANGED: 0})
    for change in changes:
        counts[change["scope"]][change["change"]] += 1
    return dict(counts)
