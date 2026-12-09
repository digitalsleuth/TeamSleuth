"""Embeds source files in a saved case and serves them back, so a case can be opened without the original folders."""

from __future__ import annotations

import atexit
import hashlib
import os
import shutil
import sqlite3
import threading
import zlib
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, cast

from teamsleuth import log, reading
from teamsleuth.aliases import Cancel, Progress
from teamsleuth.idb import check_cancel
from teamsleuth.util import is_windows_path, long_path, make_temp_dir, norm_path, path_key, path_of

if TYPE_CHECKING:
    from teamsleuth.discover import Artifact

CHUNK_BYTES = 8 * 1024 * 1024
COMPRESS_LEVEL = 3
TEMP_PREFIX = "teamsleuth_case_"
SQLITE_KIND = "sqlite"
SQLITE_SIDECARS = ("-wal", "-shm", "-journal")
_active: CaseSources | None = None
virtual_files: list[Callable[[str | Path], str | None]] = []
on_detach: list[Callable[[], None]] = []

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    chunks INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS source_chunks (
    source INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    data BLOB NOT NULL,
    PRIMARY KEY (source, seq)
) WITHOUT ROWID;
"""


def key_of(path: str | Path) -> str:
    """Give the key a file is stored under: its normalised path, a Windows path case-folded, the same whichever system opens the case."""
    return path_key(path)


def artifact_files(artifact: Artifact) -> list[Path]:
    """List the files of an artifact, with the SQLite side files of a database."""
    path = Path(artifact.path)
    try:
        if path.is_file():
            found = [path]
        elif path.is_dir():
            found = [Path(folder) / name for folder, _, names in os.walk(path, onerror=reading.not_listed) for name in names]
        else:
            found = []
    except OSError as failure:
        reading.refuse(path, reading.why(failure))
        return []
    if not path.is_dir():
        found += [path.with_name(path.name + suffix) for suffix in SQLITE_SIDECARS if os.path.isfile(long_path(path.with_name(path.name + suffix)))]
    return found


def _size_now(path: str | Path) -> int:
    """Give a file's size, or 0 if it cannot be read."""
    try:
        return os.path.getsize(long_path(path))
    except OSError:
        return 0


def embed_files(connection: sqlite3.Connection, paths: Iterable[str | Path], progress: Progress | None = None, cancel: Cancel | None = None) -> tuple[int, dict[str, str]]:
    """Write files into a case database in compressed chunks; give how many were embedded and which failed."""
    unique = list({key_of(path): norm_path(path) for path in paths}.values())
    total = sum(map(_size_now, unique)) or 1
    done = 0
    failed: dict[str, str] = {}
    for path in unique:
        check_cancel(cancel)
        digest, chunks, size = hashlib.sha256(), 0, 0
        row = connection.execute("INSERT INTO sources (path, size, sha256, chunks) VALUES (?, 0, '', 0)", (path,)).lastrowid
        try:
            with reading.whole(path) as handle:
                while True:
                    chunk = handle.read(CHUNK_BYTES)
                    if not chunk:
                        break
                    digest.update(chunk)
                    connection.execute("INSERT INTO source_chunks VALUES (?, ?, ?)", (row, chunks, zlib.compress(chunk, COMPRESS_LEVEL)))
                    chunks += 1
                    size += len(chunk)
                    done += len(chunk)
                    if progress:
                        progress(f"Embedding {Path(path).name}", done, total)
                    check_cancel(cancel)
        except OSError as failure:
            connection.execute("DELETE FROM source_chunks WHERE source = ?", (row,))
            connection.execute("DELETE FROM sources WHERE id = ?", (row,))
            failed[path] = reading.why(failure)
            log.warning("%s was not embedded: %s", path, failed[path])
            continue
        connection.execute("UPDATE sources SET size = ?, sha256 = ?, chunks = ? WHERE id = ?", (size, digest.hexdigest(), chunks, row))
    return len(unique) - len(failed), failed


