import json
import re
import shutil
import sqlite3
from pathlib import Path

from teamsleuth import sources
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


def is_sqlite(path):
    try:
        with open(sources.resolve(path), "rb") as handle:
            return handle.read(len(SQLITE_MAGIC)) == SQLITE_MAGIC
    except OSError:
        return False


def read_json(path):
    text = Path(sources.resolve(path)).read_text(encoding="utf-8-sig", errors="replace")
    return json.loads(text)


def read_text(path, limit=TEXT_LIMIT):
    with open(sources.resolve(path), "rb") as handle:
        data = handle.read(limit + 1)
    text = data[:limit].decode("utf-8", "replace")
    return text + ("\n… truncated …" if len(data) > limit else "")


def smart_value(column, value):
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
    def __init__(self, path):
        self.source = Path(path)
        self.folder = Path(make_temp_dir(SNAPSHOT_PREFIX))
        self.copy = self.folder / self.source.name
        shutil.copy2(sources.resolve(self.source), self.copy)
        self.sidecars = []
        for suffix in SIDECAR_SUFFIXES:
            sidecar = self.source.with_name(self.source.name + suffix)
            if sources.is_file(sidecar) and Path(sources.resolve(sidecar)).stat().st_size:
                shutil.copy2(sources.resolve(sidecar), self.folder / sidecar.name)
                self.sidecars.append(sidecar.name)
        self.connection = sqlite3.connect(self.copy)
        self.connection.text_factory = lambda raw: raw.decode("utf-8", "replace")

    def tables(self):
        names = [
            row[0]
            for row in self.connection.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view') ORDER BY name"
            )
        ]
        result = []
        for name in names:
            quoted = name.replace('"', '""')
            try:
                count = self.connection.execute(f'SELECT COUNT(*) FROM "{quoted}"').fetchone()[0]
            except sqlite3.Error:
                count = -1
            result.append((name, count))
        return result

    def rows(self, table, limit=ROW_LIMIT):
        quoted = table.replace('"', '""')
        cursor = self.connection.execute(f'SELECT * FROM "{quoted}" LIMIT {int(limit)}')
        columns = [item[0] for item in cursor.description]
        return columns, [
            tuple(smart_value(column, value) for column, value in zip(columns, row))
            for row in cursor.fetchall()
        ]

    def close(self):
        try:
            self.connection.close()
        finally:
            shutil.rmtree(self.folder, ignore_errors=True)
