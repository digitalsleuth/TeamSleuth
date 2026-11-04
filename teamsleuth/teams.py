import base64
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from teamsleuth.files import read_json
from teamsleuth.idb import CURRENT, DELETED, HISTORICAL, TOMBSTONE
from teamsleuth.logs import log_summary
from teamsleuth.util import (
    fmt_ts,
    html_to_text,
    loads_loose,
    norm_path,
    parse_time,
    shorten,
    ts_key,
    xml_attr,
    xml_value,
    xml_values,
)

MANAGER_RE = re.compile(r"^Teams:(?P<manager>[^:]+):react-web-client:(?P<rest>.+)$")
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
MRI_ORG_RE = re.compile(r"8:orgid:([0-9a-f-]{36})", re.I)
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
MESSAGE_SOURCE_LABELS = {
    "replychains": "reply chains",
    "replychains-2": "reply chains",
    "drafts": "drafts",
    "mentions": "mentions",
    "saved": "saved",
}
SYSTEM_TYPES = ("ThreadActivity/", "Event/", "Control/", "Notification")
LOCALE_RE = re.compile(r"^[a-z]{2}(-[a-z]{2,4})?$", re.I)
PREVIEW = 160


@dataclass
class TeamsCase:
    root: str = ""
    artifacts: list = field(default_factory=list)
    dumps: list = field(default_factory=list)
    info: dict = field(default_factory=dict)
    conversations: list = field(default_factory=list)
    messages: list = field(default_factory=list)
    people: list = field(default_factory=list)
    calendar: list = field(default_factory=list)
    files: list = field(default_factory=list)
    activity: list = field(default_factory=list)
    calls: list = field(default_factory=list)
    reactions: list = field(default_factory=list)
    markers: list = field(default_factory=list)
    events: list = field(default_factory=list)
    cache_entries: list = field(default_factory=list)
    timeline: list = field(default_factory=list)
    log_files: list = field(default_factory=list)
    directory: object = None
    meta: dict = field(default_factory=dict)
    tags: dict = field(default_factory=dict)
    searches: list = field(default_factory=list)
    compressed: bool = False


def pick(mapping, *names):
    if not isinstance(mapping, dict):
        return None
    for name in names:
        value = mapping.get(name)
        if value not in (None, ""):
            return value
    return None


def db_parts(database):
    match = MANAGER_RE.match(database or "")
    if not match:
        return "", ""
    rest = match.group("rest")
    locale = rest.rsplit(":", 1)[-1]
    return match.group("manager"), locale if LOCALE_RE.match(locale) else ""


def store_key(record):
    return db_parts(record.database)[0], record.store


def clean_name(name):
    return (name or "").split("@", 1)[0].strip() or (name or "")


def _json(value):
    parsed = loads_loose(value) if isinstance(value, str) else value
    return parsed if parsed is not None else []


def conversation_kind(conversation_id, props=None):
    if conversation_id in SPECIAL_THREADS:
        return SPECIAL_THREADS[conversation_id]
    thread_type = (props or {}).get("threadType") or ""
    if conversation_id.startswith("19:meeting_") or thread_type == "meeting":
        return "Meeting chat"
    if "@unq.gbl.spaces" in conversation_id:
        return "1:1 chat"
    if conversation_id.endswith("@thread.tacv2") or thread_type in ("topic", "space"):
        return "Team / channel"
    if conversation_id.endswith("@thread.v2") or conversation_id.endswith("@thread.skype"):
        return "Group chat"
    return thread_type.title() or "Other"


def _system_fields(content):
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


def describe_system_message(message_type, content, label):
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
        state = xml_attr(content, "partlist", "type") or "event"
        parts = re.findall(r"<part\b[^>]*\bidentity=\"([^\"]+)\"", content or "")
        duration = xml_value(content, "duration")
        text = f"Call {state}" + (f" after {duration}s" if duration else "")
        return f"{text} — {', '.join(label(item) for item in parts)}" if parts else text
    return ""


def _decode_emotions(properties):
    emotions = _json(pick(properties, "emotions"))
    return emotions if isinstance(emotions, list) else []


