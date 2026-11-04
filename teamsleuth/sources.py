import atexit
import hashlib
import os
import shutil
import sqlite3
import threading
import zlib
from pathlib import Path

from teamsleuth.idb import check_cancel
from teamsleuth.util import make_temp_dir, norm_path, sha256_file

CHUNK_BYTES = 8 * 1024 * 1024
COMPRESS_LEVEL = 3
TEMP_PREFIX = "teamsleuth_case_"
SQLITE_KIND = "sqlite"
SQLITE_SIDECARS = ("-wal", "-shm", "-journal")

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


def key_of(path):
    return os.path.normcase(norm_path(path))


def artifact_files(artifact):
    path = Path(artifact.path)
    if path.is_file():
        found = [path]
    elif path.is_dir():
        found = [Path(folder) / name for folder, _, names in os.walk(path) for name in names]
    else:
        found = []
    if artifact.kind == SQLITE_KIND:
        found += [path.with_name(path.name + suffix) for suffix in SQLITE_SIDECARS if path.with_name(path.name + suffix).is_file()]
    return found


def embed_files(connection, paths, progress=None, cancel=None):
    unique = list({key_of(path): norm_path(path) for path in paths}.values())
    total = sum(os.path.getsize(path) for path in unique) or 1
    done = 0
    for path in unique:
        check_cancel(cancel)
        digest, chunks, size = hashlib.sha256(), 0, 0
        row = connection.execute("INSERT INTO sources (path, size, sha256, chunks) VALUES (?, 0, '', 0)", (path,)).lastrowid
        with open(path, "rb") as handle:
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
        connection.execute("UPDATE sources SET size = ?, sha256 = ?, chunks = ? WHERE id = ?", (size, digest.hexdigest(), chunks, row))
    return len(unique)


class CaseSources:
    def __init__(self, case_path):
        self.case_path = os.path.abspath(case_path)
        self.local = threading.local()
        self.lock = threading.Lock()
        self.folder = Path(make_temp_dir(TEMP_PREFIX))
        self.extracted = {}
        self.files = {
            key_of(path): (number, size, digest, path)
            for number, path, size, digest in self.connection().execute("SELECT id, path, size, sha256 FROM sources")
        }

    def connection(self):
        if not hasattr(self.local, "connection"):
            self.local.connection = sqlite3.connect(f"{Path(self.case_path).as_uri()}?mode=ro", uri=True)
        return self.local.connection

    def extract(self, key, destination=None):
        number, _, _, original = self.files[key]
        with self.lock:
            if destination is None and key in self.extracted:
                return self.extracted[key]
            target = destination or self.folder / str(number) / Path(original).name
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "wb") as handle:
                for (data,) in self.connection().execute("SELECT data FROM source_chunks WHERE source = ? ORDER BY seq", (number,)):
                    handle.write(zlib.decompress(data))
            if destination is None:
                self.extracted[key] = str(target)
            return str(target)

    def extract_folder(self, key):
        prefix = key + os.sep
        members = [item for item in self.files if item.startswith(prefix)]
        if not members:
            return None
        root = self.folder / f"dir_{abs(hash(key))}"
        for item in members:
            destination = root / item[len(prefix) :]
            if not destination.exists():
                self.extract(item, destination)
        return str(root)

    def close(self):
        connection = getattr(self.local, "connection", None)
        if connection:
            connection.close()
        shutil.rmtree(self.folder, ignore_errors=True)


_active = None


def attach(case_path):
    global _active
    detach()
    _active = CaseSources(case_path)
    return len(_active.files)


def detach():
    global _active
    store, _active = _active, None
    if store:
        store.close()


def embedded(path):
    return bool(_active and key_of(path) in _active.files)


def resolve(path):
    if _active:
        key = key_of(path)
        if key in _active.files:
            return _active.extract(key)
    return str(path)


def resolve_folder(path):
    return (_active.extract_folder(key_of(path)) if _active else None) or str(path)


def is_file(path):
    return embedded(path) or Path(path).is_file()


def sha256(path):
    if embedded(path):
        return _active.files[key_of(path)][2]
    return sha256_file(path) if Path(path).is_file() else ""


def summary():
    if not _active:
        return 0, 0
    return len(_active.files), sum(item[1] for item in _active.files.values())


atexit.register(detach)
