"""Reads the download history that the Teams desktop app's own browser (its History files) records, and matches downloads to links and files."""

from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from teamsleuth import log, profiles, sources, weblinks
from teamsleuth.aliases import Row
from teamsleuth.files import SIDECAR_SUFFIXES, SqliteSnapshot
from teamsleuth.reading import PathLike
from teamsleuth.util import fmt_ts, from_chromium_us, norm_path, ts_key

if TYPE_CHECKING:
    from teamsleuth.discover import Artifact

INFO_KEY = "Download history"
NOT_COLLECTED = "Not collected. This case was saved before download history was read, and the Downloads table is empty for that reason. Parse the source folders again to list it."
NOT_FOUND = "No History file of the Teams desktop app was found, so the Downloads table is empty. That does not show that nothing was downloaded."
HISTORY_NAME = "History"
WEBVIEW_FOLDER = "ebwebview"
SNAPSHOT_FOLDER = "snapshots"
SNAPSHOT_ONLY = "only in a snapshot copy of History that the app kept"
TABLES = ("downloads", "downloads_url_chains")
STATES: dict[Any, str] = {0: "in progress", 1: "completed", 2: "cancelled", 3: "interrupted", 4: "interrupted"}
SAME_ID, SAME_ADDRESS = "same file ID", "same address"


def of_teams_app(path: PathLike, root: PathLike) -> bool:
    """Tell whether a path belongs to the Teams desktop app's browser."""
    parts = [part.lower() for part in Path(norm_path(path)).parts]
    inside = WEBVIEW_FOLDER in parts or any(part.startswith(profiles.APP_PROFILE_PREFIX) for part in parts)
    return inside and profiles.data_source(path, root)[1] == profiles.DESKTOP


def history_files(artifacts: Iterable[Artifact], root: PathLike) -> list[Artifact]:
    """List the History files of the Teams desktop app among the artifacts."""
    found = [item for item in artifacts if item.kind == sources.SQLITE_KIND and Path(item.path).name == HISTORY_NAME and of_teams_app(item.path, root)]
    return sorted(found, key=lambda item: item.path.lower())


