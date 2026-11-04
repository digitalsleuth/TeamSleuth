import functools
import json
import re
from datetime import datetime, timedelta, timezone

UTC, LOCAL, FIXED = "utc", "local", "fixed"
STAMP_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})(\.\d+)?$")
MARK = "(UTC)"
MINUTES_PER_HOUR = 60
OFFSETS = tuple(sorted({*range(-12 * MINUTES_PER_HOUR, 14 * MINUTES_PER_HOUR + 1, 30), 345, 525, 765}))
CACHE_SIZE = 1 << 16
state = {"mode": UTC, "minutes": 0}


def set_zone(mode, minutes=0):
    if mode not in (UTC, LOCAL, FIXED):
        mode = UTC
    state["mode"], state["minutes"] = mode, int(minutes) if mode == FIXED else 0
    _convert.cache_clear()


def dump():
    return json.dumps(state)


def load(text):
    try:
        saved = json.loads(text)
        set_zone(saved.get("mode", UTC), saved.get("minutes", 0))
    except (ValueError, AttributeError, TypeError):
        set_zone(UTC)


def offset_text(minutes):
    sign = "-" if minutes < 0 else "+"
    return f"UTC{sign}{abs(minutes) // MINUTES_PER_HOUR:02d}:{abs(minutes) % MINUTES_PER_HOUR:02d}"


def machine_offset():
    return offset_text(round(datetime.now().astimezone().utcoffset().total_seconds() / 60))


def suffix():
    return {UTC: "UTC", LOCAL: "local", FIXED: offset_text(state["minutes"])}[state["mode"]]


def name():
    if state["mode"] == LOCAL:
        return f"this computer's local time (now {machine_offset()})"
    return suffix()


def title(text):
    return text if state["mode"] == UTC else text.replace(MARK, f"({suffix()})")


def note():
    return "All times are UTC." if state["mode"] == UTC else f"All times are shown in {name()}."


@functools.lru_cache(maxsize=CACHE_SIZE)
def _convert(text, mode, minutes):
    found = STAMP_RE.match(text)
    if not found:
        return text
    year, month, day, hour, minute, second = (int(part) for part in found.groups()[:6])
    try:
        moment = datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)
        moment = moment.astimezone() if mode == LOCAL else moment + timedelta(minutes=minutes)
    except (ValueError, OverflowError, OSError):
        return text
    return f"{moment:%Y-%m-%d %H:%M:%S}{found.group(7) or ''}"


def to_utc(text):
    found = STAMP_RE.match(text)
    if state["mode"] == UTC or not found:
        return text
    year, month, day, hour, minute, second = (int(part) for part in found.groups()[:6])
    try:
        moment = datetime(year, month, day, hour, minute, second)
        moment = moment.astimezone(timezone.utc) if state["mode"] == LOCAL else moment - timedelta(minutes=state["minutes"])
    except (ValueError, OverflowError, OSError):
        return text
    return f"{moment:%Y-%m-%d %H:%M:%S}{found.group(7) or ''}"


def convert(text):
    if state["mode"] == UTC or not isinstance(text, str) or not text[:1].isdigit():
        return text
    return _convert(text, state["mode"], state["minutes"])