class CaseSources:
    def __init__(self, case_path: str | Path) -> None:
        """Open the embedded files of a case file."""
        self.case_path = os.path.abspath(case_path)
        self.local = threading.local()
        self.lock = threading.Lock()
        self.folder = Path(make_temp_dir(TEMP_PREFIX))
        self.extracted: dict[str, str] = {}
        self.files: dict[str, tuple[int, int, str, str]] = {
            key_of(path): (number, size, digest, path)
            for number, path, size, digest in self.connection().execute("SELECT id, path, size, sha256 FROM sources")
        }

    def connection(self) -> sqlite3.Connection:
        """Give this thread's read-only connection to the case file."""
        if not hasattr(self.local, "connection"):
            self.local.connection = sqlite3.connect(f"{Path(self.case_path).as_uri()}?mode=ro", uri=True)
        return self.local.connection

    def extract(self, key: str, destination: Path | None = None) -> str:
        """Write an embedded file out to disk and give its path."""
        number, _, _, original = self.files[key]
        with self.lock:
            if destination is None and key in self.extracted:
                return self.extracted[key]
            target = destination or self.folder / str(number) / path_of(original).name
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "wb") as handle:
                for (data,) in self.connection().execute("SELECT data FROM source_chunks WHERE source = ? ORDER BY seq", (number,)):
                    handle.write(zlib.decompress(data))
            if destination is None:
                self.extracted[key] = str(target)
            return str(target)

    def extract_folder(self, key: str) -> str | None:
        """Write the embedded files of a folder out to disk, under their own names, and give the folder's path; None if none is embedded."""
        prefix = key + ("\\" if is_windows_path(key) else "/")
        members = [item for item in self.files if item.startswith(prefix)]
        if not members:
            return None
        root = self.folder / f"dir_{abs(hash(key))}"
        depth = len(path_of(key).parts)
        for item in members:
            destination = root.joinpath(*path_of(self.files[item][3]).parts[depth:])
            if not destination.exists():
                self.extract(item, destination)
        return str(root)

    def close(self) -> None:
        """Close the connection and delete the extracted files."""
        connection = getattr(self.local, "connection", None)
        if connection:
            connection.close()
        shutil.rmtree(self.folder, ignore_errors=True)


def attach(case_path: str | Path) -> int:
    """Make the embedded files of a case file available; give how many there are."""
    global _active
    detach()
    _active = CaseSources(case_path)
    return len(_active.files)


def detach() -> None:
    """Stop serving embedded files and delete the extracted copies."""
    global _active
    store, _active = _active, None
    if store:
        store.close()
    for forget in on_detach:
        forget()


def embedded(path: str | Path) -> bool:
    """Tell whether a file is embedded in the open case."""
    return bool(_active and key_of(path) in _active.files)


def resolve(path: str | Path) -> str:
    """Give the path to read a file from: its extracted embedded copy, a virtual file, or the file itself."""
    if _active:
        key = key_of(path)
        if key in _active.files:
            return _active.extract(key)
    for provide in virtual_files:
        if found := provide(path):
            return found
    return long_path(path)


def resolve_folder(path: str | Path) -> str:
    """Give the path to read a folder from: its extracted embedded copy or the folder itself."""
    return (_active.extract_folder(key_of(path)) if _active else None) or str(path)


def is_file(path: str | Path) -> bool:
    """Tell whether a path is a file, embedded or on disk."""
    try:
        return embedded(path) or Path(resolve(path)).is_file()
    except PermissionError:
        return False


def size(path: str | Path) -> int | None:
    """Give a file's size as embedded or on disk; None if it is not a file."""
    if embedded(path):
        return cast("CaseSources", _active).files[key_of(path)][1]
    path = resolve(path)
    return os.path.getsize(path) if os.path.isfile(path) else None


def sha256(path: str | Path) -> str:
    """Give a file's SHA-256 as embedded or on disk; blank if it cannot be read."""
    if embedded(path):
        return cast("CaseSources", _active).files[key_of(path)][2]
    path = resolve(path)
    try:
        return reading.sha256_file(path) if Path(path).is_file() else ""
    except OSError:
        return ""


def summary() -> tuple[int, int]:
    """Give the number and total size of the embedded files."""
    if not _active:
        return 0, 0
    return len(_active.files), sum(item[1] for item in _active.files.values())


atexit.register(detach)
