"""Builds the HTML shown for rows, records and conversations: detail panes, member lists, chat transcripts with message bubbles, and reaction emoji."""

from __future__ import annotations

import html
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from teamsleuth import zone
from teamsleuth.aliases import Row
from teamsleuth.attribution import wordless
from teamsleuth.idb import LOG_PAGE_FLAG, STITCHED_NOTE, STITCHED_STATE, UNUSED_FLAG, IdbRecord, from_firefox, from_safari, from_sqlite, shown_state, stitched
from teamsleuth.reactions import FOLLOW_KEY, NO_ONE, follow_entries, follow_kind, reaction_entries
from teamsleuth.util import FORWARD_BLOCK_RE, dumps, fmt_ts, html_to_text, safe_html, tail_path

Colors = Mapping[str, str]
Label = Callable[[Any], str]
Link = Callable[[Row], str]
Pairs = Iterable[tuple[str, Any]]
Columns = Iterable[tuple[str, str, Any]]
RAW_JSON_LIMIT = 30000
SENDER_COLUMNS = (("Name", "name"), ("Messages found", "count"), ("First (UTC)", "first"), ("Last (UTC)", "last"), ("ID", "id"))
MEMBER_COLUMNS = (("Name", "name"), ("Role", "role"), ("shareHistoryTime (UTC)", "shared"), *SENDER_COLUMNS[1:])
CELL_STYLE = "padding-right:14px;white-space:nowrap"
LIST_REMARK = "The list as the record stored it. It may not show who is in the chat now, or everyone who was ever in it."
NO_LIST_REMARK = "This record stores no member list."
FOUND_REMARK = "“Messages found” counts the messages in this case from that sender in this conversation and data source, not counting system notices. None found does not show that the person never posted."
FACTS_REMARK = "Only values the record holds are listed. The name in brackets is the field in the raw record."
TRANSCRIPT_LIMIT = 2500
BY_REMARK = "“By” comes from the record’s source user. In the samples used to build this program that was the person who reacted or mentioned; for other types it has not been checked."
PREVIEW_REMARK = "“Preview text” is stored in the notification. For reactions and mentions it quotes the message concerned; it is not a new message."
MISSING_REMARK = "This is not a message. Leftover index entries still name this thread, but neither its record nor any of its messages was found in this case. Other records can still mention its ID, such as lists of shared files and links; Search for the thread ID to find them. The entries do not show why the data is gone: deletion, the app’s own cache cleanup and unreadable files are all possible."
MISSING_TIME_REMARK = "“Time in thread ID” is read from the ID itself; in the samples used to build this program, every 13-digit message ID was within one second of that message’s arrival time. “Latest delivery” is the newest latestDeliveryTime these entries hold; on threads that still had their data, it was almost always the arrival time of the newest message."
MISSING_KEY_REMARK = "Values in the messageSearchKeys index are internal search keys, not message text."
MISSING_ENTRY_COLUMNS = (("Index", "index"), ("Time held (UTC)", "time"), ("Value as stored", "value"), ("LevelDB sequence", "seq"), ("Database file(s)", "files"), ("Folder", "folder"), ("Notes", "notes"))
MISSING_ENTRY_NOTES = (("removed", "later removed from the index"), ("obsolete", "only in obsolete files"), ("damaged", "read only from damaged files"), ("unverified", "failed its checksum"))
MISSING_ENTRY_LIMIT = 200
TIME_FIELD_SUFFIX = "Time"
ENTRY_FOLDER_PARTS = 3
LINK_REMARK = "A row here means the link was in a shared list or a cached message. It does not show that anyone opened it."
DOWNLOAD_REMARK = (
    "Recorded by the browser inside the Teams desktop app. It does not show who started the download or that the file is still there. "
    "“Marked opened” is the browser’s own flag: it does not say who or what opened the file, and “no” does not rule out opening it from its folder."
)
NO_ONE_REMARK = "“No one listed” means the record keeps a reaction’s name but no user. In a controlled test, removing a reaction left this. It does not say who removed it or when. For a “star” entry, what it means is not known."
FOLLOW_REMARK = "Teams stores this among a message’s reactions, but it is not a reaction. “Followed” and “Unfollowed” are how a controlled test read the stored values 1 and 0, for the signed-in account’s own actions only. It is also listed in Activity."
NO_FOLLOWER_REMARK = "The record keeps a follow entry with no one listed. This does not show that anyone unfollowed."
SAVED_REMARK = "“Saved” means the stored thread record has isRootSaved set. It gives no time of saving. A blank does not show the message was never saved, and saved replies within a thread are not read."
THREAD_FOLLOW_REMARK = "“Thread follow” is the followState on the stored thread record. In a controlled test of one thread, 1 went with following it and 3 with unfollowing it. A blank does not mean the thread is not followed."
MESSAGE_LINK = "message-row:"
MESSAGE_LINK_TIP = "Right-click to jump to this message in Messages"
FORWARD_REMARK = "Teams stored these forwarding details with the message. “From” is who forwarded it. The original message may not be in this case."
UNMARKED_PART = " (the message does not mark which part was forwarded)"
PRUNING_COLUMNS = (("Time (UTC)", "time"), ("Reason as stored", "reason"))
SIDE_GUTTER = 22
CORNER_RADIUS = 9
CHIP_RADIUS = 5
BUBBLE_FOOT = 3
GROUP_GAP = 10
CHIP_GAP = 4
FOCUS_ANCHOR = "focus"
FOCUS_MARK = f"<p align='{{side}}' style='margin:0;margin-top:{GROUP_GAP}px'><a name='{FOCUS_ANCHOR}'><span style='background-color:#ffd54f;color:#000000'><b>&nbsp;▶ Selected message&nbsp;</b></span></a></p>"
STATE_NOTES = {
    "historical": "earlier version (superseded)",
    "deleted": "deleted record (recovered from data still stored)",
    "tombstone": "deletion marker",
    "recovered": "a stored value read from a page that none of the rebuilt states holds: its place among the other versions is not known",
    "unverified": "decoded from data that failed its checksum or that a failed index points to, read from a log page that could not be checked or proven whole or from unused space in a page, or taken from a file that may since have been reused: it may be altered, wrong, or not belong to this database at all",
}
DEFAULT_COLORS = {
    "text": "#202020",
    "dim": "#707070",
    "accent": "#0078d7",
    "warn": "#b34700",
    "bad": "#c00000",
    "panel": "#f2f2f2",
    "bubble_other": "#ececf1",
    "bubble_me": "#dbe7fb",
    "chip": "#e1e6ef",
}
TONE_RE = re.compile(r"-tone([1-5])$")
HEX_RE = re.compile(r"^[0-9a-f]{4,6}$")
TONES = {"1": "\U0001F3FB", "2": "\U0001F3FC", "3": "\U0001F3FD", "4": "\U0001F3FE", "5": "\U0001F3FF"}
NAMED = {
    "like": "👍",
    "yes": "👍",
    "no": "👎",
    "heart": "❤️",
    "laugh": "😆",
    "surprised": "😮",
    "sad": "😢",
    "angry": "😠",
    "think": "🤔",
    "cry": "😭",
    "cool": "😎",
    "smile": "🙂",
    "rofl": "🤣",
    "giggle": "🤭",
    "swear": "🤬",
    "puke": "🤮",
    "unamused": "😒",
    "speechless": "😶",
    "blankface": "😶",
    "winktongueout": "😜",
    "smilingfacewithtear": "🥲",
    "faceholdingbacktears": "🥹",
    "dottedlineface": "🫥",
    "clappinghands": "👏",
    "salute": "🫡",
    "praying": "🙏",
    "ok": "👌",
    "hi": "👋",
    "handsinair": "🙌",
    "hearthands": "🫶",
    "fistbump": "👊",
    "pointupindex": "☝️",
    "crossedfingers": "🤞",
    "support": "🤝",
    "party": "🥳",
    "dance": "💃",
    "fire": "🔥",
    "star": "⭐",
    "sun": "☀️",
    "rain": "🌧️",
    "bee": "🐝",
    "sloth": "🦥",
    "poop": "💩",
    "seenoevil": "🙈",
    "headbang": "🤘",
    "computer": "💻",
    "redwine": "🍷",
    "manshrug": "🤷‍♂️",
    "manfirefighter": "👨‍🚒",
    "man_detective": "🕵️‍♂️",
    "personzombie": "🧟",
}


