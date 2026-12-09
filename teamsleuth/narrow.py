"""Removes chosen conversations, messages and other items from a case, along with what only repeats them, and saves the narrowed case file."""

from __future__ import annotations

import os
import re
import shutil
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote

from teamsleuth import __appname__, audit, cache, casefile, derive, logs, verify
from teamsleuth.aliases import Cancel, Progress, Row
from teamsleuth.casefile import ROW_TABLES
from teamsleuth.derive import INVENTORY, RAW, SCOPES, TITLES, collections
from teamsleuth.idb import IdbRecord, check_cancel
from teamsleuth.links import row_records
from teamsleuth.profiles import PROFILE
from teamsleuth.reading import PathLike, sha256_file
from teamsleuth.util import dumps, norm_path

if TYPE_CHECKING:
    from teamsleuth.teamsbase import TeamsCase

REMOVED_KEY = "Items removed from this case"
REMOVED_ENTRY = "{stamp} UTC: {summary} removed with {program}. The audit trail records the removal.{left}"
STILL_MENTIONED = " {rows:,} other row(s) and {records:,} raw record(s) in the case still mention removed items."
STAGING_SUFFIX = ".narrowing"
BACKUP_NAME = "{stem} (before items removed {stamp}){suffix}"
DERIVED = ("timeline", "reactions", "notifications", "activity", "links", "files", "meetings", "cards", "markers")
REMOVABLE = tuple(scope for scope in SCOPES if scope != INVENTORY)
WINDOW = 24
FREQUENT = 3
MIN_SHORT = 4
TITLE_FIELDS = ("conversation", "conversation_title", "topic")
MIN_ID = 8
TOKEN_RE = re.compile(r"[0-9A-Za-z:@._-]{%d,}" % MIN_ID)
LEADING_TAGS = re.compile(r"^(?:<[^>]*>)+")
SKIPPED_FIELDS = frozenset({"rec", "more_recs", "folded", "sources", "raw_properties"})
TOKENS = "tokens"
CACHE = "cache_entries"
LOGS = "log_files"
BLOBS = derive.BLOBS
FROM_LOGS = ("log_events", "timeline")
BODY_SCAN_LIMIT = 2 << 20
BODY_KINDS = ("json", "gzip", "html", "xml", "text/plain")
CHECK_EVERY = 500
NOT_PASSED = "The new case file did not pass its checks, so the case file was not changed.\n\n{}"


@dataclass
class Marks:
    conversations: set[tuple[Any, Any]] = field(default_factory=set)
    messages: set[tuple[Any, Any, Any]] = field(default_factory=set)
    windows: dict[str, set[Any]] = field(default_factory=lambda: defaultdict(set))
    shorts: set[tuple[Any, str]] = field(default_factory=set)
    titles: set[Any] = field(default_factory=set)
    tokens: dict[str, set[Any]] = field(default_factory=lambda: defaultdict(set))


@dataclass
class Analysis:
    case: TeamsCase
    lists: dict[str, list[Any]]
    picked: dict[str, set[int]]
    gone: dict[str, set[int]]
    marks: Marks
    refs: dict[int, set[tuple[str, int]]]
    derived: dict[str, set[int]]
    primary: dict[str, set[int]]
    mentioning: set[int]
    cache_hits: set[int] = field(default_factory=set)
    log_hits: set[int] = field(default_factory=set)
    unread: int = 0
    blob_users: dict[str, list[int]] = field(default_factory=dict)


@dataclass
class Narrowing:
    analysis: Analysis
    plan: derive.Plan
    removed: dict[str, set[int]]
    shared: set[int]
    left_rows: dict[str, set[int]]
    left_records: set[int]
    lost_links: int

    def lines(self) -> list[tuple[str, int, int]]:
        """List each table with how many items were picked and how many others go with them."""
        found: list[tuple[str, int, int]] = []
        for scope in REMOVABLE:
            picked, total = len(self.analysis.picked[scope]), len(self.removed[scope])
            if total:
                found.append((TITLES[scope], picked, total - picked))
        return found

    def total(self) -> int:
        """Count the items that go."""
        return sum(len(indices) for indices in self.removed.values())

    def summary(self) -> str:
        """Describe the items that go in words."""
        return ", ".join(f"{picked + also:,} {title.lower()}" for title, picked, also in self.lines())

    def left_count(self) -> tuple[int, int]:
        """Count the rows and raw records that stay but still mention removed items."""
        return sum(len(indices) for indices in self.left_rows.values()), len(self.left_records)


