"""Reads meeting details out of messages, conversation records and notifications."""

import re
from collections.abc import Callable, Iterator
from datetime import datetime, timezone
from typing import Any

from teamsleuth.aliases import Row
from teamsleuth.util import fmt_ts, loads_loose, shorten, xml_attr, xml_value

Label = Callable[[Any], str]
Fields = dict[str, Any]

NOTICE_RE = re.compile("meeting", re.I)
RECORDING_RE = re.compile("CallRecording|CallTranscript")
DETAILS_RE = re.compile(r"<meetingDetails\b[^>]*>(.*)</meetingDetails>", re.S)
INSTANCE_RE = re.compile(r"<instanceDetails\b[^>]*>(.*?)</instanceDetails>", re.S)
PART_RE = re.compile(r"<part\b([^>]*)>(.*?)</part>", re.S)
IDENTITY_RE = re.compile(r'\bidentity="([^"]*)"')
CAMEL_RE = re.compile(r"(?<=[a-z])(?=[A-Z])")
CALL_TIME_FORMATS = ("%m/%d/%Y %H:%M:%S %z", "%m/%d/%Y %H:%M:%S")
CALL_STATES = {"callStarted": "started", "callEnded": "ended"}
REPORT_KEYS = ("attendancereportv3Config", "attendancereportConfig")
MEETING_THREAD = "19:meeting_"
NOTICE_PREFIX = "Notification: "
SHARED = "Content shared in meeting"
RECORDING_PREVIEW = 300
UNSET_DATE = "0001-01-01"
TEXT_FIELDS = (
    "kind", "subject", "start", "end", "meeting_type", "organizer", "actor", "call_length", "attendee_count", "participants",
    "details", "cancelled", "recurrence", "location", "url", "ical_uid", "call_id", "conversation_id", "message_id",
)


def blank(fields: Fields) -> Fields:
    """Fill the fields a meeting row lacks with empty text."""
    return {name: "" if fields.get(name) is None else fields[name] for name in TEXT_FIELDS}


def parsed(value: Any) -> Any:
    """Give a value read as JSON when it is text."""
    return value if isinstance(value, (dict, list)) else loads_loose(value)


def mapping(value: Any) -> dict[str, Any]:
    """Give a value read as a dict, or an empty dict."""
    found = parsed(value)
    return found if isinstance(found, dict) else {}


def joined(*parts: Any) -> str:
    """Join the parts that are not empty with semicolons."""
    return "; ".join(str(part) for part in parts if part)


def words(name: Any) -> str:
    """Turn a camelCase name into lower-case words."""
    return CAMEL_RE.sub(" ", str(name or "")).lower()


def notice_kind(subtype: Any) -> str:
    """Name the kind of a meeting notification."""
    return f"{NOTICE_PREFIX}{words(subtype)}"


def is_notice(subtype: Any) -> bool:
    """Tell whether an activity subtype is a meeting notification."""
    return bool(NOTICE_RE.search(str(subtype or "")))


def utc_text(value: Any) -> str:
    """Write a time with a UTC mark, or nothing if there is none."""
    return f"{fmt_ts(value)} UTC" if value else ""


def call_time(text: str) -> Any:
    """Read a call log time; give the text back if it cannot be read."""
    for form in CALL_TIME_FORMATS:
        try:
            moment = datetime.strptime(text, form)
        except ValueError:
            continue
        return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    return text


def meeting_time(value: Any) -> str:
    """Write a meeting time, or nothing if it is the unset date."""
    text = fmt_ts(value)
    return "" if text.startswith(UNSET_DATE) else text


def duration_text(seconds: Any) -> str:
    """Write a number of seconds as hh:mm:ss."""
    try:
        total = round(float(seconds))
    except (ValueError, OverflowError):
        return ""
    return f"{total // 3600:02}:{total % 3600 // 60:02}:{total % 60:02}"


def call_title(content: str) -> str:
    """Give a call message a title from its state."""
    state = CALL_STATES.get(xml_value(content, "callEventType")) or xml_attr(content, "partlist", "type") or ("ended" if "<ended/>" in content else "event")
    return f"Call {state}"


def call_people(content: str, name_of: Callable[[str, str], str]) -> tuple[str, list[str]]:
    """Give the shared length of a call and the people on it."""
    found: list[tuple[str, str]] = []
    for attributes, body in PART_RE.findall(content):
        identity = IDENTITY_RE.search(attributes)
        found.append((name_of(identity.group(1) if identity else "", body), duration_text(xml_value(body, "duration"))))
    lengths = {spent for _, spent in found}
    if len(lengths) == 1:
        return lengths.pop(), [name for name, _ in found]
    return "", [f"{name} ({spent})" if spent else name for name, spent in found]