def esc(value: Any) -> str:
    """Escape a value for HTML, giving an empty text for None."""
    return html.escape("" if value is None else str(value))


def reaction_name(key: str | None) -> str:
    """Give the name of a reaction from its stored key."""
    key = key or ""
    tone = TONE_RE.search(key)
    base = TONE_RE.sub("", key)
    parts = base.split("_")
    named = len(parts) > 1 and all(HEX_RE.match(part) for part in parts[:-1])
    return (parts[-1] if named else base) + (f" (skin tone {tone.group(1)})" if tone else "")


def reaction_emoji(key: str | None) -> str:
    """Give the emoji for a reaction's stored key, or an empty text if it is not known."""
    key = key or ""
    tone = TONE_RE.search(key)
    base = TONE_RE.sub("", key)
    if base in NAMED:
        symbol = NAMED[base]
    else:
        parts = base.split("_")
        points: list[str] = []
        for part in parts[:-1] if len(parts) > 1 else []:
            if not HEX_RE.match(part) or int(part, 16) > 0x10FFFF:
                points = []
                break
            points.append(chr(int(part, 16)))
        symbol = "".join(points)
    if symbol and tone:
        first = symbol[0]
        symbol = first + TONES[tone.group(1)] + symbol[1:]
    return symbol


def cell(value: Any) -> str:
    """Give a value as text for a table cell."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else ""
    if isinstance(value, (list, tuple)):
        return "; ".join(str(item) for item in value)
    if isinstance(value, dict):
        return dumps(value, indent=None)
    return str(value)


def kv_table(pairs: Pairs, colors: Colors, markup: bool = False) -> str:
    """Build a table of names and values, leaving out the empty values."""
    rows = "".join(
        f"<tr><td style='color:{colors['dim']};padding-right:12px;white-space:nowrap' valign='top'>{esc(zone.title(key))}</td>"
        f"<td>{cell(value) if markup else esc(zone.convert(cell(value)))}</td></tr>"
        for key, value in pairs
        if cell(value) != ""
    )
    return f"<table cellspacing='0' cellpadding='2'>{rows}</table>"


def note_html(text: str | None, colors: Colors) -> str:
    """Build a note box, or nothing for an empty note."""
    if not text:
        return ""
    return (
        f"<div style='background:{colors['panel']};padding:6px;margin-bottom:6px'>"
        f"<b style='color:{colors['accent']}'>Note</b><br>{esc(text).replace(chr(10), '<br>')}</div>"
    )


def _storage_pairs(record: IdbRecord, *further: tuple[str, Any]) -> list[tuple[str, Any]]:
    """Give the names and values that say where in its files a record was found."""
    if from_firefox(record.files) or from_safari(record.files):
        if UNUSED_FLAG in record.flags:
            return [("Read from unused space; write-ahead log frame (0: the database file itself)", record.offset), ("Database file", record.files)]
        if LOG_PAGE_FLAG in record.flags:
            return [("Read from write-ahead log frame (0: the database file itself)", record.offset), ("Database file", record.files)]
        return [*((("Write-ahead log commit", record.seq),) if record.seq else ()), ("Database file", record.files)]
    if from_sqlite(record.files):
        if LOG_PAGE_FLAG in record.flags:
            return [("Read from write-ahead log frame (0: the database file itself)", record.offset), ("Database file", record.files)]
        return [("Write-ahead log commit (0: the database file itself)", record.seq), ("Database file", record.files)]
    return [("LevelDB sequence", record.seq), *further, ("LevelDB files", record.files)]


def provenance(row: Row, colors: Colors) -> str:
    """Build the provenance section of a row's raw record."""
    record = row.get("rec")
    if record is None:
        return ""
    pairs = [
        ("Record state", f"{STITCHED_STATE} — {STITCHED_NOTE}" if stitched(record) else f"{row.get('state', record.state)} — {STATE_NOTES.get(record.state, 'current record')}"),
        ("Found in", row.get("sources") or ""),
        *_storage_pairs(record),
        ("Flags", record.flags),
        ("Source database", record.source),
    ]
    return f"<h4 style='color:{colors['accent']}'>Provenance</h4>{kv_table(pairs, colors)}"