def _flat(text: Any) -> str:
    """Give text with its white space made single spaces."""
    return " ".join(str(text).split())


def _windows_of(text: Any) -> set[str]:
    """Give three short samples of a text, from its start, middle and end."""
    flat = _flat(text or "")
    return {flat[start : start + WINDOW] for start in (0, (len(flat) - WINDOW) // 2, len(flat) - WINDOW)} if len(flat) >= WINDOW else set()


def _picked(lists: dict[str, list[Any]], keys: Iterable[str]) -> dict[str, set[int]]:
    """Sort the picked item keys into their tables."""
    picked: dict[str, set[int]] = {scope: set() for scope in SCOPES}
    for key in keys:
        scope, index = derive.parse_key(key)
        if scope in REMOVABLE and 0 <= index < len(lists[scope]):
            picked[scope].add(index)
    return picked


def _marks(lists: dict[str, list[Any]], gone: dict[str, set[int]]) -> Marks:
    """Collect the identifiers and text samples that mark the removed conversations and messages."""
    marks = Marks()
    conversations = lists["conversations"]
    marks.conversations = {(conversations[index].get(PROFILE), conversations[index]["id"]) for index in gone["conversations"]}
    shared = {row.get("title") for index, row in enumerate(conversations) if index not in gone["conversations"]}
    marks.titles = {title for index in gone["conversations"] if (title := conversations[index].get("title")) and title not in shared}
    for index in gone["messages"]:
        row = lists["messages"][index]
        marks.messages.add((row.get(PROFILE), row["conversation_id"], row["id"]))
        for window in _windows_of(row.get("text")) | _windows_of(row.get("body")):
            marks.windows[window].add(row.get("conversation_title"))
        marks.shorts.update((row.get("conversation_title"), flat) for flat in (_flat(row.get("text") or row.get("body") or ""),) if MIN_SHORT <= len(flat) < WINDOW)
        if len(row["id"]) >= MIN_ID:
            marks.tokens[row["id"]].add(row["conversation_id"])
    return marks


def _grow(lists: dict[str, list[Any]], gone: dict[str, set[int]]) -> None:
    """Add to the removed items every message of a removed conversation and every copy of a removed message."""
    conversations = {(lists["conversations"][index].get(PROFILE), lists["conversations"][index]["id"]) for index in gone["conversations"]}
    for index, row in enumerate(lists["conversations"]):
        if (row.get(PROFILE), row["id"]) in conversations:
            gone["conversations"].add(index)
    for index, row in enumerate(lists["messages"]):
        if (row.get(PROFILE), row["conversation_id"]) in conversations:
            gone["messages"].add(index)
    messages = {(lists["messages"][index].get(PROFILE), lists["messages"][index]["conversation_id"], lists["messages"][index]["id"]) for index in gone["messages"]}
    for index, row in enumerate(lists["messages"]):
        if (row.get(PROFILE), row["conversation_id"], row["id"]) in messages:
            gone["messages"].add(index)


def _repeated(row: Row, windows: Iterable[str], depth: int = 0) -> set[str]:
    """Give the marked text samples that a row repeats."""
    found: set[str] = set()
    for key, value in row.items():
        if key in SKIPPED_FIELDS or not isinstance(value, str) or len(value) < WINDOW:
            continue
        flat = _flat(value)
        found.update(flat[start : start + WINDOW] for start in range(len(flat) - WINDOW + 1) if flat[start : start + WINDOW] in windows)
    if depth < 2:
        for older in row.get("folded", ()):
            if isinstance(older, dict):
                found |= _repeated(older, windows, depth + 1)
    return found


def _counted(lists: dict[str, list[Any]], gone: dict[str, set[int]], marks: Marks) -> defaultdict[str, int]:
    """Count the messages that stay and repeat each marked text sample."""
    counts: defaultdict[str, int] = defaultdict(int)
    for index, row in enumerate(lists["messages"]):
        if index not in gone["messages"]:
            for window in _repeated(row, marks.windows):
                counts[window] += 1
    return counts


def _copies(row: Row, scope: str, marks: Marks, counts: dict[str, int], found: Iterable[str]) -> bool:
    """Tell whether a row is a copy of a removed message, going by the samples it repeats."""
    title = next((row[name] for name in TITLE_FIELDS if row.get(name)), None)
    return any(counts[window] <= FREQUENT and (scope not in DERIVED or title is None or title in marks.windows[window]) for window in found)


def _mentions(row: Row, scope: str, marks: Marks, depth: int = 0) -> bool:
    """Tell whether a row names a removed conversation, message or title."""
    conversation = row.get("conversation_id") or row.get("thread_id")
    if conversation is not None and scope != "messages":
        profile = row.get(PROFILE)
        if scope in DERIVED and (profile, conversation) in marks.conversations:
            return True
        message = row.get("message_id")
        if message and (profile, conversation, str(message)) in marks.messages:
            return True
    if scope in DERIVED and marks.titles and any(row.get(name) in marks.titles for name in TITLE_FIELDS):
        return True
    if marks.shorts and scope in DERIVED and (title := next((row[name] for name in TITLE_FIELDS if row.get(name)), None)):
        if any(isinstance(value, str) and (title, _flat(value)) in marks.shorts for key, value in row.items() if key not in SKIPPED_FIELDS):
            return True
    return depth < 2 and any(_mentions(older, scope, marks, depth + 1) for older in row.get("folded", ()) if isinstance(older, dict))


def _record_mentions(record: IdbRecord, marks: Marks) -> bool:
    """Tell whether a raw record names a removed message."""
    text = dumps(record.value, indent=None) if record.value is not None else ""
    tokens = set(TOKEN_RE.findall(text))
    return any(marks.tokens[message] & tokens for message in tokens & marks.tokens.keys())


class Finder:
    def __init__(self, marks: Marks) -> None:
        """Build the search for the identifiers of the removed conversations and messages."""
        self.conversations = {identifier for _, identifier in marks.conversations}
        self.messages = {message: set(conversations) for message, conversations in marks.tokens.items()}
        found = self.conversations | set(self.messages) | {identifier for conversations in self.messages.values() for identifier in conversations}
        self.pattern: Any = re.compile("|".join(map(re.escape, sorted(found, key=len, reverse=True)))) if found else None

    def __bool__(self) -> bool:
        """Tell whether there is anything to look for."""
        return self.pattern is not None and bool(self.conversations or self.messages)

    def mentions(self, text: str) -> bool:
        """Tell whether text names a removed conversation or message."""
        seen = set(self.pattern.findall(text))
        return bool(seen & self.conversations) or any(self.messages[message] & seen for message in seen & self.messages.keys())


def _body_text(row: Row) -> str:
    """Read the text of a cached web page body."""
    raw = cache.read_body(row, BODY_SCAN_LIMIT)
    body, _ = cache.decode_body(raw, row.get("encoding") or ("gzip" if raw[:2] == b"\x1f\x8b" else ""))
    return unquote(body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else str(body))


def _scan_cache(lists: dict[str, list[Any]], gone: dict[str, set[int]], finder: Finder, progress: Progress | None, cancel: Cancel | None) -> tuple[set[int], int]:
    """Find the web cache entries that name removed items, and count those that could not be read."""
    hits: set[int]
    hits, unread, rows = set(), 0, lists[CACHE]
    for index, row in enumerate(rows):
        if index % CHECK_EVERY == 0:
            check_cancel(cancel)
            if progress:
                progress("Looking in the web cache", index, len(rows))
        if index in gone[CACHE]:
            continue
        if finder.mentions(f"{unquote(str(row.get('url') or ''))} {dumps(row.get('headers') or '', indent=None)} {row.get('key') or ''}"):
            hits.add(index)
        elif any(kind in (row.get("content_type") or "").lower() for kind in BODY_KINDS) and row.get("body"):
            try:
                if finder.mentions(_body_text(row)):
                    hits.add(index)
            except Exception:
                unread += 1
    return hits, unread


def _scan_logs(lists: dict[str, list[Any]], gone: dict[str, set[int]], finder: Finder, progress: Progress | None, cancel: Cancel | None) -> tuple[set[int], int]:
    """Find the log files that name removed items, and count those that could not be read."""
    hits: set[int]
    hits, unread, files = set(), 0, lists[LOGS]
    for index, item in enumerate(files):
        check_cancel(cancel)
        if progress:
            progress("Looking in the log files", index, len(files))
        if index in gone[LOGS]:
            continue
        try:
            for number, line in enumerate(logs.iter_lines(item["path"])):
                if number % CHECK_EVERY == 0:
                    check_cancel(cancel)
                if finder.mentions(line):
                    hits.add(index)
                    break
        except (OSError, ValueError):
            unread += 1
    return hits, unread


def _blob_users(lists: dict[str, list[Any]]) -> defaultdict[str, list[int]]:
    """Give the raw records that use each blob file."""
    users: defaultdict[str, list[int]] = defaultdict(list)
    for record in lists[RAW]:
        for blob in record.blobs:
            users[blob["path"]].append(id(record))
    return users


def analyze(case: TeamsCase, keys: Iterable[str], progress: Progress | None = None, cancel: Cancel | None = None) -> Analysis:
    """Work out what else in a case repeats or names the picked items."""
    lists = collections(case)
    picked = _picked(lists, keys)
    gone = {scope: set(indices) for scope, indices in picked.items()}
    _grow(lists, gone)
    marks = _marks(lists, gone)
    refs: defaultdict[int, set[tuple[str, int]]] = defaultdict(set)
    for scope in (name for name in ROW_TABLES if name != TOKENS):
        for index, row in enumerate(lists[scope]):
            for record in row_records(row):
                refs[id(record)].add((scope, index))
    derived: dict[str, set[int]]
    primary: dict[str, set[int]]
    derived, primary = {}, {}
    counts = _counted(lists, gone, marks)
    for number, scope in enumerate(ROW_TABLES):
        check_cancel(cancel)
        if progress:
            progress("Looking for what repeats the removed items", number, len(ROW_TABLES))
        found: set[int] = set()
        for index, row in enumerate(lists[scope]):
            if index in gone[scope]:
                continue
            if _mentions(row, scope, marks) or (marks.windows and (words := _repeated(row, marks.windows)) and _copies(row, scope, marks, counts, words)):
                found.add(index)
        if found:
            (derived if scope in DERIVED else primary)[scope] = found
    mentioning: set[int] = set()
    if marks.tokens:
        for index, record in enumerate(lists[RAW]):
            if index % CHECK_EVERY == 0:
                check_cancel(cancel)
                if progress:
                    progress("Looking in the raw records", index, len(lists[RAW]))
            if index not in gone[RAW] and _record_mentions(record, marks):
                mentioning.add(index)
    cache_hits: set[int]
    log_hits: set[int]
    cache_hits, log_hits, unread = set(), set(), 0
    finder = Finder(marks)
    if finder:
        (cache_hits, first), (log_hits, second) = _scan_cache(lists, gone, finder, progress, cancel), _scan_logs(lists, gone, finder, progress, cancel)
        unread = first + second
    return Analysis(case, lists, picked, gone, marks, refs, derived, primary, mentioning, cache_hits, log_hits, unread, _blob_users(lists))


def decide(analysis: Analysis, with_repeats: bool = True, with_records: bool = True, with_cache: bool = True, with_logs: bool = False) -> Narrowing:
    """Decide what goes with the picked items, given which kinds of repeats to include."""
    lists = analysis.lists
    removed = {scope: set(indices) for scope, indices in analysis.gone.items()}
    if with_repeats:
        for scope, indices in analysis.derived.items():
            removed[scope] |= indices
    removed[CACHE] |= analysis.cache_hits if with_cache else set()
    removed[LOGS] |= analysis.log_hits if with_logs else set()
    gone_logs = {lists[LOGS][index].get("path") for index in removed[LOGS]} - {None}
    if gone_logs:
        for scope in FROM_LOGS:
            removed[scope] |= {index for index, row in enumerate(lists[scope]) if row.get("path") in gone_logs}
    shared: set[int]
    dropped, shared = set(removed[RAW]), set()
    of_tokens = {id(record) for index in removed[TOKENS] for record in row_records(lists[TOKENS][index])}
    for index, record in enumerate(lists[RAW]):
        if index in dropped:
            continue
        holders = analysis.refs.get(id(record), set())
        kept = {holder for holder in holders if holder[1] not in removed[holder[0]]}
        if holders - kept and not kept:
            dropped.add(index)
        elif holders - kept:
            shared.add(index)
        elif id(record) in of_tokens and not kept:
            dropped.add(index)
        elif with_records and index in analysis.mentioning and not kept:
            dropped.add(index)
    removed[RAW] = dropped
    dead = {id(lists[RAW][index]) for index in dropped}
    removed[TOKENS] |= {index for index, row in enumerate(lists[TOKENS]) if (records := row_records(row)) and all(id(record) in dead for record in records)}
    removed[BLOBS] |= {index for index, blob in enumerate(lists[BLOBS]) if (users := analysis.blob_users.get(blob["path"])) and all(user in dead for user in users)}
    left_rows = {scope: indices - removed[scope] for scope, indices in {**analysis.primary, **({} if with_repeats else analysis.derived)}.items() if indices - removed[scope]}
    for scope, hits in ((CACHE, analysis.cache_hits), (LOGS, analysis.log_hits)):
        if hits - removed[scope]:
            left_rows[scope] = hits - removed[scope]
    left_records = {index for index in analysis.mentioning if index not in dropped}
    lost = sum(1 for scope in ROW_TABLES for index, row in enumerate(lists[scope]) if index not in removed[scope] and any(id(record) in dead for record in row_records(row)))
    drop = {scope: removed[scope] if scope != INVENTORY else set() for scope in SCOPES}
    return Narrowing(analysis, derive.Plan(analysis.picked, drop, dead), removed, shared, left_rows, left_records, lost)


def apply(case: TeamsCase, narrowing: Narrowing, tag_data: dict[str, Any] | None) -> tuple[TeamsCase, dict[str, Any]]:
    """Build the narrowed case, noting the removal in its info."""
    derived, tags = derive.apply(case, narrowing.plan, tag_data)
    derived.meta = dict(case.meta or {})
    derived.searches = list(case.searches or [])
    rows, records = narrowing.left_count()
    left = STILL_MENTIONED.format(rows=rows, records=records) if rows or records else ""
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    entry = REMOVED_ENTRY.format(stamp=stamp, summary=narrowing.summary(), program=__appname__, left=left)
    derived.info = {**derived.info, REMOVED_KEY: " ".join(filter(None, [(case.info or {}).get(REMOVED_KEY, ""), entry]))}
    return derived, tags


def backup_path(path: PathLike) -> str:
    """Give an unused path for a copy of the case file as it was."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    path = Path(path)
    found, number = path.with_name(BACKUP_NAME.format(stem=path.stem, stamp=stamp, suffix=path.suffix)), 1
    while found.exists():
        number += 1
        found = path.with_name(BACKUP_NAME.format(stem=path.stem, stamp=f"{stamp} {number}", suffix=path.suffix))
    return norm_path(found)


def save(path: str, derived: TeamsCase, tags: dict[str, Any], narrowing: Narrowing, drop_embedded: bool, keep_copy: bool, progress: Progress | None = None, cancel: Cancel | None = None) -> str:
    """Save the narrowed case over the case file, after checking it, and give the path of the kept copy, if any."""
    staging = path + STAGING_SUFFIX
    copy = backup_path(path) if keep_copy else ""
    try:
        casefile.save_case(
            staging, derived, derived.meta, (), progress, cancel, tags, derived.searches, derived.compressed,
            previous=path, embed_from=[], carry_wanted=(lambda _name: False) if drop_embedded else None,
        )
        before = casefile.read_meta(path).get(casefile.DIGEST_KEY, "(none recorded)")
        kept = "no copy of the case file as it was is kept"
        if copy:
            shutil.copy2(path, copy)
            kept = f"the case file as it was is kept as {copy} (SHA-256 {sha256_file(copy)}) and still holds the removed items"
        rows, records = narrowing.left_count()
        detail = (
            f"{narrowing.summary()} removed; {kept}; embedded source files {'removed' if drop_embedded else 'kept, and they hold the removed items'}; "
            f"{rows:,} other row(s) and {records:,} raw record(s) still mention removed items; parsed contents checksum before: {before}; "
            f"{audit.CHECKSUM_AFTER}{casefile.read_meta(staging)[casefile.DIGEST_KEY]}"
        )
        audit.append(staging, [audit.entry(audit.ITEMS_REMOVED, detail)])
        report = verify.run(staging, progress, cancel)
        if not report.passed:
            raise RuntimeError(NOT_PASSED.format(report.text()))
        check_cancel(cancel)
        os.replace(staging, path)
    except BaseException:
        for leftover in (staging, copy):
            if leftover:
                Path(leftover).unlink(missing_ok=True)
        raise
    return copy