@dataclass
class Directory:
    names: dict = field(default_factory=dict)
    emails: dict = field(default_factory=dict)
    me: str = ""

    def learn(self, ident, name="", email=""):
        for key in self.keys_for(ident):
            if name and (key not in self.names or len(name) > len(self.names[key])):
                self.names[key] = name
            if email and key not in self.emails:
                self.emails[key] = email

    @staticmethod
    def keys_for(ident):
        if not ident:
            return []
        ident = str(ident)
        found = UUID_RE.findall(ident)
        return list({ident.lower(), *[item.lower() for item in found]})

    def name(self, ident):
        for key in self.keys_for(ident):
            if key in self.names:
                return self.names[key]
        return ""

    def label(self, ident):
        resolved = self.name(ident)
        return resolved or str(ident or "")


def normalise_message(raw, conversation_id, label):
    properties = raw.get("properties") if isinstance(raw.get("properties"), dict) else {}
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
        "pinned": bool(pick(properties, "pinned") or pick(raw, "pinnedTime")),
        "from_me": bool(pick(raw, "isSentByCurrentUser")),
        "client_time": fmt_ts(pick(raw, "clientArrivalTime")),
        "call_log": loads_loose(pick(properties, "call-log")) if pick(properties, "call-log") else None,
        "raw_properties": properties,
    }


def iter_messages(record, label):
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


def build_directory(records, me=""):
    directory = Directory()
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
    return directory


def row_rank(row):
    return (row["state"] == CURRENT, not any("last message" in source for source in row["sources"]))


def merge_rows(rows, key_of):
    merged = {}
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


def _sources(record, extra=""):
    manager, store = store_key(record)
    label = f"{manager or record.database} / {store}".strip(" /")
    return [f"{label}{' · ' + extra if extra else ''}"]


def extract_messages(records, directory):
    rows = []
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
                body=message["text"] or message["system"] or (f"[{message['type']}]" if message["type"] else ""),
                reaction_text=", ".join(
                    f"{item.get('key')}×{len(item.get('users') or [])}" for item in message["emotions"] if isinstance(item, dict)
                ),
                version_note="",
            )
            rows.append(message)
    rows = merge_rows(
        rows,
        lambda row: (row["conversation_id"], row["id"], row["text"] or row["system"], row["edited"], row["deleted"]),
    )
    index = defaultdict(list)
    for row in rows:
        index[(row["conversation_id"], row["id"])].append(row)
    for group in index.values():
        if len(group) > 1:
            for row in group:
                row["version_note"] = f"{len(group)} versions"
        for row in group:
            if row["state"] in (HISTORICAL, DELETED) and not any(other is not row and other["state"] == CURRENT for other in group):
                row["version_note"] = (row["version_note"] + "; " if row["version_note"] else "") + "no current copy"
    rows.sort(key=lambda row: (row["_time"], row["conversation_id"], row["id"]))
    return rows


def _live(records, manager=None, *stores):
    for record in records:
        if record.state == TOMBSTONE or not isinstance(record.value, dict):
            continue
        record_manager, store = store_key(record)
        if (manager is None or record_manager == manager) and (not stores or store in stores):
            yield record


def _row(record, **fields):
    return {"state": record.state, "rec": record, "sources": _sources(record), **fields}


