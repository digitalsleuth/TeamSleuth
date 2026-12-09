"""Reads the Teams client log files, both the text logs and the web client's JSON logs."""

import json
import os
import re
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from teamsleuth import credentials, log, reading, sources
from teamsleuth.aliases import Cancel, Progress, Row
from teamsleuth.idb import check_cancel
from teamsleuth.util import long_path, norm_path

LogLine = tuple[int, str, str, str, str, str, str]

LINE_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?[+-]\d{2}:\d{2}) (0x[0-9A-Fa-f]+) <(\w+)>\s+(.*)$"
)
COMPONENT_RE = re.compile(r"^([\w:.\[\]<>\-]+):\s(.*)$", re.S)
UTC_FORMAT = "%Y-%m-%d %H:%M:%S.%f"
BOMS = ((b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16"), (b"\xef\xbb\xbf", "utf-8-sig"))
SNIFF_BYTES = 4
WEB_LOG_START = b'{"logsArray"'
CANCEL_EVERY = 20000
LEVELS = ("ERR", "WARN", "INFO", "DBG")
WEB_LEVELS = {"error": "ERR", "warn": "WARN", "info": "INFO", "debug": "DBG"}
COLUMNS = ("Line", "Time (UTC)", "Time as written", "Thread", "Level", "Component", "Message")
TIMES_KEY = "Log file times"
TIME_NOTE = "Each log time is the clock time its line is written with, read as UTC. The UTC offset written after it is not applied."
OLD_CASE_NOTE = " This case was saved by an earlier version, which applied that offset and so showed log times late by its size."
CORRECTED_NOTE = " Log files that could be read again when the case was opened have had their stored times corrected."
NOT_CORRECTED = "LOG TIMES NOT CORRECTED:"
UNCORRECTED_NOTE = (
    f" {NOT_CORRECTED} one or more log files could not be read again (not embedded in the case, and not found unchanged where they were). "
    "Their first and last times, and any log events and Timeline entries made from them, are STILL LATE. Parse the source folders again. "
    "The program log (Help → View log…) names the files."
)


def detect_encoding(path: str | Path) -> str:
    """Work out a log file's text encoding from its first bytes."""
    with reading.whole(sources.resolve(path)) as handle:
        head = handle.read(SNIFF_BYTES)
    for bom, encoding in BOMS:
        if head.startswith(bom):
            return encoding
    return "utf-16-le" if len(head) >= 2 and head[0] and not head[1] else "utf-8"


def iter_lines(path: str | Path) -> Iterator[str]:
    """Give the lines of a log file without their line ends."""
    with reading.open_text(sources.resolve(path), encoding=detect_encoding(path), errors="replace", newline="") as handle:
        for text in handle:
            yield text.rstrip("\r\n")


def _utc(text: str) -> str:
    """Show a log time as written, read as UTC."""
    try:
        return datetime.fromisoformat(text[:-6]).strftime(UTC_FORMAT)[:-3]
    except ValueError:
        return text


def parse_line(line_no: int, text: str) -> LogLine | None:
    """Split a log line into its parts; None if it does not start a log entry."""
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


def level_of(stored: str) -> str:
    """Give a web client log level in the text log's terms."""
    return WEB_LEVELS.get(stored.lower(), stored)


def is_web_log(path: str | Path) -> bool:
    """Tell whether a log file is the web client's JSON log."""
    try:
        with reading.whole(sources.resolve(path)) as handle:
            return handle.read(len(WEB_LOG_START)) == WEB_LOG_START
    except OSError:
        return False


def _web_utc(text: Any) -> str:
    """Convert a web client log time to UTC text."""
    try:
        moment = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return ""
    return moment.astimezone(timezone.utc).strftime(UTC_FORMAT)[:-3] if moment.tzinfo else ""


def web_entries(path: str | Path) -> list[LogLine]:
    """Read the entries of a web client JSON log."""
    try:
        found = json.loads(reading.read_bytes(sources.resolve(path)))["logsArray"]
        if not isinstance(found, list):
            raise ValueError("logsArray is not a list")
    except (ValueError, KeyError, TypeError) as failure:
        log.skipped("Web client log could not be read", f"{path}: {type(failure).__name__}: {failure}")
        return []
    rows: list[LogLine] = []
    for number, entry in enumerate(found, 1):
        entry = entry if isinstance(entry, dict) else {"message": entry}
        written = str(entry.get("timeStamp") or "")
        message = entry.get("message")
        rows.append((number, _web_utc(written), written, "", str(entry.get("levelName") or entry.get("level") or ""), "", message if isinstance(message, str) else json.dumps(message, ensure_ascii=False)))
    return rows


def read_log(path: str | Path, cancel: Cancel | None = None) -> list[LogLine]:
    """Read all the entries of a log file."""
    if is_web_log(path):
        return web_entries(path)
    rows: list[LogLine] = []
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


def log_summary(path: str | Path) -> Row:
    """Give a log file's name, size, line count and first and last times."""
    path = Path(path)
    if is_web_log(path):
        rows = web_entries(path)
        times = sorted(row[1] for row in rows if row[1])
        return {
            "name": path.name,
            "path": norm_path(path),
            "size": os.path.getsize(long_path(path)),
            "lines": len(rows),
            "first": times[0] if times else "",
            "last": times[-1] if times else "",
            "tokens": sum(credentials.holds_token(row[-1]) for row in rows),
        }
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
        "size": os.path.getsize(long_path(path)),
        "lines": count,
        "first": _utc(first) if first else "",
        "last": _utc(last) if last else "",
    }


def search_logs(paths: list[str | Path], needle: str, regex: bool = False, case: bool = False, limit: int = 20000, progress: Progress | None = None, cancel: Cancel | None = None) -> list[tuple[Any, ...]]:
    """Search log files for text; give each match with its file name."""
    pattern = re.compile(needle if regex else re.escape(needle), 0 if case else re.IGNORECASE)
    results: list[tuple[Any, ...]] = []
    for number, path in enumerate(paths, 1):
        check_cancel(cancel)
        if progress:
            progress(f"Searching {Path(path).name}", number, len(paths))
        try:
            rows = read_log(path, cancel)
        except OSError as failure:
            log.warning("%s was not searched: %s", path, failure)
            continue
        for row in rows:
            if pattern.search(row[-1]) or pattern.search(row[5]):
                results.append((Path(path).name,) + row)
                if len(results) >= limit:
                    return results
    return results
