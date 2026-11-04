import getpass
import hashlib
import platform
import sqlite3
import threading
from datetime import datetime, timezone

from teamsleuth import __appname__, casefile, log

COLUMNS = ("id", "time", "user", "host", "app", "action", "detail", "chain")
FIELDS = COLUMNS[1:-1]
SEPARATOR = "\x1f"
KEYS_LISTED = 12
SCHEMA = """
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    time TEXT NOT NULL,
    user TEXT,
    host TEXT,
    app TEXT,
    action TEXT NOT NULL,
    detail TEXT,
    chain TEXT NOT NULL
)
"""
state = {"path": "", "paused": False}
pending = []
lock = threading.RLock()


def entry(action, detail=""):
    try:
        user = getpass.getuser()
    except (OSError, KeyError, ImportError):
        user = ""
    return {"time": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), "user": user, "host": platform.node(), "app": __appname__, "action": action, "detail": str(detail)}


def chain_of(previous, item):
    return hashlib.sha256(f"{previous}\n{SEPARATOR.join(str(item[name]) for name in FIELDS)}".encode("utf-8")).hexdigest()


def keys_text(keys):
    keys = list(keys)
    return ", ".join(keys[:KEYS_LISTED]) + (f", … (and {len(keys) - KEYS_LISTED:,} more)" if len(keys) > KEYS_LISTED else "")


def base_of(connection):
    try:
        row = connection.execute("SELECT value FROM meta WHERE key = ?", (casefile.DIGEST_KEY,)).fetchone()
    except sqlite3.Error:
        return ""
    return row[0] if row else ""


def append(path, items):
    connection = sqlite3.connect(path, timeout=5)
    try:
        connection.execute(SCHEMA)
        last = connection.execute("SELECT chain FROM audit ORDER BY id DESC LIMIT 1").fetchone()
        previous = last[0] if last else base_of(connection)
        for item in items:
            previous = chain_of(previous, item)
            connection.execute("INSERT INTO audit (time, user, host, app, action, detail, chain) VALUES (?, ?, ?, ?, ?, ?, ?)", (*(item[name] for name in FIELDS), previous))
        connection.commit()
    finally:
        connection.close()


def flush():
    with lock:
        if not state["path"] or state["paused"] or not pending:
            return
        try:
            append(state["path"], pending)
        except (sqlite3.Error, OSError) as failure:
            log.warning("The audit trail could not be written to %s: %s", state["path"], failure)
        else:
            pending.clear()


def attach(path):
    with lock:
        state["path"] = str(path)
    flush()


def detach():
    with lock:
        state["path"], state["paused"] = "", False
        pending.clear()


def pause():
    with lock:
        state["paused"] = True


def resume():
    with lock:
        state["paused"] = False
    flush()


def record(action, detail=""):
    log.info("Audit: %s%s", action, f" — {detail}" if detail else "")
    with lock:
        pending.append(entry(action, detail))
    flush()


def rows_of(connection):
    try:
        return [dict(zip(COLUMNS, row)) for row in connection.execute(f"SELECT {', '.join(COLUMNS)} FROM audit ORDER BY id")]
    except sqlite3.Error:
        return []


def read(path):
    connection = casefile.open_case_file(path)
    try:
        return rows_of(connection)
    finally:
        connection.close()


def entries():
    with lock:
        path, waiting = state["path"], list(pending)
    return (read(path) if path else []) + [{"id": None, **item, "chain": ""} for item in waiting]


def check_chain(path):
    connection = casefile.open_case_file(path)
    try:
        previous = base_of(connection)
        items = rows_of(connection)
    finally:
        connection.close()
    for item in items:
        previous = chain_of(previous, item)
        if previous != item["chain"]:
            return len(items), item["id"]
    return len(items), None
