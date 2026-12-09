"""Reads messages and conversations from records, and keeps the directory of the names of people."""

import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

from teamsleuth import attribution, meetings, notifications, roster
from teamsleuth.aliases import Row, Rows
from teamsleuth.idb import CURRENT, DELETED, HISTORICAL, RECOVERED, TOMBSTONE, UNVERIFIED, IdbRecord
from teamsleuth.reactions import reaction_text
from teamsleuth.util import clean_name, fmt_ts, html_to_text, loads_loose, shorten, ts_key, xml_value, xml_values
from teamsleuth.teamsbase import MESSAGE_SOURCE_LABELS, MESSAGE_STORES, MRI_ORG_RE, NOT_SET, PREVIEW, SPECIAL_THREADS, SYSTEM_TYPES, TEMPORARY_COPY, TEMPORARY_ID, TENANT_USERS, UUID_RE, _json, _live, _row, _sources, db_parts, mark_threads, merge_rows, pick, store_key

CHANNEL_KIND = "Team / channel"
TEAM_TITLE = "{team} (team name)"


def conversation_kind(conversation_id: str, props: dict[str, Any] | None = None) -> str:
    """Name the kind of a conversation from its ID and properties."""
    if conversation_id in SPECIAL_THREADS:
        return SPECIAL_THREADS[conversation_id]
    thread_type = (props or {}).get("threadType") or ""
    if conversation_id.startswith("19:meeting_") or thread_type == "meeting":
        return "Meeting chat"
    if "@unq.gbl.spaces" in conversation_id:
        return "1:1 chat"
    if conversation_id.endswith("@thread.tacv2") or thread_type in ("topic", "space"):
        return CHANNEL_KIND
    if conversation_id.endswith("@thread.v2") or conversation_id.endswith("@thread.skype"):
        return "Group chat"
    return thread_type.title() or "Other"


def _system_fields(content: str | None) -> dict[str, Any]:
    """Read the initiator, targets, value and time out of a system message's content."""
    data = loads_loose(content) if (content or "").lstrip().startswith("{") else None
    if isinstance(data, dict):
        members = [item.get("id", "") for item in data.get("members") or [] if isinstance(item, dict)]
        return {
            "initiator": data.get("initiator") or data.get("userId") or "",
            "targets": members or [data.get("target") or ""],
            "value": data.get("value") or data.get("operation") or "",
            "event_time": data.get("eventtime"),
        }
    return {
        "initiator": xml_value(content, "initiator"),
        "targets": xml_values(content, "target"),
        "value": xml_value(content, "value"),
        "event_time": xml_value(content, "eventtime"),
    }


def describe_system_message(message_type: str, content: str | None, label: Callable[[str], str]) -> str:
    """Describe a system or call message in words."""
    kind = message_type.split("/", 1)[-1] if message_type else ""
    fields = _system_fields(content)
    who = label(fields["initiator"]) if fields["initiator"] else ""
    targets = ", ".join(label(item) for item in fields["targets"] if item)
    if message_type.startswith("ThreadActivity/"):
        if kind.startswith("Topic") and fields["value"]:
            return f"{who + ' ' if who else ''}changed the {kind.replace('Updated', '').replace('Update', '')} to “{fields['value']}”"
        text = re.sub(r"(?<!^)(?=[A-Z])", " ", kind).lower().capitalize()
        text += f": {targets}" if targets else ""
        text += f" ({fields['value']})" if fields["value"] and not targets else ""
        return f"{text} — by {who}" if who else text
    if message_type == "Event/Call":
        length, people = meetings.call_people(content, lambda identity, body: label(identity or xml_value(body, "name")))  # type: ignore[arg-type]
        text = meetings.call_title(content) + (f", duration {length}" if length else "")  # type: ignore[arg-type]
        return f"{text} — {'; '.join(people)}" if people else text
    return ""


def _decode_emotions(properties: dict[str, Any]) -> list[Any]:
    """Read the reactions stored with a message."""
    emotions = _json(pick(properties, "emotions"))
    return emotions if isinstance(emotions, list) else []