def extract_conversations(records, directory, messages):
    folders = defaultdict(list)
    for record in _live(records, "conversation-folder-manager", "folders"):
        if record.state == CURRENT and not record.value.get("isDeleted"):
            for item in record.value.get("conversations") or []:
                folders[item.get("id")].append(record.value.get("name") or record.value.get("folderType") or "")
    senders = defaultdict(lambda: defaultdict(int))
    subjects, counts = {}, defaultdict(set)
    for message in messages:
        counts[message["conversation_id"]].add(message["id"])
        if message["from_name"] and not message["system"]:
            senders[message["conversation_id"]][message["from_name"]] += 1
        if message["subject"]:
            subjects.setdefault(message["conversation_id"], message["subject"])
    rows = []
    for record in _live(records, "conversation-manager", "conversations"):
        value = record.value
        conversation_id = value.get("id") or record.key_text
        props = value.get("threadProperties") or {}
        properties = value.get("properties") or {}
        last = value.get("lastMessage") or {}
        if "@unq.gbl.spaces" in conversation_id:
            members = [directory.label(item) for item in UUID_RE.findall(conversation_id)]
        else:
            members = [name for name, _ in sorted(senders[conversation_id].items(), key=lambda pair: -pair[1])]
        others = [name for name in members if name != directory.name(directory.me)] or members
        title = (
            SPECIAL_THREADS.get(conversation_id)
            or props.get("topic")
            or subjects.get(conversation_id)
            or "; ".join(clean_name(item) for item in others[:4])
        )
        horizon = str(properties.get("consumptionhorizon") or "").split(";")[0]
        last_time = value.get("lastMessageTimeUtc")
        rows.append(
            _row(
                record,
                id=conversation_id,
                kind=conversation_kind(conversation_id, props),
                title=title or conversation_id,
                members="; ".join(clean_name(item) for item in members),
                created=fmt_ts(props.get("createdat")),
                last_message=fmt_ts(last_time),
                last_preview=shorten(last.get("preview") or html_to_text(last.get("content")), PREVIEW),
                last_sender=clean_name(last.get("imdisplayname") or ""),
                messages=len(counts.get(conversation_id, ())),
                last_read=fmt_ts(horizon) if horizon.isdigit() else "",
                unread=bool(horizon.isdigit() and last_time and float(horizon) < float(last_time)),
                hidden=bool(props.get("hidden")),
                deleted=bool(properties.get("isDeleted")),
                folders=", ".join(sorted(set(folders.get(conversation_id, [])))),
                role=(value.get("memberProperties") or {}).get("role", ""),
                version=value.get("version") or value.get("detailsVersion") or 0,
                locale=db_parts(record.database)[1],
            )
        )
    rows = merge_rows(rows, lambda row: (row["id"], row["state"], row["version"], row["last_message"]))
    rows.sort(key=lambda row: row["last_message"], reverse=True)
    return rows


def _profile_entry(record, value):
    store = record.store
    if store == "people":
        phones = value.get("Phones") or []
        return {
            "name": clean_name(value.get("DisplayName")),
            "email": value.get("UserPrincipalName") or (value.get("EmailAddresses") or [""])[0],
            "upn": value.get("UserPrincipalName"),
            "mri": value.get("MRI"),
            "object_id": value.get("ExternalDirectoryObjectId"),
            "phone": ", ".join(item.get("Number", "") for item in phones if isinstance(item, dict)),
            "department": value.get("Department"),
            "job_title": value.get("JobTitle"),
            "company": value.get("CompanyName"),
            "kind": value.get("PeopleSubtype") or value.get("PeopleType"),
        }
    phones = value.get("phones") or []
    return {
        "name": clean_name(value.get("displayName")),
        "email": pick(value, "email", "mail", "$$email"),
        "upn": value.get("userPrincipalName"),
        "mri": value.get("mri"),
        "object_id": value.get("objectId"),
        "phone": ", ".join(filter(None, [value.get("telephoneNumber"), value.get("mobile")] + [item.get("number", "") for item in phones if isinstance(item, dict)])),
        "department": value.get("department"),
        "job_title": value.get("jobTitle"),
        "company": value.get("companyName"),
        "kind": value.get("type") or value.get("userType"),
        "tenant": value.get("tenantName") or value.get("tenantId"),
        "last_seen": fmt_ts((value.get("metadata") or {}).get("lastAccessedTimestamp")),
    }


def title_map(conversations):
    titles = {}
    for item in sorted(conversations, key=lambda row: row["state"] == CURRENT):
        titles[item["id"]] = item["title"]
    return titles


def extract_people(records):
    people = {}
    for record in _live(records, None, "profiles", "people"):
        manager, store = store_key(record)
        if (manager, store) not in (("profiles", "profiles"), ("substrate-suggestions-manager", "people")):
            continue
        entry = _profile_entry(record, record.value)
        identity = next(iter(Directory.keys_for(entry.get("object_id") or entry.get("mri") or entry.get("upn") or entry.get("name"))), "")
        merged = people.setdefault(identity, {"sources": [], "state": record.state, "rec": record})
        for name, value in entry.items():
            if value and not merged.get(name):
                merged[name] = value
        for source in _sources(record):
            if source not in merged["sources"]:
                merged["sources"].append(source)
        if record.state == CURRENT:
            merged["state"] = CURRENT
    rows = list(people.values())
    for row in rows:
        for name in ("name", "email", "upn", "mri", "object_id", "phone", "department", "job_title", "company", "kind", "tenant", "last_seen"):
            row.setdefault(name, "")
    rows.sort(key=lambda row: row["name"].lower())
    return rows