def raw_block(row: Row, colors: Colors) -> str:
    """Build the section that shows a row's raw record."""
    record = row.get("rec")
    if record is None:
        return ""
    text = dumps(record.value)
    if len(text) > RAW_JSON_LIMIT:
        text = f"{text[:RAW_JSON_LIMIT]}\n… truncated ({len(text)} characters) …"
    return f"<h4 style='color:{colors['accent']}'>Raw record</h4><pre>{esc(text)}</pre>"


def row_details(row: Row, columns: Columns, colors: Colors, body_html: str = "", extra: Pairs = ()) -> str:
    """Build the detail pane of a row: its columns, any extra details, provenance and raw record."""
    pairs = [(title, shown_state(row) if key == "state" else row.get(key)) for title, key, _ in columns] + list(extra)
    return (
        f"<div>{kv_table(pairs, colors)}</div>{body_html}{provenance(row, colors)}{raw_block(row, colors)}"
    )


def grid(columns: Sequence[tuple[str, str]], rows: Iterable[Row], colors: Colors) -> str:
    """Build a table with a header and one line per row."""
    head = "".join(f"<th align='left' style='color:{colors['dim']};{CELL_STYLE}'>{esc(zone.title(title))}</th>" for title, _ in columns)
    body = "".join(
        "<tr>" + "".join(f"<td valign='top' style='{CELL_STYLE}'>{esc(zone.convert(cell(row[key])))}</td>" for _, key in columns) + "</tr>"
        for row in rows
    )
    return f"<table cellspacing='0' cellpadding='2'><tr>{head}</tr>{body}</table>"