def stored_downloads(path: PathLike) -> tuple[list[tuple[Row, list[str]]], list[str]]:
    """Read the downloads stored in a History file, with the names of its side files."""
    snapshot = SqliteSnapshot(path)
    try:
        connection = snapshot.connection
        present = {name for name, in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if not present.issuperset(TABLES):
            return [], []
        chains: defaultdict[Any, list[str]] = defaultdict(list)
        for ident, url in connection.execute("SELECT id, url FROM downloads_url_chains ORDER BY id, chain_index"):
            chains[ident].append(url)
        cursor = connection.execute("SELECT * FROM downloads ORDER BY id")
        names = [item[0] for item in cursor.description]
        stored = [dict(zip(names, values)) for values in cursor.fetchall()]
        return [(item, chains.get(item.get("id"), [])) for item in stored], snapshot.sidecars
    finally:
        snapshot.close()


def download_row(stored: Row, chain: Sequence[str], artifact: Artifact, sidecars: Iterable[str]) -> Row:
    """Build a row for a stored download."""
    target = stored.get("target_path") or stored.get("current_path") or ""
    started = from_chromium_us(stored.get("start_time"))
    return {
        "time": fmt_ts(started),
        "_time": ts_key(started),
        "name": target.replace("\\", "/").rsplit("/", 1)[-1],
        "outcome": STATES.get(stored.get("state"), f"unknown ({stored.get('state')})"),
        "received_bytes": stored.get("received_bytes"),
        "total_bytes": stored.get("total_bytes"),
        "ended": fmt_ts(from_chromium_us(stored.get("end_time"))),
        "opened": "yes" if stored.get("opened") else "no",
        "last_access": fmt_ts(from_chromium_us(stored.get("last_access_time"))),
        "match": "",
        "target_path": target,
        "url": chain[-1] if chain else "",
        "url_chain": list(chain),
        "tab_url": stored.get("tab_url") or "",
        "referrer": stored.get("referrer") or stored.get("tab_referrer_url") or "",
        "mime": stored.get("mime_type") or "",
        "guid": stored.get("guid") or "",
        "current_path": stored.get("current_path") or "",
        "danger_type": stored.get("danger_type"),
        "interrupt_reason": stored.get("interrupt_reason"),
        "history": artifact.rel,
        "path": artifact.path,
        "history_files": [artifact.path, *(str(Path(artifact.path).with_name(name)) for name in sidecars)],
        "also_in": [],
        "note": "",
    }


def in_snapshot(row: Row) -> bool:
    """Tell whether a row was read from a snapshot copy of History."""
    return SNAPSHOT_FOLDER in (part.lower() for part in Path(row["path"]).parts)


def distinct(rows: Iterable[Row]) -> list[Row]:
    """Merge the same download found in several History files, newest first."""
    groups: defaultdict[tuple[Any, Any], list[Row]] = defaultdict(list)
    for row in rows:
        groups[(row.get(profiles.PROFILE), row["guid"] or (row["time"], row["target_path"]))].append(row)
    kept: list[Row] = []
    for group in groups.values():
        best, *others = sorted(group, key=lambda row: (in_snapshot(row), -(row["received_bytes"] or 0), row["history"].lower()))
        best["also_in"] = [row["history"] for row in others]
        best["note"] = SNAPSHOT_ONLY if in_snapshot(best) else ""
        kept.append(best)
    return sorted(kept, key=lambda row: row["_time"], reverse=True)


def read(artifacts: Iterable[Artifact], root: PathLike, owner: Callable[[str], Any] | None = None) -> tuple[list[Row], str]:
    """Read the downloads of the app's History files into rows, with a note on what was read."""
    found = history_files(artifacts, root)
    if not found:
        return [], NOT_FOUND
    rows: list[Row]
    failed: list[str]
    rows, failed = [], []
    for artifact in found:
        try:
            stored, sidecars = stored_downloads(artifact.path)
        except (OSError, sqlite3.Error) as error:
            log.warning("The download history in %s could not be read: %s", artifact.path, error)
            failed.append(f"{artifact.rel} ({error})")
            continue
        for item, chain in stored:
            row = download_row(item, chain, artifact, [name for name in sidecars if name.endswith(SIDECAR_SUFFIXES)])
            if owner:
                row[profiles.PROFILE] = owner(artifact.path)
            rows.append(row)
    rows = distinct(rows)
    note = f"Read {len(found) - len(failed):,} History file(s) of the Teams desktop app: {len(rows):,} download record(s). Only that app’s history is read, never a web browser’s."
    return rows, note + (f" COULD NOT BE READ: {'; '.join(failed)}." if failed else "")


def mark(downloads: Iterable[Row], targets: Iterable[tuple[str | None, Iterable[Row]]]) -> None:
    """Note on each download which links and files refer to it, and on each of those which download it matches."""
    downloads = list(downloads)
    by_id: defaultdict[tuple[Any, Any], list[Row]]
    by_address: defaultdict[tuple[Any, Any], list[Row]]
    by_id, by_address = defaultdict(list), defaultdict(list)
    for item in downloads:
        for url in item["url_chain"]:
            for ident in weblinks.url_ids(url):
                by_id[(item.get(profiles.PROFILE), ident)].append(item)
            by_address[(item.get(profiles.PROFILE), weblinks.url_key(url))].append(item)
    matched: defaultdict[int, dict[str, dict[Any, None]]] = defaultdict(dict)
    for label, rows in targets:
        for row in rows:
            source = row.get(profiles.PROFILE)
            found: dict[int, tuple[Row, str]] = {}
            for wanted in {row.get("file_id"), *weblinks.url_ids(row["url"])} - {None, ""}:
                found.update({id(item): (item, SAME_ID) for item in by_id.get((source, wanted), ())})
            for item in by_address.get((source, weblinks.url_key(row["url"])), ()) if row["url"] else ():
                found.setdefault(id(item), (item, SAME_ADDRESS))
            if not found:
                continue
            hits = sorted((item for item, _ in found.values()), key=lambda item: item["_time"])
            outcomes = Counter(item["outcome"] for item in hits)
            said = hits[0]["outcome"] if len(hits) == 1 else f"{len(hits)} records ({', '.join(f'{count} {outcome}' for outcome, count in outcomes.items())})"
            row["download_time"] = hits[0]["time"]
            row["download"] = f"{said}, {' and '.join(sorted({how for _, how in found.values()}))}"
            for item, how in found.values():
                matched[id(item)].setdefault(how, {})[label or row["origin"]] = None
    for item in downloads:
        item["match"] = "; ".join(f"{how}: {', '.join(labels)}" for how, labels in matched.get(id(item), {}).items())