def _mailbox(item):
    mailbox = (item or {}).get("Mailbox") if isinstance(item, dict) else None
    return (mailbox or {}).get("Name") or (mailbox or {}).get("EmailAddress") or ""


def extract_calendar(records):
    rows = []
    for record in _live(records, "calendar", "calendar"):
        value = record.value
        attendees = [item.get("name") or item.get("address") for item in value.get("attendees") or [] if isinstance(item, dict)]
        rows.append(
            _row(
                record,
                subject=value.get("subject") or "",
                start=fmt_ts(value.get("startTime")),
                end=fmt_ts(value.get("endTime")),
                time_zone=value.get("eventTimeZone") or "",
                organizer=clean_name(value.get("organizerName")) or value.get("organizerAddress") or "",
                location=value.get("location") or "",
                online=bool(value.get("isOnlineMeeting")),
                join_url=value.get("skypeTeamsMeetingUrl") or value.get("shortOnlineMeetingJoinUrl") or "",
                response=value.get("myResponseType") or "",
                cancelled=bool(value.get("isCancelled")),
                recurrence=value.get("recurrencePattern") or "",
                attendees="; ".join(filter(None, attendees)),
                preview=shorten(value.get("bodyPreview") or "", PREVIEW),
                modified=fmt_ts(value.get("lastModifiedTime")),
                origin="Teams calendar",
            )
        )
    for record in records:
        if record.store != "events" or "owa-offline-data" not in record.database or record.state == TOMBSTONE or not isinstance(record.value, dict):
            continue
        value = record.value
        attendees = [_mailbox(item) for item in (value.get("RequiredAttendees") or []) + (value.get("OptionalAttendees") or [])]
        location = value.get("Location")
        rows.append(
            {
                "state": record.state,
                "rec": record,
                "sources": [f"{record.database[:22]}… / events"],
                "subject": value.get("Subject") or "",
                "start": fmt_ts(value.get("Start")),
                "end": fmt_ts(value.get("End")),
                "time_zone": value.get("StartTimeZoneId") or "",
                "organizer": _mailbox(value.get("Organizer")),
                "location": (location.get("DisplayName") if isinstance(location, dict) else location) or "",
                "online": bool(value.get("IsOnlineMeeting")),
                "join_url": value.get("OnlineMeetingJoinUrl") or "",
                "response": value.get("ResponseType") or "",
                "cancelled": bool(value.get("IsCancelled")),
                "recurrence": value.get("Recurrence") and "recurring" or "",
                "attendees": "; ".join(filter(None, attendees)),
                "preview": shorten(value.get("Preview") or "", PREVIEW),
                "modified": fmt_ts(value.get("LastModifiedTime")),
                "origin": "Outlook web (OWA offline cache)",
            }
        )
    rows = merge_rows(rows, lambda row: (row["subject"], row["start"], row["end"], row["origin"], row["state"], row["modified"]))
    rows.sort(key=lambda row: row["start"], reverse=True)
    return rows


def decode_share_id(identifier):
    if not isinstance(identifier, str) or not identifier.startswith("u!"):
        return ""
    token = identifier[2:]
    try:
        return base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode("utf-8", "replace")
    except ValueError:
        return ""


def _file_row(record, name, url, origin, time="", who="", conversation="", size="", extra=""):
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return _row(record, name=name, ext=ext, url=url, origin=origin, time=fmt_ts(time), who=who, conversation=conversation, size=size, detail=extra)


