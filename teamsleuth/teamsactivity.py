"""Builds the activity tables: follows, calls, notifications, meetings, reactions, read markers, events and app data."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

from teamsleuth import appdata, fluid, meetings, notifications, profiles, workspace
from teamsleuth.aliases import Row, Rows
from teamsleuth.idb import CURRENT, RECOVERED, IdbRecord
from teamsleuth.reactions import FOLLOW_CATEGORY, follow_entries, follow_kind, reaction_entries
from teamsleuth.util import fmt_ts, parse_time, shorten, ts_key
from teamsleuth.teamsbase import QUOTE_LIMIT, _live, _row, _sources, merge_rows, store_key, with_folded
from teamsleuth.teamsmessages import conversation_kind

if TYPE_CHECKING:
    from teamsleuth.teamsmessages import Directory

Titles = dict[str, str]


def extract_follows(messages: Rows, directory: Directory, titles: Titles) -> Rows:
    """Build rows for the follow and unfollow marks people put on messages."""
    rows: Rows = []
    for message in with_folded(messages):
        for emotion in follow_entries(message["emotions"]):
            for user in emotion.get("users") or []:
                kind, subtype = follow_kind(user)
                rows.append(
                    {
                        "state": message["state"],
                        "rec": message["rec"],
                        "sources": message["sources"],
                        "time": fmt_ts(user.get("time")),
                        "_time": ts_key(user.get("time")),
                        "category": FOLLOW_CATEGORY,
                        "kind": kind,
                        "subtype": subtype,
                        "thread": titles.get(message["conversation_id"]) or message["conversation_id"],
                        "thread_id": message["conversation_id"],
                        "message_id": message["id"],
                        "read": "",
                        "actor": directory.label(user.get("mri")),
                    }
                )
    return merge_rows(rows, lambda row: (row["time"], row["kind"], row["subtype"], row["actor"], row["thread_id"], row["message_id"]))


def extract_activity(records: Iterable[IdbRecord], messages: Rows, directory: Directory, titles: Titles) -> Rows:
    """Build the activity table from mentions, saved messages, drafts and follows."""
    rows: list[tuple[str, Any, str, Any, IdbRecord]] = []
    for store, label in (("mentions-metadata-items", "Mention"), ("saved-metadata-items", "Saved message"), ("drafts-metadata-items", "Draft")):
        for record in _live(records, "messaging-slice-manager", store):
            rows.append((label, record.value.get("conversationType") or "", "", record.value, record))
    result: Rows = []
    for category, kind, subtype, value, record in rows:
        thread = value.get("sourceThreadId") or ""
        result.append(
            _row(
                record,
                time=fmt_ts(value.get("timestamp")),
                _time=ts_key(value.get("timestamp")),
                category=category,
                kind=kind,
                subtype=subtype,
                thread=titles.get(thread) or thread,
                thread_id=thread,
                message_id=value.get("sourceMessageId") or "",
                read=bool(value.get("isRead")),
                actor=directory.label(value.get("fromUserId") or value.get("actorId") or ""),
            )
        )
    result = merge_rows(result, lambda row: (row["category"], row["time"], row["kind"], row["message_id"], row["state"]))
    result += extract_follows(messages, directory, titles)
    result.sort(key=lambda row: row["_time"], reverse=True)
    return result


def extract_calls(records: Iterable[IdbRecord], messages: Rows, directory: Directory) -> Rows:
    """Build the calls table from call history and call log messages."""
    entries: list[tuple[Any, IdbRecord, str]] = []
    for record in _live(records, "call-history-manager", "call-history"):
        entries.append((record.value, record, "Call history"))
    for message in messages:
        if message["call_log"]:
            entries.append((message["call_log"], message["rec"], f"Call log message ({message['type']})"))
    rows: Rows = []
    for value, record, origin in entries:
        start, connect, end = value.get("startTime"), value.get("connectTime"), value.get("endTime")
        started: Any
        answered: Any
        started, answered, ended = parse_time(start), parse_time(connect), parse_time(end)
        seconds = round((ended - (answered or started)).total_seconds()) if ended and (answered or started) else ""
        rows.append(
            _row(
                record,
                start=fmt_ts(start),
                _time=ts_key(start),
                connect=fmt_ts(connect),
                end=fmt_ts(end),
                seconds=seconds,
                direction=str(value.get("callDirection") or "").title(),
                call_type=value.get("callType") or "",
                call_state=str(value.get("callState") or "").title(),
                caller=notifications.call_party(value, "originatorParticipant", "originator", directory.label)[1],
                callee=notifications.call_party(value, "targetParticipant", "target", directory.label)[1],
                call_id=value.get("callId") or "",
                origin=origin,
            )
        )
    rows = merge_rows(rows, lambda row: (row["call_id"], row["start"], row["state"]))
    rows.sort(key=lambda row: row["_time"], reverse=True)
    return rows


def _notification_row(state: str, record: IdbRecord, sources: Iterable[str], when: Any, fields: dict[str, Any], titles: Titles) -> Row:
    """Start a notification row."""
    row: Row = {"state": state, "rec": record, "sources": list(sources), "time": fmt_ts(when), "_time": ts_key(when), **notifications.blank(fields)}
    row["conversation"] = titles.get(row["conversation_id"]) or row["topic"] or row["conversation_id"]
    return row


def _read_status(row: Row, entries: list[IdbRecord], own: str) -> None:
    """Set a notification's read status from its stored feed entries and its own copy."""
    if not entries:
        row["details"] = meetings.joined(row["details"], "no activity feed entry")
        row["read"] = own
        return
    chosen = next((entry for entry in entries if entry.state == CURRENT), ([entry for entry in entries if entry.state != RECOVERED] or entries)[-1])
    row["read"] = notifications.read_word(chosen.value.get("isRead"))
    others = {(entry.state, notifications.read_word(entry.value.get("isRead"))) for entry in entries if entry is not chosen}
    row["details"] = meetings.joined(
        row["details"],
        *sorted(f"another stored feed entry ({state}) says {notifications.READ_NAMES[word]}" for state, word in others if word and word != row["read"]),
        f"the notification’s own copy says {notifications.READ_NAMES[own]}" if own and own != row["read"] else "",
    )
    row["more_recs"] = [entry for entry in entries if entry is not row["rec"]]


