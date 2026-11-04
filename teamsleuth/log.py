import collections
import logging
import os
import platform
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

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
state = {"path": "", "handler": None, "setup": False}
recent = collections.deque(maxlen=RECENT_LINES)
pending = []
counts = collections.Counter()
lock = threading.Lock()


class MemoryHandler(logging.Handler):
    def emit(self, record):
        line = self.format(record)
        with lock:
            recent.append(line)
            if state["handler"] is None:
                pending.append(line)


def setup():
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


def path():
    return state["path"]


def fallback(name):
    return Path(os.environ.get("APPDATA") or Path.home()).joinpath(*FALLBACK_FOLDER, name)


def attach(case_path):
    detach(keep_recent=True)
    wanted = Path(case_path).with_name(Path(case_path).name + SUFFIX)
    problems = []
    for candidate in (wanted, fallback(wanted.name)):
        try:
            candidate.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(candidate, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8")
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


def detach(keep_recent=False):
    with lock:
        handler, state["handler"], state["path"] = state["handler"], None, ""
        if not keep_recent:
            recent.clear()
    if handler is not None:
        logger.removeHandler(handler)
        handler.close()


def text():
    location = state["path"]
    if location and os.path.exists(location):
        with open(location, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - READ_LIMIT))
            return handle.read().decode("utf-8", "replace").replace("\r\n", "\n")
    with lock:
        return "\n".join(recent)


def skipped(category, detail):
    with lock:
        counts[category] += 1
        number = counts[category]
    if number <= SAMPLE_LIMIT:
        warning("%s: %s", category, detail)
    elif number == SAMPLE_LIMIT + 1:
        warning("%s: more of these follow; they are counted but not listed one by one", category)


def summarize():
    with lock:
        totals = [(category, number) for category, number in counts.items() if number > SAMPLE_LIMIT]
        counts.clear()
    for category, number in totals:
        warning("%s: %s in total", category, f"{number:,}")
