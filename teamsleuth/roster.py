"""Works out who is in a conversation, from its member list or from the messages' senders."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

from teamsleuth.aliases import Row
from teamsleuth.util import clean_name, fmt_ts, html_to_text, loads_loose, parse_time

if TYPE_CHECKING:
    from teamsleuth.teamsmessages import Directory

NameOf = Callable[[str], str]
People = list[tuple[str, str]]

LISTED = "member list"
PARTIAL = "partial list"
SENDERS = "senders"
FROM_ID = "chat ID"
TITLE_PEOPLE = 4
NAME_ONLY = "name only: "
SELF_NOTE = " (the signed-in account)"
PERSON_FIELDS = (
    ("Created by (creator)", "threadProperties", "creator"),
    ("Added the signed-in account (addedBy)", "properties", "addedBy"),
)
TIME_FIELDS = (
    ("Signed-in account last joined (lastjoinat)", "threadProperties", "lastjoinat"),
    ("lastleaveat (meaning not verified)", "threadProperties", "lastleaveat"),
    ("sharehistorytime (meaning not verified)", "threadProperties", "sharehistorytime"),
    ("History cleared (clearHistoryTime)", "properties", "clearHistoryTime"),
)
TEXT_FIELDS = (
    ("Signed-in account's role (memberProperties.role)", "memberProperties", "role"),
    ("Description (description)", "threadProperties", "description"),
    ("Team name (spaceThreadTopic)", "threadProperties", "spaceThreadTopic"),
    ("Visibility (visibility)", "threadProperties", "visibility"),
    ("Sensitivity label (sensitivityLabelDisplayName)", "threadProperties", "sensitivityLabelDisplayName"),
    ("historydisclosed (meaning not verified)", "threadProperties", "historydisclosed"),
    ("alerts (meaning not verified)", "properties", "alerts"),
)
FLAG_FIELDS = (
    ("Favorite (favorite)", "properties", "favorite"),
    ("Followed (isfollowed)", "properties", "isfollowed"),
    ("Pinned (ispinned)", "properties", "ispinned"),
    ("Marked deleted (isDeleted)", "properties", "isDeleted"),
    ("Marked deleted (isdeleted)", "threadProperties", "isdeleted"),
)
UNSET_VALUES = (None, "", "0", 0)


def stored_flag(value: Any) -> bool:
    """Tell whether a stored flag says true."""
    return str(value).strip().lower() == "true"


def mapping(value: Any) -> dict[str, Any]:
    """Give the value if it is a dict, otherwise an empty dict."""
    return value if isinstance(value, dict) else {}


def listed_members(value: Any) -> dict[str, dict[str, Any]]:
    """Give the members stored in a conversation's record by lower-case ID."""
    members = mapping(value).get("members")
    found: dict[str, dict[str, Any]] = {}
    for item in members if isinstance(members, list) else []:
        if isinstance(item, dict) and item.get("id"):
            found.setdefault(str(item["id"]).lower(), item)
    return found


def member_total(value: Any) -> int | None:
    """Give the member count a conversation's record states, if any."""
    summary = mapping(value).get("rosterSummary")
    count = mapping(loads_loose(summary) if isinstance(summary, str) else summary).get("memberCount")
    return count if isinstance(count, int) else None


def member_name(ident: str, item: dict[str, Any], name_of: NameOf) -> str:
    """Give the best name known for a member."""
    return clean_name(name_of(ident) or str(item.get("friendlyName") or "") or ident)


def posted_by(messages: Iterable[Row]) -> dict[str, dict[str, Any]]:
    """Give the people who sent messages, busiest first, with the times of their messages."""
    found: dict[str, dict[str, Any]] = {}
    for message in sorted(messages, key=lambda item: not item["from_mri"]):
        sender = str(message["from_mri"] or "")
        name = clean_name(message["from_name"]) or sender
        if not name or sender == message["conversation_id"] or message["system"]:
            continue
        key = sender.lower()
        if not sender:
            same = [known for known, entry in found.items() if entry["id"] and entry["name"] == name]
            key = same[0] if len(same) == 1 else f"{NAME_ONLY}{name}"
        entry = found.setdefault(key, {"id": sender, "name": name, "messages": {}})
        when = (message["_time"], message["time"])
        entry["messages"][message["id"]] = min(when, entry["messages"].get(message["id"], when))
    return dict(sorted(found.items(), key=lambda pair: (-len(pair[1]["messages"]), pair[1]["name"], pair[0])))