def extract_files(records, messages, directory):
    rows = []
    for message in with_folded(messages):
        for item in message["files"]:
            info = item.get("fileInfo") or {}
            url = item.get("objectUrl") or info.get("fileUrl") or info.get("shareUrl") or ""
            rows.append(
                {
                    "state": message["state"],
                    "rec": message["rec"],
                    "sources": message["sources"],
                    "name": item.get("fileName") or item.get("title") or "",
                    "ext": item.get("fileType") or "",
                    "url": url,
                    "origin": "Chat attachment",
                    "time": message["time"],
                    "who": message["from_name"],
                    "conversation": message["conversation_id"],
                    "size": "",
                    "detail": item.get("itemid") or item.get("id") or "",
                }
            )
    for record in _live(records, "files-mru-manager", "files_mru"):
        for item in record.value.get("files") or []:
            rows.append(_file_row(record, item.get("name") or "", item.get("url") or "", f"Recent files ({item.get('source', '')})", item.get("lastAccessTime")))
    for record in _live(records, "substrate-suggestions-manager", "searchfiles"):
        value = record.value
        rows.append(
            _file_row(
                record,
                value.get("FileName") or value.get("Title") or "",
                value.get("AccessUrl") or "",
                f"Suggested files ({value.get('FileSourceType', '')})",
                value.get("DateAccessed") or value.get("DateModified"),
                size=value.get("FileSize") or "",
                extra=f"created {fmt_ts(value.get('DateCreated'))}; modified {fmt_ts(value.get('DateModified'))}",
            )
        )
    for record in _live(records, "p2p-shared-manager", "p2p-shared"):
        for edge in ((record.value.get("linksData") or {}).get("edges")) or []:
            node = edge.get("node") or {}
            shared = (node.get("itemProperties") or {}).get("shared") or {}
            link = (node.get("itemProperties") or {}).get("webLink") or {}
            rows.append(
                _file_row(
                    record,
                    (node.get("visualization") or {}).get("title") or shared.get("anchorText") or "",
                    link.get("webUrl") or node.get("id") or "",
                    "Shared in chat (links)",
                    node.get("fileModifiedTime"),
                    shared.get("lastSharedWithMailboxOwnerByDisplayName") or directory.label((node.get("userRelationship") or {}).get("lastSharedById")),
                    record.value.get("threadId", ""),
                )
            )
        for item in record.value.get("files") or []:
            if isinstance(item, dict):
                rows.append(_file_row(record, item.get("name") or item.get("fileName") or item.get("title") or "", item.get("url") or item.get("webUrl") or "", "Shared in chat (files)", item.get("lastModifiedTime") or item.get("modifiedTime"), conversation=record.value.get("threadId", "")))
    for record in _live(records, "files-thumbnail-blob-content-manager"):
        url = decode_share_id(record.value.get("id"))
        rows.append(_file_row(record, url.rsplit("/", 1)[-1] if url else record.key_text, url, "File preview cache", record.value.get("timeStamp"), extra=f"accessed {record.value.get('accessCount', '')}×, {record.value.get('fileType', '')}"))
    rows = merge_rows(rows, lambda row: (row["name"], row["url"], row["origin"], row["time"], row["state"], row["conversation"]))
    rows.sort(key=lambda row: row["time"], reverse=True)
    return rows


def extract_activity(records, directory, titles):
    rows = []
    for record in _live(records, "activity-manager", "feed-items"):
        value = record.value
        rows.append(("Feed", value.get("activityType") or "", value.get("activitySubtype") or "", value, record))
    for store, label in (("mentions-metadata-items", "Mention"), ("saved-metadata-items", "Saved message"), ("drafts-metadata-items", "Draft")):
        for record in _live(records, "messaging-slice-manager", store):
            rows.append((label, record.value.get("conversationType") or "", "", record.value, record))
    result = []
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
    result.sort(key=lambda row: row["_time"], reverse=True)
    return result


def extract_calls(records, messages, directory):
    entries = []
    for record in _live(records, "call-history-manager", "call-history"):
        entries.append((record.value, record, "Call history"))
    for message in messages:
        if message["call_log"]:
            entries.append((message["call_log"], message["rec"], f"Call log message ({message['type']})"))
    rows = []
    for value, record, origin in entries:
        start, connect, end = value.get("startTime"), value.get("connectTime"), value.get("endTime")
        started, answered, ended = parse_time(start), parse_time(connect), parse_time(end)
        seconds = round((ended - (answered or started)).total_seconds()) if ended and (answered or started) else ""
        originator = value.get("originatorParticipant") or {}
        target = value.get("targetParticipant") or {}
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
                caller=clean_name(originator.get("displayName")) or directory.label(originator.get("id") or value.get("originator")),
                callee=clean_name(target.get("displayName")) or directory.label(target.get("id") or value.get("target")),
                call_id=value.get("callId") or "",
                origin=origin,
            )
        )
    rows = merge_rows(rows, lambda row: (row["call_id"], row["start"], row["state"]))
    rows.sort(key=lambda row: row["_time"], reverse=True)
    return rows


