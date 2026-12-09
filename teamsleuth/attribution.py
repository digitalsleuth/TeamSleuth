"""Works out who a message was forwarded from, sent on behalf of or deleted by."""

from collections.abc import Callable, Iterable
from typing import Any

from teamsleuth.aliases import Row
from teamsleuth.util import FORWARD_BLOCK_RE, FORWARD_OPEN, clean_name, fmt_ts, html_to_text, loads_loose

UNKNOWN_AUTHOR = "(original author not recorded)"
ON_BEHALF = "[On behalf of {}]"
UNMARKED_FORWARD = "[Forwarded message from {}; the message does not mark which part was forwarded]"
DELETION_NOTES = ("hardDeleteReason", "systemdelete", "adminDelete", "deletionInfo")
NO_TEXT = "(no text stored)"
NO_WORDS = "(stored content has no text)"


def _stored(value: Any) -> Any:
    """Read a stored value that may be JSON text."""
    return loads_loose(value) if isinstance(value, str) else value


def _identity(value: Any) -> str:
    """Give the account ID at the end of an address."""
    return str(value or "").rsplit("/", 1)[-1]


def _number(value: Any) -> str:
    """Show a stored number as text without a fraction."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value or "")


def _behalf(properties: Row, label: Callable[[str], str]) -> list[tuple[str, str]]:
    """List the people a message was sent on behalf of, as name and ID."""
    people = _stored(properties.get("onbehalfof"))
    found: list[tuple[str, str]] = []
    for item in people if isinstance(people, list) else []:
        if not isinstance(item, dict):
            continue
        identity = _identity(item.get("mri"))
        name = label(identity) if identity else ""
        shown = name if name and name != identity else clean_name(str(item.get("displayName") or "")) or identity
        if shown:
            found.append((shown, identity))
    return found


def deletion_fields(properties: Any, label: Callable[[str], str]) -> Row:
    """Read who deleted a message, when it was hard deleted, and any stated reasons."""
    properties = properties if isinstance(properties, dict) else {}
    by = str(properties.get("deletedBy") or "")
    stated: list[str] = []
    for name in DELETION_NOTES:
        value = _stored(properties.get(name)) if name == "deletionInfo" else properties.get(name)
        if isinstance(value, dict):
            value = ", ".join(f"{key} = {item}" for key, item in value.items())
        if value not in (None, ""):
            stated.append(f"{name}: {value}")
    return {
        "deleted_by_name": (label(_identity(by)) or by) if by else "",
        "hard_deleted": fmt_ts(properties.get("hardDeleteTime")),
        "deletion_details": "; ".join(stated),
    }


def _people(items: Any) -> str:
    """List the names and addresses in an e-mail field."""
    found: list[str] = []
    for item in items if isinstance(items, list) else [items]:
        if isinstance(item, dict):
            name, address = str(item.get("name") or ""), str(item.get("smtp") or "")
            shown = f"{name} <{address}>" if name and address else name or address
            if shown:
                found.append(shown)
    return ", ".join(found)


def email_fields(properties: Any) -> Row:
    """Read the sender and recipients of a message that came from e-mail."""
    details = _stored((properties if isinstance(properties, dict) else {}).get("emaildetails"))
    details = details if isinstance(details, dict) else {}
    parts = [f"{title} {people}" for title, key in (("From:", "from"), ("To:", "to"), ("Cc:", "cc")) if (people := _people(details.get(key)))]
    return {"email_details": "; ".join(parts)}


def fields(properties: Any, content: Any, label: Callable[[str], str]) -> Row:
    """Read the forwarding and on-behalf-of details of a message."""
    properties = properties if isinstance(properties, dict) else {}
    context = _stored(properties.get("originalMessageContext"))
    context = context if isinstance(context, dict) else {}
    forwarded = bool(context) or bool(FORWARD_BLOCK_RE.search(str(content or "")))
    original = _identity(context.get("originalSender"))
    behalf = _behalf(properties, label)
    return {
        "forwarded_from": (label(original) or original) if original else UNKNOWN_AUTHOR if forwarded else "",
        "forwarded_from_id": original,
        "forwarded_time": fmt_ts(context.get("originalSentTime")),
        "forwarded_thread": str(context.get("originalThreadId") or ""),
        "forwarded_message_id": _number(context.get("messageId")),
        "forwarded_conversation": "",
        "on_behalf_of": "; ".join(name for name, _ in behalf),
        "on_behalf_ids": "; ".join(filter(None, (identity for _, identity in behalf))),
    }


def wordless(message: Row) -> str:
    """Say why a message has no text."""
    return NO_WORDS if message["content"] else NO_TEXT


def plain_body(message: Row) -> str:
    """Give a message's text, or its system text, or a note that it has none."""
    return message["text"] or message["system"] or (wordless(message) if message["type"] else "")


def shown_body(message: Row) -> str:
    """Give the text to show for a message, with forwarding and on-behalf-of notes."""
    forwarded = message["forwarded_from"]
    body = plain_body(message)
    if not message["system"] and (message["text"] or forwarded):
        body = html_to_text(message["content"], forwarded=forwarded) or body
    if forwarded and FORWARD_OPEN.format(forwarded) not in body:
        body = f"{UNMARKED_FORWARD.format(forwarded)}\n{body}"
    if message["on_behalf_of"]:
        body = f"{ON_BEHALF.format(message['on_behalf_of'])}\n{body}"
    return body


def preview(last: Row, label: Callable[[str], str]) -> str:
    """Give the preview of a conversation's last message, with the same notes."""
    found = fields(last.get("properties"), last.get("content"), label)
    stored = last.get("preview")
    if not stored:
        return shown_body({**found, "content": last.get("content"), "text": html_to_text(last.get("content")), "system": "", "type": ""})
    marks = (
        ON_BEHALF.format(found["on_behalf_of"]) if found["on_behalf_of"] else "",
        FORWARD_OPEN.format(found["forwarded_from"]) if found["forwarded_from"] else "",
    )
    return " ".join(filter(None, (*marks, stored))) if any(marks) else stored


def complete_copies(rows: Iterable[Row]) -> None:
    """Fill forwarding and on-behalf-of details from a folded copy that has them."""
    for row in rows:
        for names in (("forwarded_from", "forwarded_from_id", "forwarded_time", "forwarded_thread", "forwarded_message_id"), ("on_behalf_of", "on_behalf_ids")):
            if row[names[0]]:
                continue
            donor = next((other for other in row.get("folded", []) if other[names[0]]), None)
            if donor:
                row.update({name: donor[name] for name in names})
                row["body"] = shown_body(row)