def extract_notifications(records: Iterable[IdbRecord], notices: Rows, directory: Directory, titles: Titles) -> Rows:
    """Build the notifications table from notification messages and activity feed entries."""
    feeds: defaultdict[str, list[IdbRecord]] = defaultdict(list)
    for record in _live(records, *notifications.FEED_STORE):
        feeds[notifications.number(record.value.get("messageId"))].append(record)
    copies = list(with_folded(notices))
    detailed = {message["id"] for message in copies if notifications.activity_of(message)}
    rows: Rows = []
    bare: Rows = []
    for message in copies:
        activity = notifications.activity_of(message)
        if not activity and message["id"] in detailed:
            bare.append(message)
            continue
        fields = notifications.notice_fields(activity, directory) if activity else {"kind": notifications.NO_DETAILS}
        when = activity.get("activityTimestamp") or next((entry.value.get("timestamp") for entry in feeds.get(message["id"], ())), None)
        row = _notification_row(message["state"], message["rec"], message["sources"], when or message["time"] or None, {**fields, "notice_id": message["id"]}, titles)
        if message["_time"] and abs(row["_time"] - message["_time"]) > notifications.ARRIVAL_GAP_SECONDS:
            row["details"] = meetings.joined(row["details"], f"message arrival time {message['time']} UTC")
        _read_status(row, feeds.get(message["id"], []), notifications.read_word(message["raw_properties"].get("isread")))
        rows.append(row)
    rows = merge_rows(rows, lambda row: tuple(str(row[name]) for name in ("notice_id", "kind", "what", "time", "actor", "preview", "count", "conversation_id", "message_id", "state")))
    for message in bare:
        target = next(row for row in rows if row["notice_id"] == message["id"])
        extra = _notification_row(message["state"], message["rec"], message["sources"], message["time"] or None, {"kind": notifications.NO_DETAILS, "notice_id": message["id"]}, titles)
        target["folded"] = [*target.get("folded", []), extra]
        target["sources"] = list(dict.fromkeys(target["sources"] + extra["sources"]))
    known = {message["id"] for message in copies}
    alone: Rows = []
    for ident, entries in feeds.items():
        for entry in entries if ident not in known else ():
            row = _notification_row(entry.state, entry, _sources(entry), entry.value.get("timestamp"), notifications.feed_fields(entry.value), titles)
            row.update(read=notifications.read_word(entry.value.get("isRead")), details="activity feed entry only; no notification message is stored")
            alone.append(row)
    rows += merge_rows(alone, lambda row: tuple(str(row[name]) for name in ("notice_id", "kind", "what", "time", "read", "state")))
    rows.sort(key=lambda row: row["_time"], reverse=True)
    return rows