def _heading(text: str, colors: Colors) -> str:
    """Build a heading."""
    return f"<h4 style='color:{colors['accent']}'>{esc(text)}</h4>"


def _remark(text: str, colors: Colors) -> str:
    """Build a dimmed remark."""
    return f"<p style='color:{colors['dim']}'>{esc(text)}</p>"


def members_html(overview: Row, colors: Colors) -> str:
    """Build the member lists of a conversation."""
    members, others, total = overview["members"], overview["others"], overview["total"]
    html = _heading(f"Members in the conversation record ({len(members):,})" if members else "Members", colors)
    if members:
        shown = [column for column in MEMBER_COLUMNS if any(cell(row[column[1]]) != "" for row in members)]
        html += _remark(
            f"The record counts {total:,} members but lists only {len(members):,}." if total and total > len(members) else LIST_REMARK, colors
        ) + grid(shown, members, colors)
    else:
        html += _remark(NO_LIST_REMARK + (f" It counts {total:,} members." if total else ""), colors)
    if others:
        title = "Sent cached messages but not in the member list" if members else "Senders of cached messages"
        html += _heading(f"{title} ({len(others):,})", colors) + grid(SENDER_COLUMNS, others, colors)
    return html + (_remark(FOUND_REMARK, colors) if members or others else "")


def conversation_details(row: Row, columns: Columns, overview: Row, colors: Colors) -> str:
    """Build the detail pane of a conversation."""
    html = members_html(overview, colors)
    if overview["facts"]:
        html += _heading("About this conversation", colors) + kv_table(overview["facts"], colors) + _remark(FACTS_REMARK, colors)
    return html + _heading("Record details", colors) + row_details(row, columns, colors)


def notification_details(row: Row, columns: Columns, original: Row | None, colors: Colors) -> str:
    """Build the detail pane of a notification, with the message it points to."""
    html = _heading("Original message", colors)
    if original:
        html += kv_table(
            [("From", original["from_name"]), ("Forwarded from", original.get("forwarded_from")), ("On behalf of", original.get("on_behalf_of")), ("Time (UTC)", original["time"]), ("Message", original["body"]), ("State", shown_state(original))],
            colors,
        )
    else:
        html += _remark("The message this notification points to is not in this case.", colors)
    return row_details(row, columns, colors, _remark(f"{BY_REMARK} {PREVIEW_REMARK}", colors) + html)


def _whose_words(text: str) -> str:
    """Build a line saying whose words follow."""
    return f"<p><i><b>{esc(text)}</b></i></p>"


def _stored_html(message: Row, images: Any = None) -> str:
    """Give the stored HTML of a message, with notes on forwarding and on whose behalf it was sent."""
    body = safe_html(message["content"], images)
    if forwarded := message.get("forwarded_from"):
        label = _whose_words(f"Forwarded message from {forwarded}:")
        body, found = FORWARD_BLOCK_RE.subn(lambda match: match.group(0) + label, body)
        if not found:
            body = _whose_words(f"Forwarded message from {forwarded}{UNMARKED_PART}") + body
    if behalf := message.get("on_behalf_of"):
        body = _whose_words(f"Sent on behalf of {behalf}") + body
    return body


