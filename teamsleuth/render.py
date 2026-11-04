import html
import re

from teamsleuth import zone
from teamsleuth.util import dumps, fmt_ts, safe_html

RAW_JSON_LIMIT = 30000
TRANSCRIPT_LIMIT = 2500
SIDE_GUTTER = 22
CORNER_RADIUS = 9
CHIP_RADIUS = 5
GROUP_GAP = 10
CHIP_GAP = 4
STATE_NOTES = {
    "historical": "earlier version (superseded)",
    "deleted": "deleted record (recovered from LevelDB)",
    "tombstone": "deletion marker",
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
    "chip": "#ffffff",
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
    "follow": "👣",
    "manshrug": "🤷‍♂️",
    "manfirefighter": "👨‍🚒",
    "man_detective": "🕵️‍♂️",
    "personzombie": "🧟",
}


def esc(value):
    return html.escape("" if value is None else str(value))


def reaction_name(key):
    key = key or ""
    tone = TONE_RE.search(key)
    base = TONE_RE.sub("", key)
    parts = base.split("_")
    named = len(parts) > 1 and all(HEX_RE.match(part) for part in parts[:-1])
    return (parts[-1] if named else base) + (f" (skin tone {tone.group(1)})" if tone else "")


def reaction_emoji(key):
    key = key or ""
    tone = TONE_RE.search(key)
    base = TONE_RE.sub("", key)
    if base in NAMED:
        symbol = NAMED[base]
    else:
        parts = base.split("_")
        points = []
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