def members_of(value: Any, direct_ids: Iterable[str] | None, messages: Iterable[Row], directory: Directory) -> tuple[str, People]:
    """Give where the people of a conversation come from, and the people."""
    if direct_ids is not None:
        return FROM_ID, [(ident, directory.label(ident)) for ident in direct_ids]
    listed = listed_members(value)
    if listed:
        total = member_total(value)
        return PARTIAL if total and total > len(listed) else LISTED, [(ident, member_name(ident, item, directory.name)) for ident, item in listed.items()]
    return SENDERS, [(entry["id"], entry["name"]) for entry in posted_by(messages).values()]


def column_text(source: str, people: People, total: int | None) -> str:
    """Describe the people of a conversation for a table column."""
    names = "; ".join(clean_name(name) for _, name in people)
    if source == PARTIAL:
        return f"Partial list ({len(people):,} of {total:,}): {names}"
    if source != SENDERS:
        return names
    counted = f" (record counts {total:,} members)" if total else ""
    if not people:
        return f"No member list stored{counted}" if counted else ""
    return f"Senders only{counted}: {names}"


def title_from(source: str, people: People, me: str | None, my_name: str | None) -> str:
    """Make a title for an untitled conversation from the other people in it."""
    others = [
        clean_name(name)
        for ident, name in people
        if not (me and ident.lower() == me.lower()) and not (my_name and clean_name(name) == clean_name(my_name))
    ] or [clean_name(name) for _, name in people]
    if not others:
        return ""
    text = "; ".join(others[:TITLE_PEOPLE])
    if source == SENDERS:
        return f"Senders: {text}"
    if len(others) > TITLE_PEOPLE:
        text += f"; +{len(others) - TITLE_PEOPLE:,} more"
    return f"Partial list: {text}" if source == PARTIAL else text


def _activity(entry: dict[str, Any] | None) -> dict[str, Any]:
    """Count a person's messages and give the first and last times."""
    times = sorted(entry["messages"].values()) if entry else []
    return {"count": len(times), "first": times[0][1] if times else "", "last": times[-1][1] if times else ""}


def facts(value: Any, name_of: NameOf, me: str) -> list[tuple[str, str]]:
    """List the facts a conversation's record states about itself."""
    found: list[tuple[str, str]] = []
    for title, section, field in PERSON_FIELDS:
        ident = str(mapping(mapping(value).get(section)).get(field) or "")
        if ident:
            found.append((title, f"{clean_name(name_of(ident) or ident)}{SELF_NOTE if ident.lower() == me.lower() else ''}"))
    for fields, shown in (
        (TIME_FIELDS, lambda stored: "" if stored in UNSET_VALUES else fmt_ts(stored)),
        (TEXT_FIELDS, lambda stored: "" if stored in UNSET_VALUES else html_to_text(str(stored)).strip()),
        (FLAG_FIELDS, lambda stored: "yes" if stored_flag(stored) else ""),
    ):
        for title, section, field in fields:
            text = shown(mapping(mapping(value).get(section)).get(field))
            if text:
                found.append((title, text))
    return found


def overview(value: Any, messages: Iterable[Row], name_of: NameOf, me: str) -> dict[str, Any]:
    """Give the members, the other senders and the facts of a conversation."""
    listed, posted = listed_members(value), posted_by(messages)
    members: list[dict[str, Any]] = []
    for ident, item in listed.items():
        shared = item.get("shareHistoryTime")
        members.append(
            {
                "name": member_name(ident, item, name_of) + (SELF_NOTE if ident == me.lower() else ""),
                "id": str(item["id"]),
                "role": str(item.get("role") or ""),
                "shared": "" if shared is None else fmt_ts(shared) if parse_time(shared) else str(shared),
                **_activity(posted.get(ident)),
            }
        )
    others = [
        {"name": entry["name"] + (SELF_NOTE if ident == me.lower() else ""), "id": entry["id"], **_activity(entry)}
        for ident, entry in posted.items()
        if ident not in listed
    ]
    return {"members": members, "others": others, "total": member_total(value), "facts": facts(value, name_of, me)}