def _missing_entry(trace: Row) -> Row:
    """Give the row for an index entry that names a missing thread."""
    path = trace["path"] if isinstance(trace["path"], list) else [trace["path"]]
    value = trace["value"]
    return {
        "index": f"{trace['store']}: {' + '.join(path)}",
        "time": fmt_ts(next((value[number] for number, name in enumerate(path) if name.endswith(TIME_FIELD_SUFFIX)), None) if isinstance(value, list) and len(value) == len(path) else None),
        "value": dumps(value, indent=None),
        "seq": trace["seq"],
        "files": ", ".join(trace["files"]),
        "folder": tail_path(trace["folder"], ENTRY_FOLDER_PARTS),
        "notes": "; ".join(text for flag, text in MISSING_ENTRY_NOTES if trace.get(flag)),
    }


def missing_details(row: Row, columns: Columns, colors: Colors) -> str:
    """Build the detail pane of a missing thread."""
    html = _remark(MISSING_REMARK, colors) + _remark(f"{MISSING_TIME_REMARK} {MISSING_KEY_REMARK}", colors)
    html += _heading(f"Index entries naming this thread ({row['entry_count']:,})", colors)
    html += grid(MISSING_ENTRY_COLUMNS, [_missing_entry(trace) for trace in row["traces"][:MISSING_ENTRY_LIMIT]], colors)
    if row["entry_count"] > MISSING_ENTRY_LIMIT:
        html += _remark(f"{row['entry_count'] - MISSING_ENTRY_LIMIT:,} more entries are not shown.", colors)
    return row_details(row, columns, colors, html)


def link_details(row: Row, columns: Columns, colors: Colors) -> str:
    """Build the detail pane of a link."""
    extra = [("Time stored in the shared list (UTC)", row.get("list_time")), ("Address as the message holds it", row.get("message_url")), ("Name in the shared list", row.get("list_who"))]
    return row_details(row, columns, colors, _remark(LINK_REMARK, colors), extra)


def visit_details(row: Row, columns: Columns, colors: Colors) -> str:
    """Build the detail pane of a page visit."""
    return row_details(row, columns, colors, extra=[("Stored transition value", row["transition"]), ("Visit ID", row["visit_id"]), ("Also recorded in", row["also_in"])])


def sync_details(row: Row, columns: Columns, colors: Colors) -> str:
    """Build the detail pane of a sync history entry."""
    pruned = row["pruning_list"]
    body = _heading(f"Pruning jobs recorded ({len(pruned):,})", colors) + grid(PRUNING_COLUMNS, [{"time": when, "reason": reason} for when, reason in pruned], colors) if pruned else ""
    return row_details(row, columns, colors, body)


def download_details(row: Row, columns: Columns, colors: Colors) -> str:
    """Build the detail pane of a download."""
    extra = [
        ("Addresses followed, in order", row["url_chain"]),
        ("Referrer", row["referrer"]),
        ("Path while downloading", row["current_path"]),
        ("Download ID", row["guid"]),
        ("Danger type (as stored)", row["danger_type"]),
        ("Interrupt reason (as stored)", row["interrupt_reason"]),
        ("Also recorded in", row["also_in"]),
    ]
    return _remark(DOWNLOAD_REMARK, colors) + row_details(row, columns, colors, extra=extra)


def record_details(record: IdbRecord, colors: Colors) -> str:
    """Build the detail pane of a raw record."""
    pairs = [
        ("Source", record.source),
        ("Origin", record.origin),
        ("Database", record.database),
        ("Store", record.store),
        ("Key", record.key_text),
        ("Record state", f"{STITCHED_STATE} — {STITCHED_NOTE}" if stitched(record) else f"{record.state} — {STATE_NOTES.get(record.state, 'current record')}"),
        *_storage_pairs(record, ("File offset", record.offset)),
        ("Versions of this key", record.versions),
        ("Flags", record.flags),
        ("Blobs", [f"#{item['number']} {item['mime'] or ''} {item['size'] or ''}B {'present' if item['exists'] else 'missing'}" for item in record.blobs]),
        ("Decode error", record.error),
        ("Raw value (hex)", record.raw_preview),
    ]
    text = "" if record.value is None else dumps(record.value)
    if len(text) > RAW_JSON_LIMIT * 4:
        text = f"{text[: RAW_JSON_LIMIT * 4]}\n… truncated ({len(text)} characters) …"
    return f"{kv_table(pairs, colors)}<h4 style='color:{colors['accent']}'>Value</h4><pre>{esc(text)}</pre>"


