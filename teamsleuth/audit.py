"""The audit trail: a chain of entries kept inside the case file."""

import getpass
import hashlib
import platform
import sqlite3
import threading
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from teamsleuth import __appname__, casefile, log
from teamsleuth.aliases import Row, Rows

COLUMNS = ("id", "time", "user", "host", "app", "action", "detail", "chain")
FIELDS = COLUMNS[1:-1]
SEPARATOR = "\x1f"
KEYS_LISTED = 12
FOLDER_ADDED = "Folder added to the case"
SOURCE_REMOVED = "Data source removed from the case"
ITEMS_REMOVED = "Items removed from the case"
CHECKSUM_AFTER = "parsed contents checksum after: "
state: dict[str, Any] = {"path": "", "paused": False}
pending: Rows = []
lock = threading.RLock()


def entry(action: str, detail: Any = "") -> Row:
    """Make an audit entry for an action, stamped with the time, user and computer."""
    try:
        user = getpass.getuser()
    except (OSError, KeyError, ImportError):
        user = ""
    return {"time": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), "user": user, "host": platform.node(), "app": __appname__, "action": action, "detail": str(detail)}


def chain_of(previous: str, item: Row) -> str:
    """Give the chain value for an entry that follows the previous one."""
    return hashlib.sha256(f"{previous}\n{SEPARATOR.join(str(item[name]) for name in FIELDS)}".encode("utf-8")).hexdigest()


def keys_text(keys: Iterable[str]) -> str:
    """List item keys, cutting a long list short."""
    keys = list(keys)
    return ", ".join(keys[:KEYS_LISTED]) + (f", … (and {len(keys) - KEYS_LISTED:,} more)" if len(keys) > KEYS_LISTED else "")


def base_of(connection: sqlite3.Connection) -> str:
    """Give the checksum that the audit chain starts from."""
    try:
        found = dict(connection.execute("SELECT key, value FROM meta WHERE key IN (?, ?)", (casefile.AUDIT_BASE_KEY, casefile.DIGEST_KEY)))
    except sqlite3.Error:
        return ""
    return found.get(casefile.AUDIT_BASE_KEY, found.get(casefile.DIGEST_KEY, ""))


def append(path: str | Path, items: Iterable[Row]) -> None:
    """Add entries to the audit trail of a case file."""
    connection = sqlite3.connect(path, timeout=5)
    try:
        connection.execute(casefile.AUDIT_SCHEMA)
        last = connection.execute("SELECT chain FROM audit ORDER BY id DESC LIMIT 1").fetchone()
        previous = last[0] if last else base_of(connection)
        for item in items:
            previous = chain_of(previous, item)
            connection.execute("INSERT INTO audit (time, user, host, app, action, detail, chain) VALUES (?, ?, ?, ?, ?, ?, ?)", (*(item[name] for name in FIELDS), previous))
        connection.commit()
    finally:
        connection.close()


def flush() -> None:
    """Write waiting entries to the attached case file."""
    with lock:
        if not state["path"] or state["paused"] or not pending:
            return
        try:
            append(state["path"], pending)
        except (sqlite3.Error, OSError) as failure:
            log.warning("The audit trail could not be written to %s: %s", state["path"], failure)
        else:
            pending.clear()


def attach(path: str | Path) -> None:
    """Start writing entries to a case file."""
    with lock:
        state["path"] = str(path)
    flush()


def detach() -> None:
    """Stop writing entries and drop those waiting."""
    with lock:
        state["path"], state["paused"] = "", False
        pending.clear()


def pause() -> None:
    """Hold entries back until resume is called."""
    with lock:
        state["paused"] = True


def resume() -> None:
    """Write the entries that were held back."""
    with lock:
        state["paused"] = False
    flush()


def record(action: str, detail: Any = "") -> None:
    """Add an entry to the audit trail and the log."""
    log.info("Audit: %s%s", action, f" — {detail}" if detail else "")
    with lock:
        pending.append(entry(action, detail))
    flush()


def rows_of(connection: sqlite3.Connection) -> Rows:
    """Read the entries of an open case file."""
    try:
        return [dict(zip(COLUMNS, row)) for row in connection.execute(f"SELECT {', '.join(COLUMNS)} FROM audit ORDER BY id")]
    except sqlite3.Error:
        return []


def read(path: str | Path) -> Rows:
    """Read the entries of a case file."""
    connection = casefile.open_case_file(path)
    try:
        return rows_of(connection)
    finally:
        connection.close()


def entries() -> Rows:
    """Give the stored entries followed by those still waiting."""
    with lock:
        path, waiting = state["path"], list(pending)
    return (read(path) if path else []) + [{"id": None, **item, "chain": ""} for item in waiting]


def check_chain(path: str | Path) -> tuple[int, int | None]:
    """Check the chain; give the number of entries and the ID of the first that does not fit."""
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
