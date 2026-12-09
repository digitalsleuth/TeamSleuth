"""The program's log: kept in memory, and written beside the case file once one is open."""

import collections
import logging
import os
import platform
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from teamsleuth import __appname__

NAME = "teamsleuth"
SUFFIX = ".log"
FORMAT = "%(asctime)s UTC  %(levelname)-7s %(message)s"
MAX_BYTES = 5 * 1024 * 1024
BACKUPS = 2
RECENT_LINES = 5000
SAMPLE_LIMIT = 20
READ_LIMIT = 2 * 1024 * 1024
FALLBACK_FOLDER = ("digitalsleuth", "teamsleuth", "logs")

logger = logging.getLogger(NAME)
info, warning, error, exception = logger.info, logger.warning, logger.error, logger.exception
state: dict[str, Any] = {"path": "", "handler": None, "setup": False}
recent: collections.deque[str] = collections.deque(maxlen=RECENT_LINES)
pending: list[str] = []
counts: collections.Counter[str] = collections.Counter()
lock = threading.Lock()


class MemoryHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        """Keep the formatted line in memory, and hold it until a log file exists."""
        line = self.format(record)
        with lock:
            recent.append(line)
            if state["handler"] is None:
                pending.append(line)


def setup() -> None:
    """Set up the logger once, with the in-memory handler."""
    if state["setup"]:
        return
    state["setup"] = True
    logger.setLevel(logging.INFO)
    logger.propagate = False
    formatter = logging.Formatter(FORMAT)
    formatter.converter = time.gmtime
    handler = MemoryHandler()
    handler.setFormatter(formatter)
    logger.addHandler(handler)


def path() -> str:
    """Give the path of the log file in use."""
    return state["path"]


def fallback(name: str) -> Path:
    """Give a log path in the user's application data folder."""
    return Path(os.environ.get("APPDATA") or Path.home()).joinpath(*FALLBACK_FOLDER, name)


def attach(case_path: str | Path) -> str:
    """Write the log beside the case file; give the log's path, or nothing if none could be made."""
    detach(keep_recent=True)
    wanted = Path(case_path).with_name(Path(case_path).name + SUFFIX)
    problems: list[str] = []
    for candidate in (wanted, fallback(wanted.name)):
        try:
            candidate.parent.mkdir(parents=True, exist_ok=True)
            handler: Any = RotatingFileHandler(candidate, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8")
        except OSError as failure:
            problems.append(f"{candidate}: {failure}")
            continue
        formatter = logging.Formatter(FORMAT)
        formatter.converter = time.gmtime
        handler.setFormatter(formatter)
        with lock:
            earlier = list(pending)
            pending.clear()
            state["handler"], state["path"] = handler, str(candidate)
            logger.addHandler(handler)
        info("==== %s — log opened for the case file %s", __appname__, case_path)
        info("Python %s on %s", platform.python_version(), platform.platform())
        if candidate != wanted:
            warning("The folder of the case file could not be used for the log (%s); this log is kept here instead", problems[0])
        if earlier:
            handler.stream.write("---- messages from before this log file was created ----\n")
            handler.stream.writelines(f"{line}\n" for line in earlier)
            handler.stream.flush()
        return str(candidate)
    warning("No log file could be created for %s: %s", case_path, "; ".join(problems))
    return ""


def forget() -> None:
    """Drop the lines kept in memory."""
    with lock:
        pending.clear()
        recent.clear()
        counts.clear()


def detach(keep_recent: bool = False) -> None:
    """Stop writing to the log file."""
    with lock:
        handler, state["handler"], state["path"] = state["handler"], None, ""
        if not keep_recent:
            recent.clear()
    if handler is not None:
        logger.removeHandler(handler)
        handler.close()


def text() -> str:
    """Give the end of the log file, or the lines kept in memory."""
    location = state["path"]
    if location and os.path.exists(location):
        with open(location, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - READ_LIMIT))
            return handle.read().decode("utf-8", "replace").replace("\r\n", "\n")
    with lock:
        return "\n".join(recent)


def skipped(category: str, detail: str) -> None:
    """Log something that was skipped, listing only the first few of each kind."""
    with lock:
        counts[category] += 1
        number = counts[category]
    if number <= SAMPLE_LIMIT:
        warning("%s: %s", category, detail)
    elif number == SAMPLE_LIMIT + 1:
        warning("%s: more of these follow; they are counted but not listed one by one", category)


def summarize() -> None:
    """Log the totals of the kinds that had more than the listed few."""
    with lock:
        totals = [(category, number) for category, number in counts.items() if number > SAMPLE_LIMIT]
        counts.clear()
    for category, number in totals:
        warning("%s: %s in total", category, f"{number:,}")