def message_details(message: Row, columns: Columns, colors: Colors, label: Label = str, images: Any = None, extra_html: str = "") -> str:
    """Build the detail pane of a message, with its content, attachments, reactions and provenance."""
    attachments = ""
    if message["files"]:
        items = "".join(
            f"<li>{esc(item.get('fileName') or item.get('title'))} — "
            f"{esc((item.get('fileInfo') or {}).get('fileUrl') or item.get('objectUrl'))}</li>"
            for item in message["files"]
        )
        attachments = f"<h4 style='color:{colors['accent']}'>Attachments</h4><ul>{items}</ul>"
    body = _stored_html(message, images) if message["type"].startswith(("RichText", "Text")) and message["content"] else esc(message["system"] or message["body"])
    extra = [
        ("Links", message["links"]),
        ("Mentions", message["mentions"]),
        ("Client arrival (UTC)", message["client_time"]),
        ("Stored creator (not the author)", label(message["stored_creator"]) if message.get("stored_creator") else ""),
        ("Original author ID", message.get("forwarded_from_id")),
        ("Original conversation", message.get("forwarded_conversation")),
        ("Original conversation ID", message.get("forwarded_thread")),
        ("Original message ID", message.get("forwarded_message_id")),
        ("On behalf of (ID)", message.get("on_behalf_ids")),
    ]
    return (
        f"<div>{kv_table([(t, shown_state(message) if k == 'state' else message.get(k)) for t, k, _ in columns] + extra, colors)}</div>"
        f"{_remark(FORWARD_REMARK, colors) if message.get('forwarded_from') else ''}"
        f"{_remark(SAVED_REMARK, colors) if message.get('saved') else ''}"
        f"{_remark(THREAD_FOLLOW_REMARK, colors) if message.get('thread_follow') else ''}"
        f"<h4 style='color:{colors['accent']}'>Content</h4>"
        f"<div style='background:{colors['panel']};padding:8px'>{body}</div>"
        f"{extra_html}{attachments}{_reaction_list(message, colors, label)}{_follow_list(message, colors, label)}{provenance(message, colors)}{raw_block(message, colors)}"
    )


def _reaction_list(message: Row, colors: Colors, label: Label) -> str:
    """Build the list of the reactions to a message."""
    listed = reaction_entries(message["emotions"])
    if not listed:
        return ""
    lines = "".join(
        f"<li>{reaction_emoji(item.get('key'))} {esc(reaction_name(item.get('key')))}: {'; '.join(reactor_lines(item, label)) or NO_ONE}</li>" for item in listed
    )
    remark = "" if all(item.get("users") for item in listed) else _remark(NO_ONE_REMARK, colors)
    return f"<h4 style='color:{colors['accent']}'>Reactions</h4><ul>{lines}</ul>{remark}"


def _follow_list(message: Row, colors: Colors, label: Label) -> str:
    """Build the list of the follow entries of a message."""
    listed = follow_entries(message["emotions"])
    if not listed:
        return ""
    users = sorted((user for item in listed for user in item.get("users") or []), key=lambda user: user.get("time") or 0)
    lines = "".join(f"<li>{esc(' '.join(follow_kind(user)).strip())}: {reactor_lines({'users': [user]}, label)[0]}</li>" for user in users)
    shown = f"<ul>{lines}</ul>{_remark(FOLLOW_REMARK, colors)}" if lines else _remark(NO_FOLLOWER_REMARK, colors)
    return f"<h4 style='color:{colors['accent']}'>Thread follow</h4>{shown}"


