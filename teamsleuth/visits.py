"""Reads the page visits that the Teams desktop app's own browser history (its History files) records."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Collection, Iterable, Sequence
from typing import TYPE_CHECKING, Any

from teamsleuth import downloads, log, profiles
from teamsleuth.aliases import Row
from teamsleuth.files import SIDECAR_SUFFIXES, SqliteSnapshot
from teamsleuth.reading import PathLike
from teamsleuth.util import fmt_ts, from_chromium_us, ts_key

if TYPE_CHECKING:
    from teamsleuth.discover import Artifact

INFO_KEY = "App browser history"
NOT_COLLECTED = "Not collected. This case was saved before page visits were read, and the App visits table is empty for that reason. Parse the source folders again to list them."
NOT_FOUND = "No History file of the Teams desktop app was found, so the App visits table is empty."
READ_NOTE = "Read {:,} History file(s) of the Teams desktop app: {:,} page visit(s). Only that app’s history is read, never a web browser’s."
TABLES = ("urls", "visits")
CORE_MASK = 0xFF
TRANSITIONS = ("link", "typed", "auto bookmark", "auto subframe", "manual subframe", "generated", "auto top level", "form submit", "reload", "keyword", "keyword generated")


def stored_visits(path: PathLike) -> tuple[list[Any], list[str]]:
    """Read the visits stored in a History file, with the names of its side files."""
    snapshot = SqliteSnapshot(path)
    try:
        connection = snapshot.connection
        present = {name for name, in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if not present.issuperset(TABLES):
            return [], []
        query = "SELECT visits.id, visits.visit_time, visits.transition, visits.visit_duration, urls.url, urls.title, urls.visit_count FROM visits LEFT JOIN urls ON urls.id = visits.url ORDER BY visits.id"
        return connection.execute(query).fetchall(), snapshot.sidecars
    finally:
        snapshot.close()


def visit_row(stored: Sequence[Any], artifact: Artifact, sidecars: Collection[str]) -> Row:
    """Build a row for a stored visit."""
    ident, visited, transition, duration, url, title, count = stored
    when = from_chromium_us(visited)
    core = transition & CORE_MASK if isinstance(transition, int) else None
    return {
        "time": fmt_ts(when),
        "_time": ts_key(when),
        "title": title or "",
        "url": url or "",
        "how": TRANSITIONS[core] if core is not None and core < len(TRANSITIONS) else f"unknown ({transition})",
        "seconds": round(duration / 1_000_000, 1) if isinstance(duration, int) and duration > 0 else "",
        "visit_count": count,
        "visit_id": ident,
        "transition": transition,
        "history": artifact.rel,
        "path": artifact.path,
        "history_files": [artifact.path, *(f"{artifact.path}{suffix}" for suffix in SIDECAR_SUFFIXES if any(name.endswith(suffix) for name in sidecars))],
        "also_in": [],
        "note": "",
    }


def distinct(rows: Iterable[Row]) -> list[Row]:
    """Merge the same visit found in several History files, newest first."""
    groups: dict[tuple[Any, ...], list[Row]] = {}
    for row in rows:
        groups.setdefault((row.get(profiles.PROFILE), row["time"], row["url"], row["transition"]), []).append(row)
    kept: list[Row] = []
    for group in groups.values():
        best, *others = sorted(group, key=lambda row: (downloads.in_snapshot(row), row["history"].lower()))
        best["also_in"] = [row["history"] for row in others]
        best["note"] = downloads.SNAPSHOT_ONLY if downloads.in_snapshot(best) else ""
        kept.append(best)
    return sorted(kept, key=lambda row: row["_time"], reverse=True)


def read(artifacts: Iterable[Artifact], root: PathLike, owner: Callable[[str], Any] | None = None) -> tuple[list[Row], str]:
    """Read the page visits of the app's History files into rows, with a note on what was read."""
    found = downloads.history_files(artifacts, root)
    if not found:
        return [], NOT_FOUND
    rows: list[Row]
    failed: list[str]
    rows, failed = [], []
    for artifact in found:
        try:
            stored, sidecars = stored_visits(artifact.path)
        except (OSError, sqlite3.Error) as error:
            log.warning("The page visits in %s could not be read: %s", artifact.path, error)
            failed.append(f"{artifact.rel} ({error})")
            continue
        for item in stored:
            row = visit_row(item, artifact, sidecars)
            if owner:
                row[profiles.PROFILE] = owner(artifact.path)
            rows.append(row)
    rows = distinct(rows)
    return rows, READ_NOTE.format(len(found) - len(failed), len(rows)) + (f" COULD NOT BE READ: {'; '.join(failed)}." if failed else "")