def _meeting_row(state: str, record: IdbRecord, sources: Iterable[str], when: Any, fields: dict[str, Any], titles: Titles) -> Row:
    """Start a meeting row."""
    row: Row = {"state": state, "rec": record, "sources": list(sources), "time": fmt_ts(when), "_time": ts_key(when), **meetings.blank(fields)}
    row["conversation"] = titles.get(row["conversation_id"]) or row["conversation_id"]
    return row


def extract_meetings(records: Iterable[IdbRecord], messages: Rows, directory: Directory, titles: Titles) -> Rows:
    """Build the meetings table from meeting messages, meeting chats, shared artifacts and feed notices."""
    rows: Rows = []
    for message in with_folded(messages):
        fields = meetings.message_fields(message, directory.label)
        if fields:
            ids = {"conversation_id": message["conversation_id"], "message_id": message["id"]}
            if not fields.get("actor") and message["from_mri"] != message["conversation_id"]:
                fields["actor"] = message["from_name"]
            row = _meeting_row(message["state"], message["rec"], message["sources"], None, {**fields, **ids}, titles)
            row.update(time=message["time"], _time=message["_time"])
            if profiles.PROFILE in message:
                row[profiles.PROFILE] = message[profiles.PROFILE]
            rows.append(row)
    for record in _live(records, "conversation-manager", "conversations"):
        conversation_id = record.value.get("id") or record.key_text
        props = record.value.get("threadProperties") or {}
        if props.get("meeting") or props.get("meetingContent") or conversation_kind(conversation_id, props) == "Meeting chat":
            fields = {**meetings.chat_fields(record.value, directory.label), "conversation_id": conversation_id}
            rows.append(_meeting_row(record.state, record, _sources(record), props.get("createdat"), fields, titles))
    for record in _live(records, "artifacts-manager", "artifacts-manager"):
        for added, fields in meetings.shared_fields(record.value, directory.label):
            rows.append(_meeting_row(record.state, record, _sources(record), added, fields, titles))
    rows = merge_rows(
        rows,
        lambda row: (row.get(profiles.PROFILE), *(str(row[name]) for name in ("kind", "conversation_id", "message_id", "time", "subject", "start", "end", "call_length", "participants", "details", "url", "call_id", "cancelled", "state"))),
    )
    notices = {(row["message_id"], row["kind"]): row for row in rows if row["kind"].startswith(meetings.NOTICE_PREFIX)}
    unmatched: Rows = []
    for record in _live(records, "activity-manager", "feed-items"):
        value = record.value
        if not meetings.is_notice(value.get("activitySubtype")):
            continue
        status = f"activity feed entry ({record.state}): {'read' if value.get('isRead') else 'unread'}"
        fields = {"kind": meetings.notice_kind(value.get("activitySubtype")), "conversation_id": value.get("sourceThreadId") or "", "message_id": str(value.get("messageId") or ""), "details": status}
        row = _meeting_row(record.state, record, _sources(record), value.get("timestamp"), fields, titles)
        target = notices.get((row["message_id"], row["kind"]))
        if target is None:
            unmatched.append(row)
            continue
        target["folded"] = [*target.get("folded", []), row]
        target["sources"] = list(dict.fromkeys(target["sources"] + row["sources"]))
        if status not in target["details"]:
            target["details"] = meetings.joined(target["details"], status)
    rows += merge_rows(unmatched, lambda row: (row["kind"], row["message_id"], row["time"], row["details"], row["state"]))
    rows.sort(key=lambda row: row["_time"], reverse=True)
    return rows