def with_folded(rows):
    for row in rows:
        yield row
        yield from row.get("folded", [])


def extract_reactions(messages, directory, titles):
    rows = []
    for message in with_folded(messages):
        for emotion in message["emotions"]:
            for user in (emotion.get("users") or []) if isinstance(emotion, dict) else []:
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
                        "message": shorten(message["body"], 100),
                        "conversation": titles.get(message["conversation_id"]) or message["conversation_id"],
                    }
                )
    rows = merge_rows(rows, lambda row: (row["time"], row["reaction"], row["user"], row["message_time"], row["message_from"]))
    rows.sort(key=lambda row: row["_time"], reverse=True)
    return rows


def extract_markers(records, titles):
    rows = []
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


def extract_events(records):
    rows = []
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


def build_timeline(case):
    rows = []

    def add(time, category, actor, conversation, summary, row):
        if time:
            rows.append(
                {
                    "time": fmt_ts(time),
                    "_time": ts_key(time),
                    "category": category,
                    "actor": actor,
                    "conversation": conversation,
                    "summary": shorten(summary, 240),
                    "state": row["state"],
                    "sources": row["sources"],
                    "rec": row["rec"],
                }
            )

    titles = title_map(case.conversations)
    for message in case.messages:
        title = titles.get(message["conversation_id"]) or message["conversation_id"]
        add(message["time"], "Message", message["from_name"], title, message["body"], message)
        if message["edited"]:
            add(message["edited"], "Message edited", message["from_name"], title, message["body"], message)
        if message["deleted"]:
            add(message["deleted"], "Message deleted", message["deleted_by"] or message["from_name"], title, message["body"], message)
    for item in case.reactions:
        add(item["time"], "Reaction", item["user"], item["conversation"], f"{item['reaction']} to “{item['message']}” by {item['message_from']}", item)
    for item in case.activity:
        add(item["time"], f"Activity: {item['category']}", item["actor"], item["thread"], f"{item['kind']} {item['subtype']}".strip(), item)
    for item in case.calls:
        add(item["start"], "Call", item["caller"], item["callee"], f"{item['direction']} {item['call_type']} call, {item['call_state']}, {item['seconds']}s", item)
    for item in case.calendar:
        add(item["start"], "Calendar event", item["organizer"], item["location"], f"{item['subject']} ({'cancelled' if item['cancelled'] else item['response'] or 'scheduled'})", item)
    for item in case.files:
        if item["origin"] != "Chat attachment":
            add(item["time"], "File activity", item["who"], item["conversation"], f"{item['name']} — {item['origin']}", item)
    for item in case.markers:
        add(item["time"], "Read marker", "", item["conversation"], f"read={item['read_after']} up to {item['horizon_after']} via {item['source']}", item)
    for item in case.conversations:
        add(item["created"], "Conversation created", "", item["title"], f"{item['kind']}: {item['title']}", item)
    rows.sort(key=lambda row: row["_time"])
    return rows


def teams_records(dumps):
    return [record for dump in dumps if dump.kind == "indexeddb" for record in dump.records]


def _artifact_json(artifacts, name):
    for item in artifacts:
        if item.kind == "json" and Path(item.path).name == name:
            try:
                return read_json(item.path)
            except (OSError, ValueError):
                return None
    return None