@dataclass
class Directory:
    names: dict[str, str] = field(default_factory=dict)
    emails: dict[str, str] = field(default_factory=dict)
    me: str = ""

    def learn(self, ident: Any, name: str = "", email: str = "") -> None:
        """Remember the name and e-mail of a person under every form of their ID."""
        for key in self.keys_for(ident):
            if name and (key not in self.names or len(name) > len(self.names[key])):
                self.names[key] = name
            if email and key not in self.emails:
                self.emails[key] = email

    @staticmethod
    def keys_for(ident: Any) -> list[str]:
        """Give the forms of an ID the directory is keyed by."""
        if not ident:
            return []
        ident = str(ident).lower()
        found = set(UUID_RE.findall(ident))
        return [ident, *(found - {ident})] if len(found) == 1 else [ident]

    def name(self, ident: Any) -> str:
        """Give the name remembered for an ID, or an empty text."""
        for key in self.keys_for(ident):
            if key in self.names:
                return self.names[key]
        return ""

    def label(self, ident: Any) -> str:
        """Give the name remembered for an ID, or the ID itself."""
        resolved = self.name(ident)
        return resolved or str(ident or "")


def _is_pinned(properties: dict[str, Any], raw: dict[str, Any]) -> bool:
    """Tell whether a message is pinned."""
    stored = pick(properties, "pinned")
    if isinstance(stored, str):
        stored = loads_loose(stored) or stored
    if isinstance(stored, dict):
        stored = stored.get("pinnedTime")
    return any(value not in NOT_SET for value in (stored, pick(raw, "pinnedTime")))


def normalise_message(raw: dict[str, Any], conversation_id: str, label: Callable[[str], str]) -> Row:
    """Turn a stored message into a table row's fields."""
    properties: Any = raw.get("properties") if isinstance(raw.get("properties"), dict) else {}
    message_type = pick(raw, "messageType", "messagetype") or ""
    content = pick(raw, "content") or ""
    meeting = loads_loose(pick(properties, "meeting")) or {}
    arrival = pick(raw, "originalArrivalTime", "originalarrivaltime", "composetime", "composeTime")
    files = _json(pick(properties, "files"))
    links = _json(pick(properties, "links"))
    mentions = _json(pick(properties, "mentions"))
    sender = pick(raw, "creator", "fromUserId", "from") or ""
    return {
        "time": fmt_ts(arrival),
        "_time": ts_key(arrival),
        "conversation_id": pick(raw, "conversationId") or conversation_id,
        "id": str(pick(raw, "id") or ""),
        "client_id": str(pick(raw, "clientMessageId", "clientmessageid") or ""),
        "parent_id": str(pick(raw, "parentMessageId") or ""),
        "version": str(pick(raw, "version") or ""),
        "from_mri": sender.rsplit("/", 1)[-1],
        "from_display": clean_name(pick(raw, "imDisplayName", "imdisplayname", "fromDisplayNameInToken") or ""),
        "type": message_type,
        "subject": pick(properties, "subject") or pick(meeting, "meetingtitle") or "",
        "title": pick(properties, "title") or "",
        "content": content,
        "text": html_to_text(content) if not message_type.startswith(SYSTEM_TYPES) else "",
        "system": describe_system_message(message_type, content, label) if message_type.startswith(SYSTEM_TYPES) else "",
        "edited": fmt_ts(pick(properties, "edittime")),
        "deleted": fmt_ts(pick(properties, "deletetime")),
        "deleted_by": pick(properties, "deletedBy") or "",
        "importance": pick(properties, "importance") or "",
        "files": [item for item in files if isinstance(item, dict)] if isinstance(files, list) else [],
        "links": [item.get("url", "") for item in links if isinstance(item, dict)] if isinstance(links, list) else [],
        "mentions": [item.get("displayName") or item.get("mri") or "" for item in mentions if isinstance(item, dict)] if isinstance(mentions, list) else [],
        "emotions": _decode_emotions(properties),
        "pinned": _is_pinned(properties, raw),
        "from_me": bool(pick(raw, "isSentByCurrentUser")),
        "client_time": fmt_ts(pick(raw, "clientArrivalTime")),
        "call_log": loads_loose(pick(properties, "call-log")) if pick(properties, "call-log") else None,
        "raw_properties": properties,
        **attribution.fields(properties, content, label),
        **attribution.deletion_fields(properties, label),
        **attribution.email_fields(properties),
    }