def extract_reactions(messages: Rows, directory: Directory, titles: Titles) -> Rows:
    """Build the reactions table from the reactions stored with messages."""
    rows: Rows = []
    for message in with_folded(messages):
        for emotion in reaction_entries(message["emotions"]):
            for user in emotion.get("users") or []:
                rows.append(
                    {
                        "state": message["state"],
                        "rec": message["rec"],
                        "sources": message["sources"],
                        "time": fmt_ts(user.get("time")),
                        "_time": ts_key(user.get("time")),
                        "reaction": emotion.get("key") or "",
                        "user": directory.label(user.get("mri")),
                        "message_from": message["from_name"],
                        "message_time": message["time"],
                        "message": shorten(message["body"], QUOTE_LIMIT),
                        "conversation": titles.get(message["conversation_id"]) or message["conversation_id"],
                    }
                )
    rows = merge_rows(rows, lambda row: (row["time"], row["reaction"], row["user"], row["message_time"], row["message_from"]))
    rows.sort(key=lambda row: row["_time"], reverse=True)
    return rows


def extract_markers(records: Iterable[IdbRecord], titles: Titles) -> Rows:
    """Build the read markers table from the consumption horizon history."""
    rows: Rows = []
    for record in _live(records, "consumption-horizon-manager", "consumption-horizon-history"):
        conversation = record.value.get("conversationId") or record.key_text
        for item in record.value.get("historyRecords") or []:
            before, after = item.get("beforeUpdate") or {}, item.get("afterUpdate") or {}
            rows.append(
                _row(
                    record,
                    time=fmt_ts(item.get("timestamp")),
                    _time=ts_key(item.get("timestamp")),
                    conversation=titles.get(conversation) or conversation,
                    read_before=before.get("isRead"),
                    read_after=after.get("isRead"),
                    horizon_before=fmt_ts(before.get("consumptionHorizon")),
                    horizon_after=fmt_ts(after.get("consumptionHorizon")),
                    source=item.get("updateSource") or "",
                    last_message=fmt_ts(item.get("lastMessageId")),
                    from_self=bool(item.get("lastMessageFromSelf")),
                )
            )
    rows = merge_rows(rows, lambda row: (row["time"], row["conversation"], row["horizon_after"], row["state"]))
    rows.sort(key=lambda row: row["_time"], reverse=True)
    return rows


def extract_events(records: Iterable[IdbRecord]) -> Rows:
    """Build the events table from the stored log events."""
    rows: Rows = []
    for record in _live(records, None, "LogEvents"):
        value = record.value
        rows.append(
            _row(
                record,
                time=fmt_ts(value.get("timestamp")),
                _time=ts_key(value.get("timestamp")),
                kind=value.get("type") or "",
                message=value.get("message") or "",
                build=value.get("buildVersion") or "",
            )
        )
    rows = merge_rows(rows, lambda row: (row["time"], row["kind"], row["message"], row["state"]))
    rows.sort(key=lambda row: row["_time"], reverse=True)
    return rows