def collect_info(case, records):
    ecs = _artifact_json(case.artifacts, "ecs_request_param.json") or {}
    settings = _artifact_json(case.artifacts, "app_settings.json") or {}
    me = case.directory.me.replace("8:orgid:", "").lower()
    profile = next(
        (
            record.value
            for record in _live(records, "profiles", "profiles")
            if record.state == CURRENT and str(record.value.get("objectId", "")).lower() == me
        ),
        {},
    )
    tenant = ecs.get("tenantId") or ""
    locales = sorted({db_parts(record.database)[1] for record in records if db_parts(record.database)[1]})
    storage = [
        record
        for dump in case.dumps
        if dump.kind == "local_storage"
        for record in dump.records
        if record.state == CURRENT and record.key_text in ("timezone", "localeCode")
    ]
    logs = sorted(item.rel for item in case.artifacts if item.kind == "log" and Path(item.path).name.startswith(("MSTeams_", "Launcher_")))
    versions = sorted(set(re.findall(r"(?:desktopAppVersion|Current desktopAppVersion):\s*([\d.]+)", " ".join(_launcher_text(case.artifacts)))))
    info = {
        "Source folder": case.root,
        "Tenant ID": tenant,
        "User object ID": ecs.get("userId") or me,
        "Display name": clean_name(profile.get("displayName") or case.directory.name(me)),
        "E-mail": pick(profile, "email", "mail", "$$email") or case.directory.emails.get(me, ""),
        "User principal name": profile.get("userPrincipalName") or "",
        "Job title / department": " / ".join(filter(None, [profile.get("jobTitle"), profile.get("department")])),
        "Region / country / locale": " / ".join(filter(None, [ecs.get("region"), ecs.get("countryCode"), ecs.get("locale")])),
        "Licence categories": ", ".join(ecs.get("teamsLicenseCategory") or []),
        "Cache locales": ", ".join(locales),
        "Browser storage hints": "; ".join(f"{record.key_text}={record.value}" for record in storage),
        "Teams client version(s)": ", ".join(versions),
        "Client log files": f"{len(logs)} (first: {logs[0] if logs else '-'})",
        "Launch / install settings": ", ".join(f"{key}={settings[key]}" for key in ("install_source", "first_app_launch_time", "public_preview") if key in settings),
    }
    return {key: value for key, value in info.items() if value not in ("", None)}


def _launcher_text(artifacts):
    for item in artifacts:
        if item.kind == "log" and Path(item.path).name.startswith("Launcher_"):
            try:
                yield Path(item.path).read_text(encoding="utf-8", errors="replace")[:6000]
            except OSError:
                continue


def build_case(root, artifacts, dumps, progress=None, extra_roots=()):
    case = TeamsCase(root=norm_path(root), artifacts=artifacts, dumps=dumps)
    records = teams_records(dumps)
    steps = (
        "Resolving identities",
        "Extracting messages",
        "Extracting conversations",
        "Extracting people, calendar, files",
        "Extracting activity, calls, reactions",
        "Building timeline",
    )

    def step(number):
        if progress:
            progress(steps[number], number + 1, len(steps))

    step(0)
    ecs = _artifact_json(artifacts, "ecs_request_param.json") or {}
    directory = build_directory(records, f"8:orgid:{ecs['userId']}" if ecs.get("userId") else "")
    case.directory = directory
    step(1)
    case.messages = extract_messages(records, directory)
    step(2)
    case.conversations = extract_conversations(records, directory, case.messages)
    titles = title_map(case.conversations)
    for message in case.messages:
        message["conversation_title"] = titles.get(message["conversation_id"], message["conversation_id"])
    step(3)
    case.people = extract_people(records)
    case.calendar = extract_calendar(records)
    case.files = extract_files(records, case.messages, directory)
    step(4)
    case.activity = extract_activity(records, directory, titles)
    case.calls = extract_calls(records, case.messages, directory)
    case.reactions = extract_reactions(case.messages, directory, titles)
    case.markers = extract_markers(records, titles)
    case.events = extract_events(records)
    step(5)
    case.timeline = build_timeline(case)
    case.info = collect_info(case, records)
    if extra_roots:
        case.info["Additional source folders"] = "; ".join(norm_path(item) for item in extra_roots)
    for item in artifacts:
        if item.kind == "log":
            try:
                case.log_files.append(dict(log_summary(item.path), rel=item.rel))
            except OSError:
                continue
    case.log_files.sort(key=lambda entry: (entry["first"], entry["rel"]), reverse=True)
    return case
