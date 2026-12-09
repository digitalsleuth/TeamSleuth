"""Repairs and rebuilds the tables of a case: log times, notifications, app state, tenant users and profiles."""

from __future__ import annotations

from functools import partial
from pathlib import Path
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any
import json
import re
import sqlite3
import zlib

from teamsleuth import log, logevents, logs, notifications, profiles, sources, userprofile
from teamsleuth.aliases import Cancel, Progress, Row
from teamsleuth.appdata import STATE_SOURCES
from teamsleuth.idb import TOMBSTONE, UNVERIFIED, check_cancel
from teamsleuth.links import row_records
from teamsleuth.profiles import PROFILE
from teamsleuth.teams import SPECIAL_THREADS, TABLE_ORDER, TENANT_USERS, extract_app_tables, extract_links, extract_meetings, extract_messages, extract_notifications, extract_people, extract_user_profiles, extract_workspace, log_event_entry, notification_entry, store_key, teams_records, title_map, with_folded
from teamsleuth.util import NO_TIME, fmt_ts, ts_key

from teamsleuth.casebase import source_parts
from teamsleuth.casemessages import MESSAGE_ENTRIES

if TYPE_CHECKING:
    from teamsleuth.teamsbase import TeamsCase

WORKSPACE_TABLES = ("sync_history", "contacts", "team_tags", "tabs", "loop_texts")
MOVED_TABLES = ("conversations", "messages", "activity", "timeline")
OLD_FEED_CATEGORY = "Feed"
OLD_FEED_TIMELINE = "Activity: Feed"
BARE_SECONDS = re.compile(r"^\d{9,10}(\.\d+)?$")
ARRIVAL_DETAIL = "message arrival time "
RAW_SCOPE = "raw"


def reread_log(saved: sources.CaseSources | None, entry: Row, with_events: bool) -> tuple[Row, dict[tuple[Any, Any], Any]] | None:
    """Read a log file again; None if it is gone or has changed since it was parsed."""
    key = sources.key_of(entry["path"])
    try:
        path = saved.extract(key) if saved and key in saved.files else entry["path"]
        summary = logs.log_summary(path)
        if (summary["size"], summary["lines"]) != (entry["size"], entry["lines"]):
            return None
        moments = {(number, message): moment for number, moment, _, _, message in logevents.events_in(path)} if with_events else {}
    except (OSError, sqlite3.Error, zlib.error):
        return None
    return summary, moments


def correct_log_times(case: TeamsCase, progress: Progress | None = None, cancel: Cancel | None = None) -> None:
    """Correct the log times of a case that an earlier version saved with the UTC offset applied."""
    stale = [] if case.info.get(logs.TIMES_KEY) else [entry for entry in case.log_files if entry["first"] or entry["last"]]
    if not stale:
        return
    events: dict[str, list[Row]] = {}
    for row in case.log_events:
        events.setdefault(sources.key_of(row["path"]), []).append(row)
    timeline = {(sources.key_of(row["path"]), row["sources"][0]): row for row in case.timeline if row["category"].startswith("Log: ")}
    saved = sources.CaseSources(case.meta["path"]) if (case.meta or {}).get("path") else None
    done = []
    try:
        for number, entry in enumerate(stale, 1):
            check_cancel(cancel)
            if progress:
                progress("Correcting log times", number, len(stale))
            key = sources.key_of(entry["path"])
            mine = events.get(key, [])
            found: Any = reread_log(saved, entry, bool(mine))
            done.append(bool(found) and all((row["line"], row["message"]) in found[1] for row in mine))
            if not done[-1]:
                log.warning("The log %s could not be read again, so the times the case holds for it are still late", entry["path"])
                continue
            summary, moments = found
            entry.update(first=summary["first"], last=summary["last"])
            for row in mine:
                shown = timeline.get((key, log_event_entry(row)["sources"][0]))
                moment = moments[(row["line"], row["message"])]
                row.update(time=moment, _time=logevents.sort_time(moment))
                if shown:
                    fresh = log_event_entry(row)
                    shown.update(time=fresh["time"], _time=fresh["_time"])
    finally:
        if saved:
            saved.close()
    case.info[logs.TIMES_KEY] = logs.TIME_NOTE + logs.OLD_CASE_NOTE + (logs.CORRECTED_NOTE if any(done) else "") + ("" if all(done) else logs.UNCORRECTED_NOTE)