def recurrence(info: Fields) -> str:
    """Describe how a meeting repeats."""
    pattern = mapping(info.get("eventRecurrencePattern"))
    kind = pattern.get("patternType")
    if not kind:
        return ""
    every = mapping(pattern.get(kind.lower()))
    days = every.get("daysOfTheWeek")
    days = parsed(days) or days
    span = mapping(info.get("eventRecurrenceRange"))
    text = str(kind)
    if every.get("interval"):
        text += f", every {every['interval']}"
    if days:
        text += f", {', '.join(days) if isinstance(days, list) else days}"
    for word, name in (("from", "startDate"), ("to", "endDate")):
        if span.get(name):
            text += f" {word} {str(span[name])[:10]}"
    return text


def scheduled(meeting: Any, label: Label) -> Fields:
    """Read the fields of a scheduled meeting's information."""
    if not meeting:
        return {}
    data = parsed(meeting)
    if not isinstance(data, dict):
        return {"subject": str(meeting)} if data is None else {}
    info = mapping(data.get("scheduledmeetinginfo")) or data
    kind = info.get("meetingType")
    fields = {
        "subject": data.get("subject") or data.get("meetingtitle"),
        "start": meeting_time(info.get("startTime")),
        "end": meeting_time(info.get("endTime")),
        "meeting_type": kind if isinstance(kind, str) else "",
        "organizer": label(data["organizerId"]) if data.get("organizerId") else "",
        "location": info.get("location"),
        "url": data.get("meetingJoinUrl"),
        "ical_uid": info.get("iCalUid"),
        "cancelled": info.get("isCancelled"),
        "recurrence": recurrence(info),
        "details": joined(
            f"meeting type code {kind}" if isinstance(kind, int) else "",
            f"event type {info['eventType']}" if info.get("eventType") not in (None, "", "Single") else "",
            f"co-organizers: {', '.join(label(item) for item in data['coOrganizerIds'])}" if data.get("coOrganizerIds") else "",
        ),
    }
    return {name: value for name, value in fields.items() if value not in (None, "")}


def call_fields(content: str, label: Label) -> Fields:
    """Read the fields of a call message."""
    found = DETAILS_RE.search(content)
    details = found.group(1) if found else ""
    occurrence = INSTANCE_RE.search(details)
    instance = occurrence.group(1) if occurrence else ""
    series = INSTANCE_RE.sub("", details)
    length, people = call_people(content, lambda identity, body: xml_value(body, "displayName") or label(identity or xml_value(body, "name")))
    times = {key: meeting_time(call_time(xml_value(instance, tag) or xml_value(series, tag))) for key, tag in (("start", "startTime"), ("end", "endTime"))}
    began = xml_value(content, "conversationStartTime")
    return {
        "kind": call_title(content),
        "call_length": length,
        "subject": xml_value(instance, "subject"),
        **times,
        "meeting_type": xml_value(series, "meetingType"),
        "organizer": xml_value(series, "organizerUpn"),
        "attendee_count": len(people) or "",
        "participants": "; ".join(people),
        "ical_uid": xml_value(instance, "iCalUid") or xml_value(series, "iCalUid"),
        "call_id": xml_value(content, "callId"),
        "details": joined(
            f"call began {utc_text(call_time(began))}" if began else "",
            f"occurrence type {xml_value(instance, 'type')}" if xml_value(instance, "type") else "",
            f"series times {utc_text(call_time(xml_value(series, 'startTime')))} to {utc_text(call_time(xml_value(series, 'endTime')))}" if instance and xml_value(series, "startTime") else "",
        ),
    }


def notice_fields(activity: Fields) -> Fields:
    """Read the fields of a meeting notification."""
    span = str(mapping(mapping(activity.get("activityContext")).get("location")).get("Custom") or "")
    return {
        "kind": notice_kind(activity.get("activitySubtype")),
        "subject": activity.get("messagePreview"),
        "start": meeting_time(xml_value(span, "StartDateTime")),
        "end": meeting_time(xml_value(span, "EndDateTime")),
        "actor": activity.get("sourceUserImDisplayName"),
        "url": activity.get("customTapAction"),
    }


