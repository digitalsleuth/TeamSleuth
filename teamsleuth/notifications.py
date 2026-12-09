"""Turns the activity feed and call log records into notification and call rows."""

from __future__ import annotations

from collections.abc import Callable
from html import unescape
from typing import TYPE_CHECKING, Any

from teamsleuth.aliases import Row
from teamsleuth.meetings import mapping, words
from teamsleuth.render import reaction_emoji, reaction_name
from teamsleuth.util import clean_name

if TYPE_CHECKING:
    from teamsleuth.teamsmessages import Directory

THREAD = "48:notifications"
FEED_STORE = ("activity-manager", "feed-items")
COPY_THREADS = ("48:mentions", "48:saved", "48:annotations")
UNRECORDED_AUTHOR = "(author not recorded)"
CALL_THREAD = "48:calllogs"
UNRECORDED_CALLER = "(caller not recorded)"
CALL_RECORD = "Call record"
NO_CALL_DETAILS = f"{CALL_RECORD} with no call details"
PREVIEW_PREFIX = "Preview: "
REACTION_TYPE = "reactionInChat"
KINDS = {REACTION_TYPE: "Reaction", "mentionInChat": "Mention", "mention": "Mention", "call": "Call", "teamMembershipChange": "Team membership", "msGraph": "App notice"}
NO_DETAILS = "No details stored"
READ_WORDS = {True: "Yes", False: "No"}
READ_NAMES = {"Yes": "read", "No": "unread"}
ARRIVAL_GAP_SECONDS = 5
TEXT_FIELDS = ("kind", "what", "actor", "preview", "conversation_id", "topic", "message_id", "notice_id", "read", "count", "details")


def number(value: Any) -> str:
    """Show a stored number as text, without a trailing .0."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return "" if value is None else str(value)


def activity_of(message: Row) -> dict[str, Any]:
    """Give the activity part of a feed message."""
    return mapping(message["raw_properties"].get("activity"))


def preview_of(activity: dict[str, Any]) -> str:
    """Give a notification's message preview as plain text."""
    return " ".join(unescape(str(activity.get("messagePreview") or "")).split())


def read_word(value: Any) -> str:
    """Show a stored read flag as Yes or No; blank if not stored."""
    text = str(value).lower()
    return READ_WORDS[text == "true"] if text in ("true", "false") else ""


def kind_fields(activity: dict[str, Any]) -> dict[str, str]:
    """Give the kind and the detail of a notification."""
    kind, subtype = str(activity.get("activityType") or ""), str(activity.get("activitySubtype") or "")
    what = " ".join(filter(None, (reaction_emoji(subtype), reaction_name(subtype)))) if kind == REACTION_TYPE else words(subtype)
    shown = KINDS.get(kind) or words(kind)
    return {"kind": shown[:1].upper() + shown[1:], "what": what}


def notice_fields(activity: dict[str, Any], directory: Directory) -> dict[str, str]:
    """Give the fields of a notification stored as a feed message."""
    source = str(activity.get("sourceUserId") or "")
    actor = directory.name(source) or clean_name(activity.get("sourceUserImDisplayName")) or str(activity.get("sourceAppDisplayName") or "") or source
    app = str(activity.get("sourceAppDisplayName") or "")
    return {
        **kind_fields(activity),
        "actor": actor,
        "preview": preview_of(activity),
        "conversation_id": str(activity.get("sourceThreadId") or ""),
        "topic": str(activity.get("sourceThreadTopic") or ""),
        "message_id": number(activity.get("sourceMessageId")),
        "count": number(activity.get("count")),
        "details": f"app: {app}" if app and app != actor else "",
    }


def feed_fields(value: dict[str, Any]) -> dict[str, str]:
    """Give the fields of a notification stored as a feed item."""
    return {
        **kind_fields(value),
        "conversation_id": str(value.get("sourceThreadId") or ""),
        "message_id": number(value.get("sourceMessageId")),
        "notice_id": number(value.get("messageId")),
    }


def blank(fields: dict[str, Any]) -> dict[str, Any]:
    """Fill the text fields a notification lacks with empty text."""
    return {name: fields.get(name) or "" for name in TEXT_FIELDS}


def summary(row: Row) -> str:
    """Give a one-line summary of a notification."""
    return " — ".join(filter(None, (row["what"], row["preview"]))) or row["details"] or row["kind"]


def call_party(call: dict[str, Any], part: str, field: str, label: Callable[[str], str]) -> tuple[str, str]:
    """Give the ID and name of one side of a call."""
    participant = mapping(call.get(part))
    ident = str(participant.get("id") or call.get(field) or "")
    return ident, clean_name(participant.get("displayName")) or label(ident)


def call_record(call: Any, label: Callable[[str], str]) -> tuple[str, str, str]:
    """Describe a call record: the caller's ID and name, and a text."""
    call = mapping(call)
    caller_id, caller = call_party(call, "originatorParticipant", "originator", label)
    _, callee = call_party(call, "targetParticipant", "target", label)
    about = " ".join(filter(None, (str(call.get("callDirection") or "").lower(), words(call.get("callType")), "call" if call else "")))
    text = ", ".join(filter(None, (about, str(call.get("callState") or "").lower())))
    ends = " → ".join((caller or UNRECORDED_CALLER, callee or "(not recorded)")) if caller or callee else ""
    return caller_id, caller or UNRECORDED_CALLER, f"{CALL_RECORD}: {' — '.join(filter(None, (text, ends)))}" if call else NO_CALL_DETAILS


def credit_call(message: Row, directory: Directory) -> None:
    """Make a call log message show the caller as its sender."""
    caller_id, caller, text = call_record(message["call_log"], directory.label)
    message.update(
        stored_creator=message["from_mri"],
        from_mri=caller_id.rsplit("/", 1)[-1],
        from_name=caller,
        system=text,
        body=text,
    )


def credit_copy(message: Row, directory: Directory) -> None:
    """Make a copy kept in a saved or mentions thread show the original author."""
    activity = activity_of(message)
    author = str(activity.get("sourceUserId") or "")
    message.update(
        stored_creator=message["from_mri"],
        from_mri=author,
        from_name=message["from_display"] or directory.name(author) or clean_name(activity.get("sourceUserImDisplayName")) or author or UNRECORDED_AUTHOR,
    )
    if not message["text"] and not message["system"] and preview_of(activity):
        message["body"] = PREVIEW_PREFIX + preview_of(activity)