def repair_times(case: TeamsCase) -> None:
    """Repair stored times that an earlier version left blank or as bare seconds."""
    for row in with_folded(case.conversations):
        if row["last_message"] in NO_TIME:
            row["last_message"] = ""
    for row in (*with_folded(case.notifications), *with_folded(case.timeline)):
        if BARE_SECONDS.match(row["time"]):
            moment = float(row["time"]) * 1000
            row.update(time=fmt_ts(moment), _time=ts_key(moment))
            if "details" in row:
                row["details"] = "; ".join(part for part in row["details"].split("; ") if not part.startswith(ARRIVAL_DETAIL))


def move_tags(data: dict[str, Any] | None, moved: dict[str, str]) -> Any:
    """Move tags and notes to the rows' new places."""
    if not data:
        return data
    items: dict[str, list[Any]] = {}
    notes: dict[str, str] = {}
    for key, names in data.get("items", {}).items():
        new = moved.get(key, key)
        items[new] = list(dict.fromkeys([*items.get(new, []), *names]))
    for key, text in (data.get("notes") or {}).items():
        new = moved.get(key, key)
        notes[new] = f"{notes[new]}\n\n{text}" if new in notes else text
    return {**data, "items": items, **({"notes": notes} if notes else {})}


def move_notifications(case: TeamsCase) -> dict[str, str]:
    """Rebuild the notifications from the feed; give where each moved row went."""
    before = {name: list(getattr(case, name)) for name in MOVED_TABLES}
    records: Any
    built: list[Row] = []
    for label, records, directory in source_parts(case):
        mine = [row for row in before["messages"] if row["conversation_id"] == notifications.THREAD and (label is None or row.get(PROFILE) == label)]
        rows = extract_notifications(records, mine, directory, title_map([row for row in case.conversations if label is None or row.get(PROFILE) == label]))
        if label is not None:
            for row in with_folded(rows):
                row[PROFILE] = label
        built += rows
    key, newest_first = TABLE_ORDER["notifications"]
    case.notifications = sorted(built, key=key, reverse=newest_first)

    gone_conversations = {id(row["rec"]) for row in before["conversations"] if row["id"] == notifications.THREAD}
    gone_messages = {
        (id(row["rec"]), category, fmt_ts(row[name])): row
        for row in before["messages"]
        if row["conversation_id"] == notifications.THREAD
        for category, name in MESSAGE_ENTRIES
        if row[name]
    }
    gone_feed = {id(row["rec"]): row for row in before["activity"] if row["category"] == OLD_FEED_CATEGORY}

    def stale(entry: Row) -> bool:
        """Tell whether a timeline entry belongs to the old notification layout."""
        if entry["category"] == OLD_FEED_TIMELINE:
            return True
        if entry["conversation"] != SPECIAL_THREADS[notifications.THREAD]:
            return False
        return (id(entry["rec"]), entry["category"], entry["time"]) in gone_messages or (entry["category"] == "Conversation created" and id(entry["rec"]) in gone_conversations)

    added = {id(row): notification_entry(row) for row in case.notifications if row["time"]}
    case.conversations = [row for row in case.conversations if row["id"] != notifications.THREAD]
    case.messages = [row for row in case.messages if row["conversation_id"] != notifications.THREAD]
    case.activity = [row for row in case.activity if row["category"] != OLD_FEED_CATEGORY]
    case.timeline = sorted([*(row for row in before["timeline"] if not stale(row)), *added.values()], key=TABLE_ORDER["timeline"][0])

    positions = {name: {id(row): number for number, row in enumerate(getattr(case, name))} for name in (*MOVED_TABLES, "notifications")}
    records = {id(record): number for number, record in enumerate(record for dump in case.dumps for record in dump.records)}
    holders: dict[int, list[Row]] = {}
    for row in case.notifications:
        for record in row_records(row):
            holders.setdefault(id(record), []).append(row)

    def notification_of(row: Row) -> Row | None:
        """Find the notification a moved row went into."""
        found = holders.get(id(row.get("rec")), [])
        if "conversation_id" in row:
            found = [item for item in found if item["notice_id"] == row["id"]]
        found = [item for item in found if item.get(PROFILE) == row.get(PROFILE)]
        return next((item for item in found if item["state"] == row.get("state")), found[0] if found else None)

    def new_home(scope: str, row: Row) -> str | None:
        """Give the new place of a moved row."""
        target = None
        if scope in ("messages", "activity"):
            target = notification_of(row)
        elif scope == "timeline":
            source = gone_feed.get(id(row["rec"])) if row["category"] == OLD_FEED_TIMELINE else gone_messages.get((id(row["rec"]), row["category"], row["time"]))
            target = notification_of(source) if source else None
            if target is not None and id(target) in added:
                return f"timeline:{positions['timeline'][id(added[id(target)])]}"
        if target is not None:
            return f"notifications:{positions['notifications'][id(target)]}"
        return f"{RAW_SCOPE}:{records[id(row['rec'])]}" if id(row.get("rec")) in records else None

    moved: dict[str, str] = {}
    for scope in MOVED_TABLES:
        for number, row in enumerate(before[scope]):
            now = positions[scope].get(id(row))
            home = new_home(scope, row) if now is None else f"{scope}:{now}"
            if home and home != f"{scope}:{number}":
                moved[f"{scope}:{number}"] = home
    return moved