def _state_tags(message: Row, colors: Colors) -> str:
    """Build the tags that show a message's state, edit and deletion."""
    tags = ""
    if message["state"] != "current":
        tags += f" <b style='color:{colors['bad'] if message['state'] == 'deleted' else colors['warn']}'>[{esc(shown_state(message))}]</b>"
    if message["edited"]:
        tags += f" <i>edited {esc(zone.convert(message['edited']))}</i>"
    if message["deleted"]:
        tags += f" <b style='color:{colors['bad']}'>deleted {esc(zone.convert(message['deleted']))}</b>"
    return tags


def reactor_lines(emotion: Row, label: Label) -> list[str]:
    """Give a line for each user who reacted, with the time."""
    users = sorted(emotion.get("users") or [], key=lambda user: user.get("time") or 0)
    return [f"{esc(label(user.get('mri')))} — {esc(zone.convert(fmt_ts(user.get('time'))))} {zone.suffix()}" for user in users]


def reaction_tooltip(emotion: Row, label: Label) -> str:
    """Build the tooltip of a reaction, listing who reacted."""
    symbol = reaction_emoji(emotion.get("key")) or ""
    count = len(emotion.get("users") or [])
    title = f"<b>{symbol} {esc(reaction_name(emotion.get('key')))}</b> — {count} reaction{'s' if count != 1 else ''}"
    return html.escape("<br>".join([title] + reactor_lines(emotion, label)), quote=True)


def _reaction_row(message: Row, side: str, colors: Colors, label: Label) -> str:
    """Build the row of reaction chips under a message."""
    cells: list[str] = []
    for number, emotion in enumerate(message["emotions"]):
        if not isinstance(emotion, dict) or not emotion.get("users") or emotion.get("key") == FOLLOW_KEY:
            continue
        symbol = reaction_emoji(emotion.get("key")) or esc(emotion.get("key"))
        count = len(emotion["users"])
        link = (
            f"<a href='reaction:{esc(message['id'])}:{number}' "
            f"title=\"{reaction_tooltip(emotion, label)}\" style='text-decoration:none;color:{colors['text']}'>"
            f"{symbol}{f'&nbsp;{count}' if count > 1 else ''}</a>"
        )
        cells.append(f"<td>{rounded_bubble(link, colors['chip'], 'left', colors['text'], CHIP_RADIUS)}</td>")
    if not cells:
        return ""
    return f"<table align='{side}' cellspacing='3' cellpadding='3' style='margin-top:{CHIP_GAP}px'><tr>{''.join(cells)}</tr></table>"


def _bubble_body(message: Row, colors: Colors, images: Any = None) -> str:
    """Build what goes inside a message bubble."""
    if message["content"] and message["type"].startswith(("RichText", "Text")):
        body = _stored_html(message, images)
        if "<img" not in body and not html_to_text(body):
            body = ""
    else:
        body = esc(message["body"])
    body = body or f"<i style='color:{colors.get('bubble_dim', colors['dim'])}'>{wordless(message)}</i>"
    if message["subject"]:
        body = f"<b>{esc(message['subject'])}</b><br>{body}"
    if message["files"]:
        body += "<br>📎 " + "; ".join(esc(item.get("fileName") or item.get("title")) for item in message["files"])
    return body


def rounded_bubble(body: str, fill: str, side: str, text_color: str, radius: int = CORNER_RADIUS) -> str:
    """Build a bubble with rounded corners around some HTML."""
    hex_fill = fill.lstrip("#")
    suffix = "" if radius == CORNER_RADIUS else f"/{radius}"

    tight = "font-size:1px;line-height:1px"

    def corner(name: str) -> str:
        """Build the cell for one corner of the bubble."""
        return (
            f"<td width='{radius}' height='{radius}' style='{tight}'>"
            f"<img src='bubble://{name}/{hex_fill}{suffix}' width='{radius}' height='{radius}' style='vertical-align:top'></td>"
        )

    edge = f"<td bgcolor='{fill}' height='{radius}' style='{tight}'></td>"
    pad = f"<td bgcolor='{fill}' width='{radius}' style='{tight}'></td>"
    return (
        f"<table align='{side}' cellspacing='0' cellpadding='0' style='margin-top:2px'>"
        f"<tr>{corner('tl')}{edge}{corner('tr')}</tr>"
        f"<tr>{pad}<td bgcolor='{fill}' style='color:{text_color};padding-bottom:{BUBBLE_FOOT}px'>{body}</td>{pad}</tr>"
        f"<tr>{corner('bl')}{edge}{corner('br')}</tr></table>"
    )