def iter_messages(record: IdbRecord, label: Callable[[str], str]) -> Iterator[tuple[Row, str]]:
    """Give the messages a record holds, each with a note of where it was stored."""
    value = record.value
    if not isinstance(value, dict):
        return
    manager, store = store_key(record)
    if (manager, store) in MESSAGE_STORES:
        for message in (value.get("messageMap") or {}).values():
            if isinstance(message, dict):
                yield normalise_message(message, value.get("conversationId", ""), label), MESSAGE_SOURCE_LABELS[store]
    elif store == "conversations":
        for name in ("lastMessage", "lastNonTMMessage"):
            if isinstance(value.get(name), dict) and value[name].get("id"):
                yield normalise_message(value[name], value.get("id", ""), label), "conversation list (last message)"
    elif store in ("system-messages-store", "pinnedchannelmessages", "pinned-messages-store"):
        if value.get("id") or value.get("messageType"):
            conversation = record.key[0] if isinstance(record.key, list) else ""
            yield normalise_message(value, conversation, label), store.replace("-", " ")


def build_directory(records: Iterable[IdbRecord], me: str = "") -> Directory:
    """Build the directory of names from the profiles, people and tenant user records."""
    directory = Directory()
    records = [record for record in records if record.state != UNVERIFIED]
    counts: Counter[str]
    counts = Counter(item.lower() for record in records for item in MRI_ORG_RE.findall(record.database))
    directory.me = me or (f"8:orgid:{counts.most_common(1)[0][0]}" if counts else "")
    for record in records:
        value = record.value
        manager, store = store_key(record)
        if not isinstance(value, dict):
            continue
        if store == "profiles" and manager == "profiles":
            email = pick(value, "email", "mail", "$$email") or ""
            directory.learn(pick(value, "mri") or record.key_text, clean_name(pick(value, "displayName") or ""), email)
            directory.learn(pick(value, "objectId"), clean_name(pick(value, "displayName") or ""), email)
        elif store == "people":
            email = (pick(value, "UserPrincipalName") or (value.get("EmailAddresses") or [""])[0]) if value else ""
            directory.learn(pick(value, "MRI", "Id"), clean_name(pick(value, "DisplayName") or ""), email)
            directory.learn(pick(value, "ExternalDirectoryObjectId"), clean_name(pick(value, "DisplayName") or ""), email)
    for record in records:
        if store_key(record) == TENANT_USERS and isinstance(record.value, dict):
            for ident in (record.value.get("mri"), record.value.get("objectId")):
                if not directory.name(ident):
                    directory.learn(ident, clean_name(record.value.get("displayName") or ""), record.value.get("mail") or "")
    return directory


def number_temporary_copies(rows: Rows) -> None:
    """Give a temporary copy of a sent message the ID of its numbered copy, when that is clear."""

    def identity(row: Row) -> tuple[Any, ...]:
        """Give what makes two copies the same sent message."""
        return row["conversation_id"], row["client_id"], row["from_mri"], row["content"]

    numbered: defaultdict[tuple[Any, ...], set[str]] = defaultdict(set)
    for row in rows:
        if row["client_id"] and row["id"].isdigit():
            numbered[identity(row)].add(row["id"])
    found: Any
    for row in rows:
        if row["id"] == TEMPORARY_ID and len(found := numbered.get(identity(row), ())) == 1:
            (row["id"],) = found
            row["temporary"] = True
            row["sources"] = [f"{source} · {TEMPORARY_COPY}" for source in row["sources"]]


def extract_messages(records: list[IdbRecord], directory: Directory) -> Rows:
    """Build the messages table from records."""
    rows: Rows = []
    for record in records:
        if record.state == TOMBSTONE:
            continue
        for message, origin in iter_messages(record, directory.label):
            message.update(
                state=record.state,
                rec=record,
                sources=_sources(record, origin),
                locale=db_parts(record.database)[1],
                from_name=message["from_display"] or directory.name(message["from_mri"]) or message["from_mri"],
                files_text=", ".join(item.get("fileName") or item.get("title") or "" for item in message["files"]),
                has_attachment=bool(message["files"]),
                body=attribution.shown_body(message),
                reaction_text=reaction_text(message["emotions"]),
                version_note="",
            )
            if message["conversation_id"] in notifications.COPY_THREADS:
                notifications.credit_copy(message, directory)
            elif message["conversation_id"] == notifications.CALL_THREAD:
                notifications.credit_call(message, directory)
            rows.append(message)
    number_temporary_copies(rows)
    rows = merge_rows(
        rows,
        lambda row: (row["conversation_id"], row["id"], row["text"] or row["system"], row["edited"], row["deleted"]),
    )
    mark_threads(rows, records)
    attribution.complete_copies(rows)
    index: defaultdict[tuple[Any, Any], Rows] = defaultdict(list)
    for row in rows:
        index[(row["conversation_id"], row["id"])].append(row)
    for group in index.values():
        if len(group) > 1:
            for row in group:
                row["version_note"] = f"{len(group)} versions"
        for row in group:
            if row["state"] in (HISTORICAL, DELETED, RECOVERED) and not any(other is not row and other["state"] == CURRENT for other in group):
                row["version_note"] = (row["version_note"] + "; " if row["version_note"] else "") + "no current copy"
    rows.sort(key=lambda row: (row["_time"], row["conversation_id"], row["id"]))
    return rows