def add_missing_state_rows(case: TeamsCase) -> None:
    """Add app state rows that an earlier version did not build."""
    shown = {store_key(row["rec"]) for row in with_folded(case.app_state) if row.get("rec")}
    absent = {
        store_key(record)
        for record in teams_records(case.dumps)
        if store_key(record) in STATE_SOURCES and record.state not in (TOMBSTONE, UNVERIFIED) and isinstance(record.value, dict)
    } - shown
    if not absent:
        return
    for label, records, directory in source_parts(case):
        titles = title_map([row for row in case.conversations if label is None or row.get(PROFILE) == label])
        added = extract_app_tables([record for record in records if store_key(record) in absent], directory, titles)["app_state"]
        if label is not None:
            for row in with_folded(added):
                row[PROFILE] = label
        case.app_state = [*case.app_state, *added]


def add_missing_tenant_users(case: TeamsCase) -> None:
    """Add tenant user records that an earlier version did not take into the People table."""
    for row in case.people:
        row.setdefault("tenant_admin", "")
    held = {id(record) for row in case.people for record in (row.get("rec"), *row.get("more_recs", ()))}
    wanted = {
        id(record)
        for record in teams_records(case.dumps)
        if store_key(record) == TENANT_USERS and id(record) not in held and record.state not in (TOMBSTONE, UNVERIFIED) and isinstance(record.value, dict)
    }
    if not wanted:
        return
    for label, records, _ in source_parts(case):
        mine = {row["object_id"].lower(): row for row in case.people if row["object_id"] and (label is None or row.get(PROFILE) == label)}
        for found in extract_people([record for record in records if id(record) in wanted]):
            existing = mine.get(str(found["object_id"]).lower())
            if existing is None:
                case.people.append(found if label is None else {**found, PROFILE: label})
                continue
            existing["more_recs"] = [*existing.get("more_recs", ()), found["rec"], *found.get("more_recs", ())]
            existing["sources"] = list(dict.fromkeys([*existing["sources"], *found["sources"]]))
            existing.update({name: found[name] for name in ("name", "email", "upn", "mri", "kind", "tenant_admin") if found[name] and not existing.get(name)})