def _message_number(message: Row, colors: Colors, link: Link | None) -> str:
    """Build the message number, as a link if there is one."""
    text = f"message {esc(message['id'])}"
    if not link:
        return text
    return f"<a href='{esc(link(message))}' title='{MESSAGE_LINK_TIP}' style='text-decoration:none;color:{colors['dim']}'>{text}</a>"


def _chat_message(message: Row, mine: bool, colors: Colors, label: Label, images: Any = None, link: Link | None = None) -> str:
    """Build a message in a chat transcript, as a bubble with its header and reactions."""
    side = "right" if mine else "left"
    fill = colors["bubble_me"] if mine else colors["bubble_other"]
    header = (
        f"<p align='{side}' style='margin:0;margin-top:{GROUP_GAP}px'><b>{esc(message['from_name'])}</b> "
        f"<span style='color:{colors['dim']}'>{esc(zone.convert(message['time']))} · {_message_number(message, colors, link)}</span>"
        f"<span style='color:{colors['dim']}'>{_state_tags(message, colors)}</span></p>"
    )
    bubble = rounded_bubble(f"<div>{_bubble_body(message, colors, images)}</div>", fill, side, colors["text"])
    inner = f"{header}{bubble}{_reaction_row(message, side, colors, label)}"
    cells = f"<td align='{side}'>{inner}</td>"
    spacer = f"<td width='{SIDE_GUTTER}%'></td>"
    return f"<table width='100%' cellspacing='0' cellpadding='0'><tr>{spacer + cells if mine else cells + spacer}</tr></table>"


def transcript_html(
    messages: Sequence[Row], title: str, colors: Colors, limit: int = TRANSCRIPT_LIMIT, me: str = "", conversation_id: str = "", label: Label = str, images: Any = None, focus: Row | None = None, link: Link | None = None, note: str = ""
) -> str:
    """Build the chat transcript of a conversation, showing the latest messages or those around the selected one."""
    start = max(0, len(messages) - limit) if limit else 0
    position = next((number for number, message in enumerate(messages) if message is focus), None)
    if position is not None and position < start:
        start = max(0, position - limit // 2)
    shown = messages[start : start + limit] if limit else messages
    parts = [f"<h3 style='margin-bottom:0'>{esc(title)}</h3>"]
    if conversation_id:
        parts.append(f"<p style='margin:0;color:{colors['dim']}'>Conversation ID: {esc(conversation_id)}</p>")
    parts.append(f"<p style='margin:0;color:{colors['dim']}'>{esc(zone.note())}</p>")
    if note:
        parts.append(f"<p style='margin:0;color:{colors['dim']}'><b>{esc(note)}</b></p>")
    if len(shown) < len(messages):
        which = f"the latest {len(shown)}" if start + len(shown) == len(messages) else f"messages {start + 1}–{start + len(shown)} (around the selected one)"
        parts.append(f"<p style='color:{colors['dim']}'>Showing {which} of {len(messages)} messages — export the transcript for the full conversation.</p>")
    for message in shown:
        if message is focus:
            parts.append(FOCUS_MARK.format(side="center" if message["system"] else "right" if me and message["from_mri"] == me else "left"))
        if message["system"]:
            parts.append(
                f"<p align='center' style='margin:10px 0 2px 0;color:{colors['dim']}'><i>{esc(message['system'])}</i><br>"
                f"{esc(zone.convert(message['time']))} · {_message_number(message, colors, link)}{_state_tags(message, colors)}</p>"
            )
        else:
            parts.append(_chat_message(message, bool(me) and message["from_mri"] == me, colors, label, images, link))
    return "".join(parts)


def transcript_text(messages: Iterable[Row], title: str) -> str:
    """Build the plain text transcript of a conversation."""
    lines = [title, "=" * len(title), zone.note(), ""]
    for message in messages:
        flags = "" if message["state"] == "current" else f" [{shown_state(message)}]"
        flags += "".join(f" ({what} {zone.convert(message[what])})" for what in ("edited", "deleted") if message[what])
        lines.append(f"[{zone.convert(message['time'])}] {message['from_name']}{flags}: {message['body']}")
        if message["files_text"]:
            lines.append(f"    attachments: {message['files_text']}")
    return "\n".join(lines)
