"""Reads a few kinds of event from the Teams desktop app's client logs: app starts and versions, Windows session changes and endings, and accounts added."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from teamsleuth import log, logs, profiles
from teamsleuth.aliases import Row
from teamsleuth.reading import PathLike
from teamsleuth.util import ts_key

if TYPE_CHECKING:
    from teamsleuth.discover import Artifact


INFO_KEY = "Client log events"
NOT_COLLECTED = "Not collected. This case was saved before log events were read, and the Log events table is empty for that reason. Parse the source folders again to list them."
NOT_FOUND = "No log file of the Teams desktop app was found, so the Log events table is empty."
READ_NOTE = (
    "Read {:,} Teams client log file(s): {:,} event(s). Only a few kinds of line are listed (app starts and versions, Windows session changes and endings, and accounts added); "
    "an event that is not listed may still have happened."
)
FILE_PREFIXES = ("MSTeams_", "Launcher_")
SESSION_CHANGE = "Windows session change"
SESSION_CODES = {
    0x1: "WTS_CONSOLE_CONNECT",
    0x2: "WTS_CONSOLE_DISCONNECT",
    0x3: "WTS_REMOTE_CONNECT",
    0x4: "WTS_REMOTE_DISCONNECT",
    0x5: "WTS_SESSION_LOGON",
    0x6: "WTS_SESSION_LOGOFF",
    0x7: "WTS_SESSION_LOCK",
    0x8: "WTS_SESSION_UNLOCK",
    0x9: "WTS_SESSION_REMOTE_CONTROL",
    0xA: "WTS_SESSION_CREATE",
    0xB: "WTS_SESSION_TERMINATE",
}
RULES = (
    ("WM_WTSSESSION_CHANGE", "SystemLockedObserver", re.compile(r"WM_WTSSESSION_CHANGE\b.*?\bwparam=0x(?P<code>[0-9a-fA-F]+)"), SESSION_CHANGE),
    ("WM_ENDSESSION", "DesktopAppLifecycle", re.compile(r"HandleEndSession received WM_ENDSESSION message"), "Windows session ending"),
    ("Clean application start", "IntentForStart", re.compile(r"Clean application start"), "Clean app start"),
    ("Account added", "auth::OneAuthCache::AddAccount", re.compile(r"Account added"), "Account added"),
    ("Current desktopAppVersion", "AppVersion", re.compile(r"Current desktopAppVersion:\s*[\d.]+"), "App version at launch"),
)


def _component(found: Any) -> str:
    """Give the name of the component that wrote a log line."""
    return str(found or "").strip("[] ")


def events_in(path: PathLike) -> Iterator[tuple[int, Any, str, str, Any]]:
    """Give the events in a log file as line number, time, writer, event and message."""
    for number, text in enumerate(logs.iter_lines(path), 1):
        if not any(marker in text for marker, *_ in RULES):
            continue
        parsed = logs.parse_line(number, text)
        if not parsed:
            continue
        _, moment, _, _, _, component, message = parsed
        for marker, writer, wording, event in RULES:
            found = wording.search(message) if marker in text else None
            if not found or _component(component) != writer:
                continue
            if event == SESSION_CHANGE:
                code = int(found["code"], 16)
                event = f"{SESSION_CHANGE}: {SESSION_CODES.get(code, 'unknown code')} (0x{code:X})"
            yield number, moment, writer, event, message
            break


def sort_time(moment: str) -> float:
    """Give the sort key of a log time."""
    return ts_key(moment.replace(" ", "T") + "+00:00")


def read(artifacts: Iterable[Artifact], owner: Callable[[str], Any] | None = None) -> tuple[list[Row], str]:
    """Read the events of the app's client logs into rows, with a note on what was read."""
    found = sorted((item for item in artifacts if item.kind == "log" and Path(item.path).name.startswith(FILE_PREFIXES)), key=lambda item: item.path.lower())
    if not found:
        return [], NOT_FOUND
    rows: list[Row]
    seen: set[Any]
    failed: list[str]
    rows, seen, failed = [], set(), []
    for artifact in found:
        try:
            for number, moment, component, event, message in events_in(artifact.path):
                label = owner(artifact.path) if owner else None
                if (label, moment, event, message) in seen:
                    continue
                seen.add((label, moment, event, message))
                row = {"time": moment, "_time": sort_time(moment), "event": event, "message": message, "component": component, "log": artifact.rel, "line": number, "path": artifact.path}
                if owner:
                    row[profiles.PROFILE] = label
                rows.append(row)
        except OSError as error:
            log.warning("Events in the log %s could not be read: %s", artifact.path, error)
            failed.append(f"{artifact.rel} ({error})")
    rows.sort(key=lambda row: (row["_time"], row["log"], row["line"]), reverse=True)
    return rows, READ_NOTE.format(len(found) - len(failed), len(rows)) + (f" COULD NOT BE READ: {'; '.join(failed)}." if failed else "")