def report_fields(properties: Fields) -> Fields:
    """Read the fields of an attendance report."""
    configurations = mapping(mapping(properties.get("meetingObjectsConfig")).get("configurations"))
    report = next((configurations[name] for name in REPORT_KEYS if isinstance(configurations.get(name), dict)), None)
    if report is None:
        return {}
    return {
        "organizer": report.get("organizerId"),
        "call_id": report.get("callId"),
        "details": joined(
            f"attendance report {words(report.get('artifactStatus'))}".strip(),
            f"access: {words(report['accessControlPolicy'])}" if report.get("accessControlPolicy") else "",
            f"report updated {utc_text(report['updateTime'])}" if report.get("updateTime") else "",
        ),
    }


def whiteboard_fields(properties: Fields) -> Fields:
    """Read the fields of a meeting whiteboard."""
    board = mapping(properties.get("meetingwhiteboarddata"))
    return {"url": board.get("url"), "details": "meeting whiteboard"} if board else {}


def guest_fields(content: Any, label: Label) -> Fields:
    """Read the fields of a meeting guest change."""
    data = mapping(content)
    guests = [item for item in data.get("members") or [] if isinstance(item, dict) and item.get("meetingMemberType")]
    if not guests:
        return {}
    return {
        "actor": label(data["initiator"]) if data.get("initiator") else "",
        "attendee_count": len(guests),
        "participants": "; ".join(f"{item.get('friendlyname') or label(item.get('id'))} ({item['meetingMemberType']})" for item in guests),
    }


def message_fields(message: Row, label: Label) -> Fields | None:
    """Read the meeting fields of a message; None if it is not about a meeting."""
    properties = message["raw_properties"]
    content = message["content"] if isinstance(message["content"], str) else ""
    information = scheduled(properties.get("meeting"), label)
    report = report_fields(properties)
    board = whiteboard_fields(properties)
    activity = properties.get("activity")
    fields: Fields
    if isinstance(activity, dict) and is_notice(activity.get("activitySubtype")):
        fields = notice_fields(activity)
    elif message["type"] == "Event/Call" and (information or DETAILS_RE.search(content) or message["conversation_id"].startswith(MEETING_THREAD)):
        fields = call_fields(content, label)
    elif RECORDING_RE.search(message["type"]):
        fields = {"kind": "Recording or transcript message", "details": shorten(message["body"], RECORDING_PREVIEW)}
    elif information:
        fields = {"kind": "Message with meeting information"}
    elif report:
        fields = {"kind": "Attendance report"}
    elif board:
        fields = {"kind": "Meeting whiteboard"}
    else:
        guests = guest_fields(content, label)
        return {"kind": "Meeting guest change", **guests} if guests else None
    for extra in (information, report, board):
        for name, value in extra.items():
            if name == "details":
                fields[name] = joined(fields.get(name), value)
            elif fields.get(name) in (None, ""):
                fields[name] = value
    return fields


def chat_fields(value: Fields, label: Label) -> Fields:
    """Read the fields of a meeting chat's conversation record."""
    properties = mapping(value.get("threadProperties"))
    fields = {"kind": "Meeting chat", **scheduled(properties.get("meeting"), label)}
    fields.setdefault("subject", properties.get("topic"))
    reply = mapping(mapping(value.get("properties")).get("meetingInfo")).get("rsvpStatus")
    updates = [
        f"{words(name)} information updated {utc_text(item['lastUpdatedAt'])}"
        for name, item in mapping(properties.get("meetingContent")).items()
        if isinstance(item, dict) and item.get("lastUpdatedAt")
    ]
    fields["details"] = joined(fields.get("details"), f"RSVP: {reply}" if reply not in (None, "", "None") else "", *updates)
    return fields


def shared_fields(value: Fields, label: Label) -> Iterator[tuple[Any, Fields]]:
    """Give the content shared in a meeting, each item with the time it was added."""
    artifacts = mapping(value.get("meetingArtifacts"))
    for resource in artifacts.get("resources") or []:
        if not isinstance(resource, dict):
            continue
        meta = mapping(resource.get("metadata"))
        yield resource.get("additionDateTime"), {
            "kind": SHARED,
            "actor": resource.get("addedBy"),
            "organizer": label(meta["organizerId"]) if meta.get("organizerId") else "",
            "url": resource.get("location") or meta.get("webUrl") or meta.get("baseUrl"),
            "ical_uid": meta.get("iCalUid") or value.get("iCalUid"),
            "call_id": meta.get("callId"),
            "conversation_id": meta.get("threadId") or artifacts.get("id"),
            "message_id": str(meta.get("messageId") or ""),
            "details": joined(
                meta.get("fileTitle"),
                f"{words(resource.get('type'))} {resource.get('subType') or meta.get('fileType') or ''}".strip(),
                f"app: {meta['appTitle']}" if meta.get("appTitle") else "",
            ),
        }