def _app_rows(records: Iterable[tuple[IdbRecord, dict[str, Any]]], key_of: Callable[[Row], Any], newest_first: str = "_time") -> Rows:
    """Build rows from records and their fields, merged and sorted, newest first."""
    rows = merge_rows([_row(record, **fields) for record, fields in records], key_of)
    rows.sort(key=lambda row: row[newest_first], reverse=True)
    return rows


def extract_app_tables(records: Iterable[IdbRecord], directory: Directory, titles: Titles) -> dict[str, Rows]:
    """Build the search history, adaptive cards and app state tables."""

    def label(ident: str) -> str:
        """Give a conversation's title or a person's name."""
        return titles.get(ident) or directory.name(ident)

    searches = _app_rows(
        ((record, appdata.search_fields(record.store, record.value, label)) for record in _live(records, "search-history-manager", "searchhistory", appdata.SUGGESTION_STORE)),
        lambda row: (row["time"], row["kind"], row["name"], row["detail"], row["position"], row["target"], row["state"]),
    )
    cards = _app_rows(
        ((record, appdata.card_fields(record.key_text, record.value, label)) for record in _live(records, "adaptive-cards-v2-manager", "adaptive-cards-v2")),
        lambda row: (row["key"], row["last_used"], row["text"], row["state"]),
    )
    state = _app_rows(
        ((record, appdata.STATE_SOURCES[store_key(record)](record.key_text, record.value, label)) for record in _live(records) if store_key(record) in appdata.STATE_SOURCES),
        lambda row: (row["time"], row["kind"], row["name"], row["summary"], row["state"]),
    )
    return {"search_history": searches, "cards": cards, "app_state": state}


def document_references(records: Iterable[IdbRecord]) -> tuple[list[IdbRecord], list[IdbRecord], list[IdbRecord]]:
    """Give the conversation, tab and reply chain records that can refer to documents."""
    return (
        list(_live(records, "conversation-manager", "conversations")),
        list(_live(records, "tabs-adaptor-manager", "tabs-adaptor")),
        list(_live(records, "replychain-manager")),
    )


def extract_workspace(records: list[IdbRecord], directory: Directory, titles: Titles, messages: Rows) -> dict[str, Rows]:
    """Build the sync history, contacts, tags, tabs and Loop text tables."""
    cached = workspace.cached_times(with_folded(messages))
    syncs = _app_rows(
        ((record, fields) for record in _live(records, "syncstate-manager", "syncstates") if (fields := workspace.sync_fields(record.value, titles, cached))),
        lambda row: (row["conversation_id"], row["last_sync"], row["written"], row["horizon"], row["prunings"], row["window_start"], row["window_end"], row["state"]),
    )
    contacts = _app_rows(
        ((record, workspace.contact_fields(record.key_text, record.value)) for record in _live(records, "capiv3-contacts-manager", "capiv3-contacts")),
        lambda row: (row["contact_id"], row["name"], row["emails"], row["phones"], row["other"], row["modified"], row["state"]),
    )
    tags = merge_rows(
        [_row(record, **fields) for record in _live(records, "people-targeting-manager", "people-targeting-tag-cards-store") if (fields := workspace.tag_fields(record.value, directory.name, titles))],
        lambda row: (row["tag_id"], row["conversation_id"], row["name"], row["member_ids"], row["state"]),
    )
    tags.sort(key=lambda row: row["name"].lower())
    tabs = _app_rows(
        ((record, fields) for record in _live(records, "tabs-adaptor-manager", "tabs-adaptor") for fields in workspace.tab_rows(record.value, titles)),
        lambda row: (row["conversation_id"], row["tab_id"], row["name"], row["url"], row["state"]),
    )
    loops = _app_rows(
        fluid.text_fields(records, document_references(records), titles),
        lambda row: (row["document_id"], row["channel"], row["text"], row["removed"], row["note"], row["edited"], row["state"]),
    )
    return {"sync_history": syncs, "contacts": contacts, "team_tags": tags, "tabs": tabs, "loop_texts": loops}
