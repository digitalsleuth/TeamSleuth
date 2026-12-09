"""Reads files for the viewers: SQLite databases through a temporary snapshot, JSON and text files, and times hidden in database columns."""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
from pathlib import Path
from typing import Any

from teamsleuth import reading, sources
from teamsleuth.reading import PathLike
from teamsleuth.util import fmt_ts, make_temp_dir

SNAPSHOT_PREFIX = "teamsleuth_sqlite_"
SQLITE_MAGIC = b"SQLite format 3\x00"
SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")
TIME_COLUMN_RE = re.compile(r"(time|date|utc|visit|expires|created|modified|accessed|last_)", re.I)
BLOB_PREVIEW = 24
ROW_LIMIT = 5000
TEXT_LIMIT = 4 * 1024 * 1024
CHROMIUM_US_RANGE = (11644473600 * 10**6 + 946684800 * 10**6, 11644473600 * 10**6 + 4102444800 * 10**6)
UNIX_RANGES = (
    (10**9, 4102444800, 1000),
    (10**12, 4102444800000, 1),
    (10**15, 4102444800000000, 1 / 1000),
)


def is_sqlite(path: PathLike) -> bool:
    """Tell whether a file is a SQLite database."""
    try:
        with reading.whole(sources.resolve(path)) as handle:
            return handle.read(len(SQLITE_MAGIC)) == SQLITE_MAGIC
    except OSError:
        return False


def read_json(path: PathLike) -> Any:
    """Read a JSON file."""
    return json.loads(reading.read_bytes(sources.resolve(path)).decode("utf-8-sig", errors="replace"))


def read_text(path: PathLike, limit: int = TEXT_LIMIT) -> str:
    """Read a text file, up to a limit."""
    with reading.whole(sources.resolve(path)) as handle:
        data = handle.read(limit + 1)
    text = data[:limit].decode("utf-8", "replace")
    return text + ("\n… truncated …" if len(data) > limit else "")


def smart_value(column: str | None, value: Any) -> Any:
    """Show a database value readably: blobs as hex, and numbers in time columns as times."""
    if isinstance(value, (bytes, bytearray)):
        return f"<blob {len(value)} bytes> {bytes(value[:BLOB_PREVIEW]).hex()}"
    if not isinstance(value, int) or isinstance(value, bool) or not TIME_COLUMN_RE.search(column or ""):
        return value
    if CHROMIUM_US_RANGE[0] <= value <= CHROMIUM_US_RANGE[1]:
        return f"{fmt_ts((value - 11644473600 * 10**6) / 1000)}  [{value}]"
    for low, high, to_milliseconds in UNIX_RANGES:
        if low <= value <= high:
            return f"{fmt_ts(value * to_milliseconds)}  [{value}]"
    return value


class SqliteSnapshot:
    def __init__(self, path: PathLike) -> None:
        """Copy a database file, with its side files, to a temporary folder and open the copy."""
        self.source = Path(path)
        self.folder = Path(make_temp_dir(SNAPSHOT_PREFIX))
        self.copy = self.folder / self.source.name
        try:
            reading.copy(sources.resolve(self.source), self.copy)
            self.sidecars: list[str] = []
            for suffix in SIDECAR_SUFFIXES:
                sidecar = self.source.with_name(self.source.name + suffix)
                if sources.is_file(sidecar) and Path(sources.resolve(sidecar)).stat().st_size:
                    reading.copy(sources.resolve(sidecar), self.folder / sidecar.name)
                    self.sidecars.append(sidecar.name)
            self.connection = sqlite3.connect(self.copy)
        except BaseException:
            shutil.rmtree(self.folder, ignore_errors=True)
            raise
        self.connection.text_factory = lambda raw: raw.decode("utf-8", "replace")

    def tables(self) -> list[tuple[str, int]]:
        """List the tables and views with their row counts."""
        names = [
            row[0]
            for row in self.connection.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view') ORDER BY name"
            )
        ]
        result: list[tuple[str, int]] = []
        for name in names:
            quoted = name.replace('"', '""')
            try:
                count = self.connection.execute(f'SELECT COUNT(*) FROM "{quoted}"').fetchone()[0]
            except sqlite3.Error:
                count = -1
            result.append((name, count))
        return result

    def rows(self, table: str, limit: int = ROW_LIMIT) -> tuple[list[str], list[tuple[Any, ...]]]:
        """Read the column names and the rows of a table, up to a limit."""
        quoted = table.replace('"', '""')
        cursor = self.connection.execute(f'SELECT * FROM "{quoted}" LIMIT {int(limit)}')
        columns = [item[0] for item in cursor.description]
        return columns, [
            tuple(smart_value(column, value) for column, value in zip(columns, row))
            for row in cursor.fetchall()
        ]

    def close(self) -> None:
        """Close the copy and delete the temporary folder."""
        try:
            self.connection.close()
        finally:
            shutil.rmtree(self.folder, ignore_errors=True)