def last_call(message: dict[str, Any], label: Callable[[str], str]) -> tuple[str, str, str]:
    """Describe the call a conversation's last message records."""
    properties = message.get("properties") if isinstance(message.get("properties"), dict) else {}
    return notifications.call_record(loads_loose(pick(properties, "call-log")) if pick(properties, "call-log") else None, label)


def extract_conversations(records: Iterable[IdbRecord], directory: Directory, messages: Rows) -> Rows:
    """Build the conversations table from records and messages."""
    folders: defaultdict[Any, list[str]] = defaultdict(list)
    for record in _live(records, "conversation-folder-manager", "folders"):
        if record.state == CURRENT and not record.value.get("isDeleted"):
            for item in record.value.get("conversations") or []:
                folders[item.get("id")].append(record.value.get("name") or record.value.get("folderType") or "")
    chats: defaultdict[str, Rows] = defaultdict(list)
    subjects: dict[str, str] = {}
    counts: defaultdict[str, set[str]] = defaultdict(set)
    for message in messages:
        counts[message["conversation_id"]].add(message["id"])
        chats[message["conversation_id"]].append(message)
        if message["subject"]:
            subjects.setdefault(message["conversation_id"], message["subject"])
    conversations = list(_live(records, "conversation-manager", "conversations"))
    topics = {
        record.value.get("id") or record.key_text: topic
        for record in sorted(conversations, key=lambda record: record.state == CURRENT)
        if (topic := (record.value.get("threadProperties") or {}).get("topic"))
    }
    rows: Rows = []
    for record in conversations:
        value = record.value
        conversation_id = value.get("id") or record.key_text
        if conversation_id == notifications.THREAD:
            continue
        props = value.get("threadProperties") or {}
        properties = value.get("properties") or {}
        last = value.get("lastMessage") or {}
        direct_ids = UUID_RE.findall(conversation_id) if "@unq.gbl.spaces" in conversation_id else None
        member_source, people = roster.members_of(value, direct_ids, chats.get(conversation_id, []), directory)
        kind = conversation_kind(conversation_id, props)
        if kind == CHANNEL_KIND:
            team = props.get("spaceThreadTopic")
            fallback = topics.get(conversation_id) or (TEAM_TITLE.format(team=team) if team else "")
        else:
            fallback = subjects.get(conversation_id)
        title = (
            SPECIAL_THREADS.get(conversation_id)
            or props.get("topic")
            or fallback
            or roster.title_from(member_source, people, directory.me, directory.name(directory.me))
        )
        horizon = str(properties.get("consumptionhorizon") or "").split(";")[0]
        last_time = value.get("lastMessageTimeUtc")
        last_sender, last_preview = clean_name(last.get("imdisplayname") or ""), attribution.preview(last, directory.label)
        if conversation_id == notifications.CALL_THREAD and last:
            _, last_sender, last_preview = last_call(last, directory.label)
        rows.append(
            _row(
                record,
                id=conversation_id,
                kind=kind,
                title=title or conversation_id,
                members=roster.column_text(member_source, people, roster.member_total(value)),
                member_source=member_source,
                created=fmt_ts(props.get("createdat")),
                last_message=fmt_ts(last_time),
                last_preview=shorten(last_preview, PREVIEW),
                last_sender=last_sender,
                messages=len(counts.get(conversation_id, ())),
                last_read=fmt_ts(horizon) if horizon.isdigit() else "",
                unread=bool(horizon.isdigit() and last_time and float(horizon) < float(last_time)),
                hidden=roster.stored_flag(props.get("hidden")),
                deleted=roster.stored_flag(properties.get("isDeleted")),
                folders=", ".join(sorted(set(folders.get(conversation_id, [])))),
                role=(value.get("memberProperties") or {}).get("role", ""),
                version=value.get("version") or value.get("detailsVersion") or 0,
                locale=db_parts(record.database)[1],
            )
        )
    rows = merge_rows(rows, lambda row: (row["id"], row["state"], row["version"], row["last_message"]))
    rows.sort(key=lambda row: row["last_message"], reverse=True)
    return rows