def cell(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else ""
    if isinstance(value, (list, tuple)):
        return "; ".join(str(item) for item in value)
    if isinstance(value, dict):
        return dumps(value, indent=None)
    return str(value)


def kv_table(pairs, colors):
    rows = "".join(
        f"<tr><td style='color:{colors['dim']};padding-right:12px;white-space:nowrap' valign='top'>{esc(zone.title(key))}</td>"
        f"<td>{esc(zone.convert(cell(value)))}</td></tr>"
        for key, value in pairs
        if cell(value) != ""
    )
    return f"<table cellspacing='0' cellpadding='2'>{rows}</table>"


def note_html(text, colors):
    if not text:
        return ""
    return (
        f"<div style='background:{colors['panel']};padding:6px;margin-bottom:6px'>"
        f"<b style='color:{colors['accent']}'>Note</b><br>{esc(text).replace(chr(10), '<br>')}</div>"
    )


def provenance(row, colors):
    record = row.get("rec")
    if record is None:
        return ""
    pairs = [
        ("Record state", f"{row.get('state', record.state)} — {STATE_NOTES.get(record.state, 'current record')}"),
        ("Found in", row.get("sources") or ""),
        ("LevelDB sequence", record.seq),
        ("LevelDB files", record.files),
        ("Flags", record.flags),
        ("Source database", record.source),
    ]
    return f"<h4 style='color:{colors['accent']}'>Provenance</h4>{kv_table(pairs, colors)}"


def raw_block(row, colors):
    record = row.get("rec")
    if record is None:
        return ""
    text = dumps(record.value)
    if len(text) > RAW_JSON_LIMIT:
        text = f"{text[:RAW_JSON_LIMIT]}\n… truncated ({len(text)} characters) …"
    return f"<h4 style='color:{colors['accent']}'>Raw record</h4><pre>{esc(text)}</pre>"


def row_details(row, columns, colors, body_html="", extra=()):
    pairs = [(title, row.get(key)) for title, key, _ in columns] + list(extra)
    return (
        f"<div>{kv_table(pairs, colors)}</div>{body_html}{provenance(row, colors)}{raw_block(row, colors)}"
    )


def record_details(record, colors):
    pairs = [
        ("Source", record.source),
        ("Origin", record.origin),
        ("Database", record.database),
        ("Store", record.store),
        ("Key", record.key_text),
        ("Record state", f"{record.state} — {STATE_NOTES.get(record.state, 'current record')}"),
        ("LevelDB sequence", record.seq),
        ("File offset", record.offset),
        ("Found in files", record.files),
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


def message_details(message, columns, colors, label=str, images=None, extra_html=""):
    attachments = ""
    if message["files"]:
        items = "".join(
            f"<li>{esc(item.get('fileName') or item.get('title'))} — "
            f"{esc((item.get('fileInfo') or {}).get('fileUrl') or item.get('objectUrl'))}</li>"
            for item in message["files"]
        )
        attachments = f"<h4 style='color:{colors['accent']}'>Attachments</h4><ul>{items}</ul>"
    reactions = ""
    if message["emotions"]:
        lines = "".join(
            f"<li>{reaction_emoji(item.get('key'))} {esc(reaction_name(item.get('key')))}: " + "; ".join(reactor_lines(item, label)) + "</li>"
            for item in message["emotions"]
            if isinstance(item, dict)
        )
        reactions = f"<h4 style='color:{colors['accent']}'>Reactions</h4><ul>{lines}</ul>"
    body = safe_html(message["content"], images) if message["type"].startswith(("RichText", "Text")) and message["content"] else esc(message["system"] or message["body"])
    extra = [("Links", message["links"]), ("Mentions", message["mentions"]), ("Client arrival (UTC)", message["client_time"])]
    return (
        f"<div>{kv_table([(t, message.get(k)) for t, k, _ in columns] + extra, colors)}</div>"
        f"<h4 style='color:{colors['accent']}'>Content</h4>"
        f"<div style='background:{colors['panel']};padding:8px'>{body}</div>"
        f"{extra_html}{attachments}{reactions}{provenance(message, colors)}{raw_block(message, colors)}"
    )


def _state_tags(message, colors):
    tags = ""
    if message["state"] != "current":
        tags += f" <b style='color:{colors['bad'] if message['state'] == 'deleted' else colors['warn']}'>[{esc(message['state'])}]</b>"
    if message["edited"]:
        tags += f" <i>edited {esc(zone.convert(message['edited']))}</i>"
    if message["deleted"]:
        tags += f" <b style='color:{colors['bad']}'>deleted {esc(zone.convert(message['deleted']))}</b>"
    return tags


def reactor_lines(emotion, label):
    users = sorted(emotion.get("users") or [], key=lambda user: user.get("time") or 0)
    return [f"{esc(label(user.get('mri')))} — {esc(zone.convert(fmt_ts(user.get('time'))))} {zone.suffix()}" for user in users]


def reaction_tooltip(emotion, label):
    symbol = reaction_emoji(emotion.get("key")) or ""
    count = len(emotion.get("users") or [])
    title = f"<b>{symbol} {esc(reaction_name(emotion.get('key')))}</b> — {count} reaction{'s' if count != 1 else ''}"
    return html.escape("<br>".join([title] + reactor_lines(emotion, label)), quote=True)


def _reaction_row(message, side, colors, label):
    cells = []
    for number, emotion in enumerate(message["emotions"]):
        if not isinstance(emotion, dict) or not emotion.get("users"):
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


def _bubble_body(message, colors, images=None):
    if message["content"] and message["type"].startswith(("RichText", "Text")):
        body = safe_html(message["content"], images)
    else:
        body = esc(message["body"])
    body = body or f"<i style='color:{colors['dim']}'>(no content cached)</i>"
    if message["subject"]:
        body = f"<b>{esc(message['subject'])}</b><br>{body}"
    if message["files"]:
        body += "<br>📎 " + "; ".join(esc(item.get("fileName") or item.get("title")) for item in message["files"])
    return body


def rounded_bubble(body, fill, side, text_color, radius=CORNER_RADIUS):
    hex_fill = fill.lstrip("#")
    suffix = "" if radius == CORNER_RADIUS else f"/{radius}"

    tight = "font-size:1px;line-height:1px"

    def corner(name):
        return (
            f"<td width='{radius}' height='{radius}' style='{tight}'>"
            f"<img src='bubble://{name}/{hex_fill}{suffix}' width='{radius}' height='{radius}' style='vertical-align:top'></td>"
        )

    edge = f"<td bgcolor='{fill}' height='{radius}' style='{tight}'></td>"
    pad = f"<td bgcolor='{fill}' width='{radius}' style='{tight}'></td>"
    return (
        f"<table align='{side}' cellspacing='0' cellpadding='0' style='margin-top:2px'>"
        f"<tr>{corner('tl')}{edge}{corner('tr')}</tr>"
        f"<tr>{pad}<td bgcolor='{fill}' style='color:{text_color}'>{body}</td>{pad}</tr>"
        f"<tr>{corner('bl')}{edge}{corner('br')}</tr></table>"
    )


def _chat_message(message, mine, colors, label, images=None):
    side = "right" if mine else "left"
    fill = colors["bubble_me"] if mine else colors["bubble_other"]
    header = (
        f"<p align='{side}' style='margin:0;margin-top:{GROUP_GAP}px'><b>{esc(message['from_name'])}</b> "
        f"<span style='color:{colors['dim']}'>{esc(zone.convert(message['time']))} · message {esc(message['id'])}</span>"
        f"<span style='color:{colors['dim']}'>{_state_tags(message, colors)}</span></p>"
    )
    bubble = rounded_bubble(f"<div>{_bubble_body(message, colors, images)}</div>", fill, side, colors["text"])
    inner = f"{header}{bubble}{_reaction_row(message, side, colors, label)}"
    cells = f"<td align='{side}'>{inner}</td>"
    spacer = f"<td width='{SIDE_GUTTER}%'></td>"
    return f"<table width='100%' cellspacing='0' cellpadding='0'><tr>{spacer + cells if mine else cells + spacer}</tr></table>"


def transcript_html(messages, title, colors, limit=TRANSCRIPT_LIMIT, me="", conversation_id="", label=str, images=None):
    shown = messages[-limit:] if limit else messages
    parts = [f"<h3 style='margin-bottom:0'>{esc(title)}</h3>"]
    if conversation_id:
        parts.append(f"<p style='margin:0;color:{colors['dim']}'>Conversation ID: {esc(conversation_id)}</p>")
    parts.append(f"<p style='margin:0;color:{colors['dim']}'>{esc(zone.note())}</p>")
    if len(shown) < len(messages):
        parts.append(f"<p style='color:{colors['dim']}'>Showing the latest {len(shown)} of {len(messages)} messages — export the transcript for the full conversation.</p>")
    for message in shown:
        if message["system"]:
            parts.append(
                f"<p align='center' style='margin:10px 0 2px 0;color:{colors['dim']}'><i>{esc(message['system'])}</i><br>"
                f"{esc(zone.convert(message['time']))}{_state_tags(message, colors)}</p>"
            )
        else:
            parts.append(_chat_message(message, bool(me) and message["from_mri"] == me, colors, label, images))
    return "".join(parts)


def transcript_text(messages, title):
    lines = [title, "=" * len(title), zone.note(), ""]
    for message in messages:
        flags = "" if message["state"] == "current" else f" [{message['state']}]"
        lines.append(f"[{zone.convert(message['time'])}] {message['from_name']}{flags}: {message['body']}")
        if message["files_text"]:
            lines.append(f"    attachments: {message['files_text']}")
    return "\n".join(lines)
