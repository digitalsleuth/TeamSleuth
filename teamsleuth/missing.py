"""Lists threads that have no record or messages left in a case but are still named by leftover index entries."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from typing import Any

from teamsleuth.aliases import Row
from teamsleuth.idb import STATES, TOMBSTONE, UNVERIFIED, IdbDump
from teamsleuth.profiles import PROFILE
from teamsleuth.util import fmt_ts, ts_key

THREAD_TIME_RE = re.compile(r"^1\d{12}$")
LATEST_FIELD = "latestDeliveryTime"
NOT_A_TIME = "the thread ID is not a time"
HAS_MARKER = "a deletion marker for the thread’s data is stored (see Raw records)"
ALL_REMOVED = "each of these entries was later removed from the index"
ENTRY_NOTES = (("obsolete", "entries only in obsolete database files"), ("damaged", "entries read only from damaged files"), ("unverified", "entries read from data that failed its checksum"))
UNVERIFIED_COPY = "an unverified record is stored for this thread (see Raw records)"


def latest_of(entry: Row) -> float | None:
    """Give the latest delivery time an index entry holds, or None."""
    path, value = entry["path"], entry["value"]
    if isinstance(path, list) and isinstance(value, list) and len(path) == len(value) and LATEST_FIELD in path:
        found = value[path.index(LATEST_FIELD)]
        if isinstance(found, (int, float)) and not isinstance(found, bool) and found > 0:
            return found
    return None


def keyed_threads(dumps: Iterable[IdbDump], states: Collection[str]) -> set[tuple[str, str]]:
    """Give the conversation and thread IDs of the records that are in one of the states."""
    return {(str(record.key[0]), str(record.key[1])) for dump in dumps for record in dump.records if record.state in states and isinstance(record.key, list) and len(record.key) > 1}


def threads_with_data(dumps: Iterable[IdbDump], messages: Iterable[Row], notices: Iterable[Row]) -> set[tuple[str, str]]:
    """Give the threads that still have a record, a message or a notice."""
    found = keyed_threads(dumps, tuple(state for state in STATES if state not in (TOMBSTONE, UNVERIFIED)))
    for rows, names in ((messages, ("id", "parent_id")), (notices, ("message_id", "notice_id"))):
        for row in rows:
            found.update((row["conversation_id"], row[name]) for name in names if row.get(name))
    return found


def notes_for(thread: str, traces: Sequence[Row]) -> str:
    """Describe what is notable about the index entries that name a thread."""
    notes = [] if THREAD_TIME_RE.match(thread) else [NOT_A_TIME]
    if any(trace["marker"] for trace in traces):
        notes.append(HAS_MARKER)
    if all(trace["removed"] for trace in traces):
        notes.append(ALL_REMOVED)
    for flag, text in ENTRY_NOTES:
        count = sum(trace.get(flag, False) for trace in traces)
        if count:
            notes.append(f"{'all' if count == len(traces) else count} {text}")
    return "; ".join(notes)


def build(dumps: Collection[IdbDump], messages: Iterable[Row], notices: Iterable[Row], owner: Callable[[str], Any] | None, titles_for: Callable[[Any], Mapping[str, str]]) -> list[Row]:
    """Build a row for each thread that only leftover index entries still name."""
    known, doubtful = threads_with_data(dumps, messages, notices), keyed_threads(dumps, (UNVERIFIED,))
    grouped: defaultdict[tuple[Any, ...], list[Row]] = defaultdict(list)
    for dump in dumps:
        label = owner(dump.path) if owner else None
        for thread in dump.thread_leftovers:
            key = (thread["conversation_id"], thread["thread_id"])
            if key not in known:
                grouped[(label, *key)].extend({**entry, "store": thread["store"], "marker": thread["marker"], "folder": dump.path} for entry in thread["entries"])
    titles: dict[Any, Mapping[str, str]]
    rows: list[Row]
    titles, rows = {}, []
    for (label, conversation, thread), traces in grouped.items():
        if label not in titles:
            titles[label] = titles_for(label)
        when = int(thread) if THREAD_TIME_RE.match(thread) else None
        traces.sort(key=lambda trace: (not isinstance(trace["path"], list), str(trace["path"]), trace["seq"]))
        stores = sorted({trace["store"] for trace in traces})
        row = {
            "time": fmt_ts(when),
            "_time": ts_key(when),
            "latest": fmt_ts(max(filter(None, map(latest_of, (trace for trace in traces if not trace.get("unverified")))), default=None)),
            "conversation": titles[label].get(conversation) or conversation,
            "conversation_id": conversation,
            "thread_id": thread,
            "entry_count": len(traces),
            "stores": ", ".join(stores),
            "files": ", ".join(sorted({name for trace in traces for name in trace["files"]})),
            "details": "; ".join(filter(None, (notes_for(thread, traces), UNVERIFIED_COPY if (conversation, thread) in doubtful else ""))),
            "traces": traces,
            "sources": [f"replychain-manager / {store} · leftover index entries" for store in stores],
        }
        if label is not None:
            row[PROFILE] = label
        rows.append(row)
    return rows


def trace_files(rows: Iterable[Row]) -> list[tuple[str, str]]:
    """List the database files, with their folders, that the index entries of the rows came from."""
    return [(trace["folder"], name) for row in rows for trace in row["traces"] for name in trace["files"]]
