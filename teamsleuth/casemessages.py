"""Brings the messages and tables of a case saved by an earlier version up to date with how messages are read now."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from teamsleuth import attribution, notifications
from teamsleuth.aliases import Row, Rows
from teamsleuth.idb import UNVERIFIED, stitched
from teamsleuth.meetings import RECORDING_PREVIEW
from teamsleuth.profiles import PROFILE
from teamsleuth.reactions import FOLLOW_CATEGORY, FOLLOW_KEY, reaction_text
from teamsleuth.teams import CALL_CATEGORIES, Directory, MESSAGE_CATEGORIES, PREVIEW, QUOTE_LIMIT, SHARED_FILES, SHARED_MEDIA, SUMMARY_LIMIT, describe_system_message, extract_conversations, extract_follows, last_call, mark_threads, shared_file_fields, shared_media_rows, title_map, with_folded
from teamsleuth.util import fmt_ts, html_to_text, shorten

from teamsleuth.casebase import every_copy, source_parts

if TYPE_CHECKING:
    from teamsleuth.teamsbase import TeamsCase

MESSAGE_ENTRIES = (("Message", "time"), ("Message edited", "edited"), ("Message deleted", "deleted"))
OLD_CALL_TEXT = re.compile(r"^Call \S+ after \d+(\.\d+)?s\b")
CONVERSATION_PEOPLE = ("title", "members", "member_source", "hidden", "deleted")
TITLE_QUOTES = (("messages", "conversation_title"), ("reactions", "conversation"), ("markers", "conversation"), ("activity", "thread"), ("cards", "conversation"), ("meetings", "conversation"), ("search_history", "name"))
TITLED_SUMMARIES = ("Conversation created", "Search history")


def mark_old_threads(case: TeamsCase) -> None:
    """Mark the thread structure of messages that an earlier version did not mark."""
    rows = [row for row in every_copy(case.messages) if "saved" not in row]
    if not rows:
        return

    def kind(item: Any) -> tuple[bool, bool]:
        """Tell whether a record is unverified, and whether it is stitched together."""
        return item.state == UNVERIFIED, item.state == UNVERIFIED and stitched(item)

    for label, records, _ in source_parts(case):
        mine = [row for row in rows if label is None or row.get(PROFILE) == label]
        for group in {kind(row["rec"]) for row in mine}:
            mark_threads([row for row in mine if kind(row["rec"]) == group], [record for record in records if kind(record) == group])


def separate_follows(case: TeamsCase) -> dict[str, str]:
    """Move follow marks out of the reactions into the activity table; give where each row went."""
    for row in every_copy(case.messages):
        if "emotions" in row:
            row["reaction_text"] = reaction_text(row["emotions"])
    if all(row.get("reaction") != FOLLOW_KEY for row in case.reactions):
        return {}
    homes: dict[tuple[int, Any], Row] = {}
    for label, _, directory in source_parts(case):
        titles = title_map([row for row in case.conversations if label is None or row.get(PROFILE) == label])
        for row in extract_follows([row for row in case.messages if label is None or row.get(PROFILE) == label], directory, titles):
            for copy in with_folded([row]):
                if label is not None:
                    copy[PROFILE] = label
                homes[(id(copy["rec"]), copy["time"])] = row

    def home_of(row: Row) -> Row | None:
        """Find the activity row a follow mark became."""
        return next((homes[key] for copy in with_folded([row]) if (key := (id(copy["rec"]), copy["time"])) in homes), None)

    before = case.reactions
    going = {id(row): home for row in before if row.get("reaction") == FOLLOW_KEY and (home := home_of(row))}
    case.reactions = [row for row in before if id(row) not in going]
    added = list({id(home): home for home in going.values()}.values())
    places = {id(row): f"activity:{number}" for number, row in enumerate(added, len(case.activity))}
    places.update({id(row): f"reactions:{number}" for number, row in enumerate(case.reactions)})
    case.activity = [*case.activity, *added]
    for entry in case.timeline:
        if entry["category"] == "Reaction" and entry["summary"].startswith(f"{FOLLOW_KEY} to “"):
            home = homes.get((id(entry.get("rec")), entry["time"]))
            if home:
                entry.update(category=f"Activity: {FOLLOW_CATEGORY}", summary=f"{home['kind']} {home['subtype']}".strip())
    return {
        f"reactions:{number}": new
        for number, row in enumerate(before)
        if (new := places[id(going.get(id(row), row))]) != f"reactions:{number}"
    }


def credit_old_copies(case: TeamsCase) -> None:
    """Show the original author on copies in saved and mentions threads that an earlier version credited to the owner."""
    directories = {label: directory for label, _, directory in source_parts(case)}
    messages: dict[tuple[int, Any], tuple[Any, ...]] = {}
    entries: dict[tuple[int, str, str], tuple[Any, ...]] = {}
    for row in every_copy(case.messages):
        if row["conversation_id"] not in notifications.COPY_THREADS or "stored_creator" in row:
            continue
        old = (row["from_name"], row["body"])
        notifications.credit_copy(row, directories.get(row.get(PROFILE) if case.accounts else None) or case.directory or Directory())
        if (row["from_name"], row["body"]) != old:
            change: Any = (*old, row["from_name"], row["body"])
            messages[(id(row["rec"]), row["time"])] = change
            for category, name in MESSAGE_ENTRIES:
                if row[name]:
                    entries[(id(row["rec"]), category, fmt_ts(row[name]))] = change
    if not messages:
        return
    reactions: dict[tuple[int, str], str] = {}
    for row in with_folded(case.reactions):
        change = messages.get((id(row["rec"]), row["message_time"]))
        if change:
            before = f"{row['reaction']} to “{row['message']}” by {row['message_from']}"
            row["message_from"] = change[2] if row["message_from"] == change[0] else row["message_from"]
            row["message"] = shorten(change[3], QUOTE_LIMIT) if row["message"] == shorten(change[1], QUOTE_LIMIT) else row["message"]
            reactions[(id(row["rec"]), shorten(before, SUMMARY_LIMIT))] = shorten(f"{row['reaction']} to “{row['message']}” by {row['message_from']}", SUMMARY_LIMIT)
    for rows, name in ((case.files, "who"), (case.meetings, "actor")):
        for row in with_folded(rows):
            change = messages.get((id(row.get("rec")), row.get("time")))
            if change and row.get(name) == change[0]:
                row[name] = change[2]
    for row in with_folded(case.timeline):
        change = entries.get((id(row.get("rec")), row["category"], row["time"]))
        if change:
            old_from, old_body, new_from, new_body = change
            row["actor"] = new_from if row["actor"] == old_from else row["actor"]
            row["summary"] = shorten(new_body, SUMMARY_LIMIT) if row["summary"] == shorten(old_body, SUMMARY_LIMIT) else row["summary"]
        elif row["category"] == "Reaction":
            row["summary"] = reactions.get((id(row.get("rec")), row["summary"]), row["summary"])


def credit_old_calls(case: TeamsCase) -> None:
    """Show the caller as the sender of call log messages that an earlier version credited to the owner."""
    stale = list({id(row): row for row in every_copy(case.messages) if row["conversation_id"] == notifications.CALL_THREAD and "stored_creator" not in row}.values())
    if not stale:
        return
    parts = {label: directory for label, _, directory in source_parts(case)}

    def directory_of(row: Row) -> Directory:
        """Give the directory of the account a row belongs to."""
        return parts.get(row.get(PROFILE) if case.accounts else None) or case.directory or Directory()

    changes: dict[tuple[int, str, str, str], tuple[Any, str, Row]] = {}
    for row in stale:
        before = (row["from_name"], shorten(row["body"], SUMMARY_LIMIT))
        notifications.credit_call(row, directory_of(row))
        for category, renamed, field in zip(MESSAGE_CATEGORIES, CALL_CATEGORIES, ("time", "edited", "deleted")):
            if row[field]:
                changes[(id(row["rec"]), category, fmt_ts(row[field]), before[1])] = (before[0], renamed, row)
    for entry in with_folded(case.timeline):
        found = changes.get((id(entry.get("rec")), entry["category"], entry["time"], entry["summary"]))
        if found:
            sender, renamed, row = found
            actor = {CALL_CATEGORIES[0]: row["from_name"], CALL_CATEGORIES[1]: ""}.get(renamed, entry["actor"])
            entry.update(category=renamed, actor=actor, summary=shorten(row["body"], SUMMARY_LIMIT))
    for row in with_folded(case.conversations):
        last = row["rec"].value.get("lastMessage") if row["id"] == notifications.CALL_THREAD and row.get("rec") is not None and isinstance(row["rec"].value, dict) else None
        if last:
            _, row["last_sender"], text = last_call(last, directory_of(row).label)
            row["last_preview"] = shorten(text, PREVIEW)


def complete_old_deletions(case: TeamsCase) -> None:
    """Add who deleted a message to cases saved before that was read."""
    stale = list({id(row): row for row in every_copy(case.messages) if "deletion_details" not in row}.values())
    if not stale:
        return
    directories = {label: directory for label, _, directory in source_parts(case)}
    actors: dict[tuple[int, str, str], tuple[Any, Any]] = {}
    for row in stale:
        directory = directories.get(row.get(PROFILE) if case.accounts else None) or case.directory or Directory()
        row.update(attribution.deletion_fields(row.get("raw_properties"), directory.label))
        row.update(attribution.email_fields(row.get("raw_properties")))
        if row["deleted"]:
            actors[(id(row["rec"]), fmt_ts(row["deleted"]), shorten(row["body"], SUMMARY_LIMIT))] = (row.get("deleted_by") or row["from_name"], row["deleted_by_name"])
    for row in with_folded(case.timeline):
        if row["category"] == "Message deleted":
            old, new = actors.get((id(row.get("rec")), row["time"], row["summary"]), (None, None))
            if row["actor"] == old:
                row["actor"] = new


def requote(case: TeamsCase, changed: list[tuple[Row, str]]) -> None:
    """Update quotes of messages whose text changed, in the reactions, meetings and timeline."""
    if not changed:
        return
    entries: dict[tuple[int, str, str, str], str] = {}
    quoted: dict[tuple[int, Any, str], str] = {}
    previews: dict[tuple[int, Any, str], str] = {}
    for row, old in changed:
        quoted[(id(row["rec"]), row["time"], shorten(old, QUOTE_LIMIT))] = shorten(row["body"], QUOTE_LIMIT)
        previews[(id(row["rec"]), row["time"], shorten(old, RECORDING_PREVIEW))] = shorten(row["body"], RECORDING_PREVIEW)
        for category, name in MESSAGE_ENTRIES:
            if row[name]:
                entries[(id(row["rec"]), category, fmt_ts(row[name]), shorten(old, SUMMARY_LIMIT))] = shorten(row["body"], SUMMARY_LIMIT)
    reactions: dict[tuple[int, str], str] = {}
    for row in with_folded(case.reactions):
        new = quoted.get((id(row["rec"]), row["message_time"], row["message"]))
        if new is not None:
            before = f"{row['reaction']} to “{row['message']}” by {row['message_from']}"
            row["message"] = new
            reactions[(id(row["rec"]), shorten(before, SUMMARY_LIMIT))] = shorten(f"{row['reaction']} to “{new}” by {row['message_from']}", SUMMARY_LIMIT)
    for row in with_folded(case.meetings):
        if "details" in row:
            row["details"] = previews.get((id(row.get("rec")), row.get("time"), row["details"]), row["details"])
    for row in with_folded(case.timeline):
        if row["category"] == "Reaction":
            row["summary"] = reactions.get((id(row.get("rec")), row["summary"]), row["summary"])
        else:
            row["summary"] = entries.get((id(row.get("rec")), row["category"], row["time"], row["summary"]), row["summary"])


def name_wordless_messages(case: TeamsCase) -> None:
    """Name the kind of messages that have no words, in cases saved before that was done."""
    changed: list[tuple[Row, str]] = []
    for row in {id(row): row for row in every_copy(case.messages)}.values():
        mark = f"[{row.get('type')}]"
        if row.get("type") and not row.get("text") and not row.get("system") and row["body"].endswith(mark):
            changed.append((row, row["body"]))
            row["body"] = row["body"].removesuffix(mark) + attribution.wordless(row)
    requote(case, changed)


def attribute_old_messages(case: TeamsCase) -> None:
    """Add forwarding and attribution details to messages of cases saved before they were read."""
    stale = list({id(row): row for row in every_copy(case.messages) if "forwarded_from" not in row}.values())
    if not stale:
        return
    parts: dict[str | None, tuple[Directory, dict[str, str]]] = {}
    for label, _, directory in source_parts(case):
        parts[label] = directory, title_map([row for row in case.conversations if label is None or row.get(PROFILE) == label])
    changed: list[tuple[Row, str]] = []
    for row in stale:
        directory, titles = parts.get(row.get(PROFILE) if case.accounts else None) or (case.directory or Directory(), {})
        row.update(attribution.fields(row.get("raw_properties"), row.get("content"), directory.label))
        row["forwarded_conversation"] = titles.get(row["forwarded_thread"], "")
        if row["body"] != attribution.plain_body(row):
            continue
        old, row["body"] = row["body"], attribution.shown_body(row)
        if row["body"] != old:
            changed.append((row, old))
    requote(case, changed)
    refresh_previews(case, parts)


def refresh_previews(case: TeamsCase, parts: dict[str | None, tuple[Directory, dict[str, str]]]) -> None:
    """Rewrite the last message previews of conversations the way messages are shown now."""
    for row in with_folded(case.conversations):
        value = getattr(row.get("rec"), "value", None)
        last = value.get("lastMessage") if isinstance(value, dict) else None
        if not isinstance(last, dict):
            continue
        directory, _ = parts.get(row.get(PROFILE) if case.accounts else None) or (case.directory or Directory(), {})
        if row.get("last_preview") == shorten(last.get("preview") or html_to_text(last.get("content")), PREVIEW):
            row["last_preview"] = shorten(attribution.preview(last, directory.label), PREVIEW)


def complete_shared_files(case: TeamsCase) -> None:
    """Add addresses and shared media to the files of cases saved before they were read."""
    owners: dict[tuple[int, Any, str], Any] = {}
    media: Rows = []
    for label, records, directory in source_parts(case):
        mine = [row for row in with_folded(case.files) if label is None or row.get(PROFILE) == label]
        for row in mine:
            if row["origin"] != SHARED_FILES or row["url"]:
                continue
            value = getattr(row.get("rec"), "value", None)
            item = next(
                (entry for entry in (value or {}).get("files") or [] if isinstance(entry, dict) and entry.get("fileName") == row["name"] and fmt_ts(entry.get("modifiedTime")) == row["time"]),
                None,
            )
            if item:
                row.update(shared_file_fields(item, directory))
                owners[(id(row["rec"]), row["time"], shorten(f"{row['name']} — {row['origin']}", SUMMARY_LIMIT))] = row["who"]
        if not any(row["origin"] == SHARED_MEDIA for row in mine):
            added = shared_media_rows(records, directory)
            if label is not None:
                for row in added:
                    row[PROFILE] = label
            media += added
    case.files = [*case.files, *media]
    for row in with_folded(case.timeline):
        if row["category"] == "File activity" and not row["actor"]:
            row["actor"] = owners.get((id(row.get("rec")), row["time"], row["summary"]), "")


def refresh_call_text(case: TeamsCase) -> None:
    """Rewrite the text of call messages the way calls are described now."""
    calls = [row for row in with_folded(case.messages) if row.get("type") == "Event/Call"]
    if not any(OLD_CALL_TEXT.match(row["system"]) for row in calls):
        return
    directories = {label: directory for label, _, directory in source_parts(case)}
    quoted: dict[tuple[int, Any, str], str] = {}
    for row in calls:
        old = row["body"]
        directory = directories.get(row.get(PROFILE) if case.accounts else None) or case.directory or Directory()
        row["system"] = row["body"] = describe_system_message(row["type"], row["content"], directory.label)
        quoted[(id(row["rec"]), row["time"], old)] = row["body"]
    for rows, name, when, limit in ((case.timeline, "summary", "time", SUMMARY_LIMIT), (case.reactions, "message", "message_time", QUOTE_LIMIT)):
        shortened = {(record, time, shorten(old, limit)): shorten(new, limit) for (record, time, old), new in quoted.items()}
        for row in with_folded(rows):
            row[name] = shortened.get((id(row["rec"]), row[when], row[name]), row[name])


def refresh_conversation_people(case: TeamsCase) -> None:
    """Read the people of each conversation again and retitle what that changes."""
    fresh: dict[int, Row] = {}
    for label, records, directory in source_parts(case):
        mine = [row for row in case.messages if label is None or row.get(PROFILE) == label]
        fresh.update({id(row["rec"]): row for row in with_folded(extract_conversations(records, directory, mine))})

    def titles() -> dict[Any, dict[str, str]]:
        """Give the conversation titles of each account."""
        return {label: title_map([row for row in case.conversations if row.get(PROFILE) == label]) for label in {row.get(PROFILE) for row in case.conversations}}

    before = titles()
    for row in with_folded(case.conversations):
        new = fresh.get(id(row["rec"])) if row.get("rec") is not None else None
        if new:
            row.update({name: new[name] for name in CONVERSATION_PEOPLE})
    after = titles()
    retitle(case, {(label, ident): (old, after[label][ident]) for label, found in before.items() for ident, old in found.items() if after[label][ident] != old})


def retitle(case: TeamsCase, renamed: dict[tuple[Any, str], tuple[str, str]]) -> None:
    """Carry conversation title changes into the quotes of the title elsewhere."""
    if not renamed:
        return
    quoted: dict[tuple[int, Any], str] = {}

    def change(row: Row, name: str, key: tuple[Any, Any]) -> None:
        """Set a row's title field to the new title if it holds the old one."""
        old, new = renamed.get(key, (None, None))
        if new is not None and row.get(name) == old:
            row[name] = new
            quoted[(id(row.get("rec")), old)] = new

    for row in with_folded(case.conversations):
        old = renamed.get((row.get(PROFILE), row["id"]))
        if old:
            quoted[(id(row.get("rec")), old[0])] = old[1]
    for table, name in TITLE_QUOTES:
        for row in with_folded(getattr(case, table)):
            value = getattr(row.get("rec"), "value", None)
            ident = row.get("conversation_id") or row.get("thread_id") or (value.get("conversationId") if isinstance(value, dict) else None) or getattr(row.get("rec"), "key_text", None)
            change(row, name, (row.get(PROFILE), ident))
    for row in with_folded(case.timeline):
        old = row.get("conversation")
        new = quoted.get((id(row.get("rec")), old))
        if new is not None:
            row["conversation"] = new
            if row["category"] in TITLED_SUMMARIES:
                row["summary"] = row["summary"].replace(old, new)
