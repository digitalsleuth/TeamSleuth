import re
from datetime import datetime, timezone
from pathlib import Path

from teamsleuth import sources
from teamsleuth.idb import check_cancel
from teamsleuth.util import norm_path

LINE_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?[+-]\d{2}:\d{2}) (0x[0-9A-Fa-f]+) <(\w+)>\s+(.*)$"
)
COMPONENT_RE = re.compile(r"^([\w:.\[\]<>\-]+):\s(.*)$", re.S)
UTC_FORMAT = "%Y-%m-%d %H:%M:%S.%f"
BOMS = ((b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16"), (b"\xef\xbb\xbf", "utf-8-sig"))
SNIFF_BYTES = 4
CANCEL_EVERY = 20000
LEVELS = ("ERR", "WARN", "INFO", "DBG")
COLUMNS = ("Line", "Time (UTC)", "Local time", "Thread", "Level", "Component", "Message")


def detect_encoding(path):
    with open(sources.resolve(path), "rb") as handle:
        head = handle.read(SNIFF_BYTES)
    for bom, encoding in BOMS:
        if head.startswith(bom):
            return encoding
    return "utf-16-le" if len(head) >= 2 and head[0] and not head[1] else "utf-8"


def iter_lines(path):
    with open(sources.resolve(path), encoding=detect_encoding(path), errors="replace", newline="") as handle:
        for text in handle:
            yield text.rstrip("\r\n")


def _utc(text):
    try:
        return datetime.fromisoformat(text).astimezone(timezone.utc).strftime(UTC_FORMAT)[:-3]
    except ValueError:
        return text


def parse_line(line_no, text):
    match = LINE_RE.match(text)
    if not match:
        return None
    local, thread, level, message = match.groups()
    component = COMPONENT_RE.match(message)
    if component:
        message = component.group(2)
    return (
        line_no,
        _utc(local),
        local,
        thread,
        level,
        component.group(1) if component else "",
        message,
    )


def read_log(path, cancel=None):
    rows = []
    for line_no, text in enumerate(iter_lines(path), 1):
        if line_no % CANCEL_EVERY == 0:
            check_cancel(cancel)
        row = parse_line(line_no, text)
        if row:
            rows.append(row)
        elif rows and rows[-1][1]:
            last = rows[-1]
            rows[-1] = last[:-1] + (f"{last[-1]}\n{text}",)
        else:
            rows.append((line_no, "", "", "", "", "", text))
    return rows


def log_summary(path):
    path = Path(path)
    first = last = ""
    count = 0
    for count, text in enumerate(iter_lines(path), 1):
        if text[:2].isdigit():
            match = LINE_RE.match(text)
            if match:
                last = match.group(1)
                first = first or last
    return {
        "name": path.name,
        "path": norm_path(path),
        "size": path.stat().st_size,
        "lines": count,
        "first": _utc(first) if first else "",
        "last": _utc(last) if last else "",
    }


def search_logs(paths, needle, regex=False, case=False, limit=20000, progress=None, cancel=None):
    pattern = re.compile(needle if regex else re.escape(needle), 0 if case else re.IGNORECASE)
    results = []
    for number, path in enumerate(paths, 1):
        check_cancel(cancel)
        if progress:
            progress(f"Searching {Path(path).name}", number, len(paths))
        for row in read_log(path, cancel):
            if pattern.search(row[-1]) or pattern.search(row[5]):
                results.append((Path(path).name,) + row)
                if len(results) >= limit:
                    return results
    return results