def rebuild_tables(case: TeamsCase, names: Iterable[str]) -> None:
    """Rebuild the named tables from the case's records."""
    rebuilt: dict[str, list[Row]] = {name: [] for name in names}
    for label, records, directory in source_parts(case):
        titles = title_map([row for row in case.conversations if label is None or row.get(PROFILE) == label])
        built = extract_app_tables(records, directory, titles)
        if not set(names).isdisjoint(WORKSPACE_TABLES):
            built.update(extract_workspace(records, directory, titles, [row for row in case.messages if label is None or row.get(PROFILE) == label]))
        if "meetings" in names:
            mine = [row for row in case.messages if label is None or row.get(PROFILE) == label]
            if not any(row["conversation_id"] == notifications.THREAD for row in mine):
                mine += [row for row in extract_messages(records, directory) if row["conversation_id"] == notifications.THREAD]
            built["meetings"] = extract_meetings(records, mine, directory, titles)
        if "links" in names:
            mine = [row for row in case.messages if label is None or row.get(PROFILE) == label]
            sound = [row for row in mine if row["state"] != UNVERIFIED]
            built["links"] = [
                *extract_links([record for record in records if record.state != UNVERIFIED], sound, directory, titles),
                *extract_links([record for record in records if record.state == UNVERIFIED], [row for row in mine if row["state"] == UNVERIFIED], directory, titles, sound),
            ]
        for name in names:
            if label is not None:
                for row in with_folded(built[name]):
                    row[PROFILE] = label
            rebuilt[name] += built[name]
    for name, rows in rebuilt.items():
        key, newest_first = TABLE_ORDER[name]
        setattr(case, name, sorted(rows, key=key, reverse=newest_first))


def embedded_settings(case: TeamsCase, saved: sources.CaseSources | None, label: str | None, absent: list[str], name: str) -> Any:
    """Read a settings file embedded in the case; note it in absent if it cannot be read."""
    for item in case.artifacts:
        if item.kind != "json" or Path(item.path).name != name or (label is not None and profiles.label_for(case, item.path) != label):
            continue
        key = sources.key_of(item.path)
        try:
            if saved and key in saved.files:
                return json.loads(Path(saved.extract(key)).read_text(encoding="utf-8-sig", errors="replace"))
        except (OSError, ValueError, sqlite3.Error, zlib.error) as failure:
            log.warning("The embedded copy of %s could not be read: %s", item.path, failure)
        absent.append(name)
    return None


def build_user_profiles(case: TeamsCase) -> None:
    """Build the user profiles table of a case."""
    saved = sources.CaseSources(case.meta["path"]) if (case.meta or {}).get("path") else None
    rows: list[Row] = []
    try:
        for label, records, directory in source_parts(case):
            paths = set(case.accounts[label]["dumps"]) if label is not None else {dump.path for dump in case.dumps}
            absent: list[str] = []
            built = extract_user_profiles(
                [record for record in records if record.state != UNVERIFIED],
                [dump for dump in case.dumps if dump.path in paths],
                partial(embedded_settings, case, saved, label, absent),
                case.root,
                directory.me,
                [row for row in case.messages if (label is None or row.get(PROFILE) == label) and row["state"] != UNVERIFIED],
            )
            for row in built:
                if absent:
                    row["note"] = "; ".join(filter(None, [row["note"], userprofile.NO_SETTINGS]))
                if label is not None:
                    row[PROFILE] = label
            rows += built
    finally:
        if saved:
            saved.close()
    case.user_profiles = sorted(rows, key=TABLE_ORDER["user_profiles"][0])
