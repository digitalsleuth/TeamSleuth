"""Brings a case saved by an earlier version up to date when it is opened."""

from __future__ import annotations

from collections.abc import Collection
from typing import TYPE_CHECKING

from teamsleuth import cache, checked, credentials, downloads, firefox, log, logevents, tokens, visits, whiteboard
from teamsleuth.aliases import Cancel, Progress
from teamsleuth.casemessages import attribute_old_messages, complete_old_deletions, complete_shared_files, credit_old_calls, credit_old_copies, mark_old_threads, name_wordless_messages, refresh_call_text, refresh_conversation_people, separate_follows
from teamsleuth.casetables import WORKSPACE_TABLES, add_missing_state_rows, add_missing_tenant_users, build_user_profiles, correct_log_times, move_notifications, move_tags, rebuild_tables, repair_times

if TYPE_CHECKING:
    from teamsleuth.teamsbase import TeamsCase

LATER_TABLES = ("search_history", "cards", "app_state", "meetings", "links", *WORKSPACE_TABLES)
MISSING_NOT_COLLECTED_KEY = "Missing threads"
MISSING_NOT_COLLECTED = "Not collected. This case was saved before index leftovers were read, and a case file does not hold them. Parse the source folders again to list them."
TAG_LAYOUTS = ("notifications", "follows")
ROW_LAYOUT = TAG_LAYOUTS[-1]


def upgrade(case: TeamsCase, saved_tables: Collection[str], tag_layout: str = "", progress: Progress | None = None, cancel: Cancel | None = None) -> None:
    """Add what a case saved by an earlier version lacks, using the tables it did save."""
    for message in case.messages:
        message.setdefault("has_attachment", bool(message.get("files")))
    for row in case.cache_entries:
        if "loaded_by" not in row:
            cache.name_code_entry(row)
    refresh_call_text(case)
    name_wordless_messages(case)
    unsplit = "notifications" not in saved_tables
    if unsplit:
        credit_old_copies(case)
    if case.conversations and (unsplit or "member_source" not in case.conversations[0]):
        refresh_conversation_people(case)
    attribute_old_messages(case)
    complete_old_deletions(case)
    credit_old_calls(case)
    outdated = bool(case.meetings) and "call_length" not in case.meetings[0]
    missing = [name for name in LATER_TABLES if name not in saved_tables or (name == "meetings" and outdated)]
    if missing:
        rebuild_tables(case, missing)
    if "user_profiles" not in saved_tables:
        build_user_profiles(case)
    add_missing_state_rows(case)
    add_missing_tenant_users(case)
    if "links" not in saved_tables:
        complete_shared_files(case)
    if "downloads" not in saved_tables:
        case.info[downloads.INFO_KEY] = downloads.NOT_COLLECTED
    if "app_visits" not in saved_tables:
        case.info[visits.INFO_KEY] = visits.NOT_COLLECTED
    if "log_events" not in saved_tables:
        case.info[logevents.INFO_KEY] = logevents.NOT_COLLECTED
    if "whiteboards" not in saved_tables:
        case.info[whiteboard.INFO_KEY] = whiteboard.NOT_COLLECTED
    if "missing_threads" not in saved_tables:
        case.info[MISSING_NOT_COLLECTED_KEY] = MISSING_NOT_COLLECTED
    case.info.setdefault(checked.CHECKSUM_KEY, checked.NOT_CHECKED)
    if firefox.INFO_KEY in case.info:
        case.info[firefox.INFO_KEY] = firefox.INFO_NOTE
    if any(name not in case.info for name in (credentials.INFO_KEY, credentials.KEY_INFO_KEY)):
        credentials.flag(case.dumps)
        for name, text in credentials.notes(case).items():
            case.info.setdefault(name, text)
    if "tokens" not in saved_tables:
        tokens.fill(case)
    tokens.refresh(case)
    if unsplit:
        moved = move_notifications(case)
        if tag_layout not in TAG_LAYOUTS:
            tagged = {*(case.tags or {}).get("items", {}), *(case.tags or {}).get("notes", {})}
            if tagged & moved.keys():
                log.info("This case was saved before notifications had their own table: %s tagged or noted items moved to new rows", f"{len(tagged & moved.keys()):,}")
            case.tags = move_tags(case.tags, moved)
    repair_times(case)
    correct_log_times(case, progress, cancel)
    mark_old_threads(case)
    moved = separate_follows(case)
    if moved and tag_layout != ROW_LAYOUT:
        case.tags = move_tags(case.tags, moved)
