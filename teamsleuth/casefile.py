import base64
import hashlib
import json
import math
import os
import sqlite3
import zlib
from dataclasses import fields, is_dataclass
from datetime import datetime, timezone
from pathlib import Path

from teamsleuth import __version__, sources
from teamsleuth.discover import Artifact
from teamsleuth.idb import UNDEFINED, IdbDatabase, IdbDump, IdbRecord, Version, check_cancel
from teamsleuth.teams import Directory, TeamsCase

FORMAT_VERSION = 1
PACKED_VERSION = 2
READS_UP_TO = PACKED_VERSION
PACK_LEVEL = 3
APPLICATION_ID = 0x54454143
EXTENSION = ".tscase"
PARTIAL_SUFFIX = ".partial"
TAG = "$t"
BATCH = 500
CLASSES = {item.__name__: item for item in (IdbRecord, IdbDatabase, IdbDump, Version, Artifact, Directory)}
ROW_TABLES = (
    "conversations",
    "messages",
    "people",
    "calendar",
    "files",
    "activity",
    "calls",
    "reactions",
    "markers",
    "events",
    "cache_entries",
    "timeline",
    "log_files",
)
META_FIELDS = ("name", "number", "examiner", "notes")
DIGEST_KEY = "content_sha256"
EDITABLE_TABS = ("tags", "searches")
DIGEST_QUERIES = (
    ("SELECT id, data FROM dumps ORDER BY id", "SELECT id, data FROM dumps ORDER BY id"),
    (
        "SELECT id, dump, source, database, store, key_text, state, data FROM records ORDER BY id",
        "SELECT id, dump, source, database, store, key_text, state, data FROM records ORDER BY id",
    ),
    (
        "SELECT tab, seq, data FROM rows WHERE tab != 'tags' ORDER BY tab, seq",
        f"SELECT tab, seq, data FROM rows WHERE tab NOT IN ({', '.join(repr(name) for name in EDITABLE_TABS)}) ORDER BY tab, seq",
    ),
)

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE dumps (id INTEGER PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE records (
    id INTEGER PRIMARY KEY,
    dump INTEGER NOT NULL,
    source TEXT,
    database TEXT,
    store TEXT,
    key_text TEXT,
    state TEXT,
    data TEXT NOT NULL
);
CREATE TABLE rows (
    tab TEXT NOT NULL,
    seq INTEGER NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (tab, seq)
) WITHOUT ROWID;
"""


def encode(value, refs):
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else {TAG: "f", "v": repr(value)}
    if isinstance(value, (bytes, bytearray)):
        return {TAG: "b", "v": base64.b64encode(bytes(value)).decode("ascii")}
    if value is UNDEFINED:
        return {TAG: "u"}
    if isinstance(value, list):
        return [encode(item, refs) for item in value]
    if isinstance(value, tuple):
        return {TAG: "t", "v": [encode(item, refs) for item in value]}
    if isinstance(value, (set, frozenset)):
        return {TAG: "s", "v": [encode(item, refs) for item in value]}
    if isinstance(value, dict):
        if TAG not in value and all(isinstance(key, str) for key in value):
            return {key: encode(item, refs) for key, item in value.items()}
        return {TAG: "d", "v": [[encode(key, refs), encode(item, refs)] for key, item in value.items()]}
    name = type(value).__name__
    if is_dataclass(value) and CLASSES.get(name) is type(value):
        if id(value) in refs:
            return {TAG: "r", "v": refs[id(value)]}
        return {TAG: "c", "c": name, "v": {item.name: encode(getattr(value, item.name), refs) for item in fields(value)}}
    raise TypeError(f"cannot store {type(value).__name__} in a case file")


def to_json(value, refs=None):
    return json.dumps(encode(value, refs or {}), separators=(",", ":"))


def from_json(text, records=None):
    def hook(obj):
        tag = obj.get(TAG)
        if tag is None:
            return obj
        if tag == "b":
            return base64.b64decode(obj["v"])
        if tag == "r":
            return records[obj["v"]]
        if tag == "c":
            return CLASSES[obj["c"]](**obj["v"])
        if tag == "t":
            return tuple(obj["v"])
        if tag == "s":
            return set(obj["v"])
        if tag == "d":
            return {(tuple(key) if isinstance(key, list) else key): item for key, item in obj["v"]}
        if tag == "u":
            return UNDEFINED
        if tag == "f":
            return float(obj["v"])
        raise ValueError(f"unknown case value tag {tag!r}")

    return json.loads(text, object_hook=hook)


def _dump_json(dump, refs):
    return json.dumps(
        {
            TAG: "c",
            "c": "IdbDump",
            "v": {
                item.name: [refs[id(record)] for record in dump.records] if item.name == "records" else encode(getattr(dump, item.name), refs)
                for item in fields(dump)
            },
        },
        separators=(",", ":"),
    )


def _batches(items, size=BATCH):
    for start in range(0, len(items), size):
        yield items[start : start + size]


def content_digest(connection, progress=None, cancel=None):
    digest = hashlib.sha256()
    total = sum(connection.execute(f"SELECT COUNT(*) FROM ({query})").fetchone()[0] for _, query in DIGEST_QUERIES) or 1
    done = 0
    for label, query in DIGEST_QUERIES:
        digest.update(label.encode("ascii"))
        for row in connection.execute(query):
            digest.update(repr(row).encode("utf-8", "surrogatepass"))
            done += 1
            if done % BATCH == 0:
                check_cancel(cancel)
                if progress:
                    progress("Computing the checksum", done, total)
    return digest.hexdigest()


def unpack(value):
    return zlib.decompress(value).decode("utf-8") if isinstance(value, bytes) else value


def save_case(path, case, meta, embed=(), progress=None, cancel=None, tags=None, searches=None, compress=False):
    version = PACKED_VERSION if compress else FORMAT_VERSION

    def pack(text):
        return zlib.compress(text.encode("utf-8"), PACK_LEVEL) if compress else text

    path = os.path.normpath(path)
    partial = path + PARTIAL_SUFFIX
    Path(partial).unlink(missing_ok=True)
    connection = sqlite3.connect(partial)
    try:
        connection.execute("PRAGMA journal_mode = OFF")
        connection.execute("PRAGMA synchronous = OFF")
        connection.execute(f"PRAGMA application_id = {APPLICATION_ID}")
        connection.execute(f"PRAGMA user_version = {version}")
        connection.executescript(SCHEMA + sources.SCHEMA)
        records = [record for dump in case.dumps for record in dump.records]
        refs = {id(record): number for number, record in enumerate(records)}
        total = len(records) + sum(len(getattr(case, name)) for name in ROW_TABLES) or 1
        done = 0
        position = 0
        for number, dump in enumerate(case.dumps):
            connection.execute("INSERT INTO dumps VALUES (?, ?)", (number, _dump_json(dump, refs)))
            for batch in _batches(dump.records):
                check_cancel(cancel)
                connection.executemany(
                    "INSERT INTO records VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        (position + offset, number, record.source, record.database, record.store, record.key_text, record.state, pack(to_json(record)))
                        for offset, record in enumerate(batch)
                    ],
                )
                position += len(batch)
                done += len(batch)
                if progress:
                    progress("Saving raw records", done, total)
        for name in ROW_TABLES:
            for start, batch in zip(range(0, len(getattr(case, name)), BATCH), _batches(getattr(case, name))):
                check_cancel(cancel)
                connection.executemany("INSERT INTO rows VALUES (?, ?, ?)", [(name, start + offset, pack(to_json(row, refs))) for offset, row in enumerate(batch)])
                done += len(batch)
                if progress:
                    progress(f"Saving {name.replace('_', ' ')}", done, total)
        connection.execute("INSERT INTO rows VALUES ('artifacts', 0, ?)", (pack(to_json(case.artifacts)),))
        connection.execute("INSERT INTO rows VALUES ('info', 0, ?)", (pack(to_json(case.info)),))
        connection.execute("INSERT INTO rows VALUES ('directory', 0, ?)", (pack(to_json(case.directory)),))
        if tags:
            connection.execute("INSERT INTO rows VALUES ('tags', 0, ?)", (json.dumps(tags, separators=(",", ":")),))
        if searches:
            connection.execute("INSERT INTO rows VALUES ('searches', 0, ?)", (json.dumps(searches, separators=(",", ":")),))
        files = [file for artifact in case.artifacts if artifact.kind in embed for file in sources.artifact_files(artifact)]
        count = sources.embed_files(connection, files, progress, cancel) if files else 0
        details = {
            "format": str(version),
            "compressed": "1" if compress else "0",
            "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            "app_version": __version__,
            "root": case.root,
            "embedded_files": str(count),
            DIGEST_KEY: content_digest(connection, progress, cancel),
            **{f"case_{key}": meta.get(key, "") for key in META_FIELDS},
        }
        connection.executemany("INSERT INTO meta VALUES (?, ?)", details.items())
        connection.commit()
    except BaseException:
        connection.close()
        Path(partial).unlink(missing_ok=True)
        raise
    connection.close()
    os.replace(partial, path)
    return count


def read_meta(path):
    connection = open_case_file(path)
    try:
        return {key: value for key, value in connection.execute("SELECT key, value FROM meta")}
    finally:
        connection.close()


def write_meta(path, meta):
    connection = sqlite3.connect(path)
    try:
        connection.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)", [(f"case_{key}", meta.get(key, "")) for key in META_FIELDS])
        connection.commit()
    finally:
        connection.close()


def write_tags(path, tags):
    connection = sqlite3.connect(path)
    try:
        connection.execute("INSERT OR REPLACE INTO rows VALUES ('tags', 0, ?)", (json.dumps(tags, separators=(",", ":")),))
        connection.commit()
    finally:
        connection.close()


def write_searches(path, searches):
    connection = sqlite3.connect(path)
    try:
        connection.execute("INSERT OR REPLACE INTO rows VALUES ('searches', 0, ?)", (json.dumps(searches, separators=(",", ":")),))
        connection.commit()
    finally:
        connection.close()


def open_case_file(path):
    connection = sqlite3.connect(f"{Path(os.path.abspath(path)).as_uri()}?mode=ro", uri=True)
    try:
        try:
            application = connection.execute("PRAGMA application_id").fetchone()[0]
        except sqlite3.DatabaseError:
            application = None
        if application != APPLICATION_ID:
            raise ValueError("This file is not a Teams case file.")
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version > READS_UP_TO:
            raise ValueError(f"This case file uses format {version}; this version of the program reads up to {READS_UP_TO}.")
    except BaseException:
        connection.close()
        raise
    return connection


def case_meta(details):
    return {key: details.get(f"case_{key}", "") for key in META_FIELDS}


def load_case(path, progress=None, cancel=None):
    connection = open_case_file(path)
    try:
        details = {key: value for key, value in connection.execute("SELECT key, value FROM meta")}
        total = connection.execute("SELECT COUNT(*) FROM records").fetchone()[0] + connection.execute("SELECT COUNT(*) FROM rows").fetchone()[0] or 1
        records, done = [], 0
        for number, (text,) in enumerate(connection.execute("SELECT data FROM records ORDER BY id"), 1):
            records.append(from_json(unpack(text)))
            done += 1
            if number % BATCH == 0:
                check_cancel(cancel)
                if progress:
                    progress("Loading raw records", done, total)
        by_dump = {number: [] for number, in connection.execute("SELECT id FROM dumps")}
        for record_id, dump_id in connection.execute("SELECT id, dump FROM records ORDER BY id"):
            by_dump[dump_id].append(records[record_id])
        dumps = []
        for number, (text,) in enumerate(connection.execute("SELECT data FROM dumps ORDER BY id")):
            dump = from_json(text)
            dump.records = by_dump[number]
            dumps.append(dump)
        case = TeamsCase(root=details.get("root", ""), dumps=dumps, compressed=details.get("compressed") == "1", meta=case_meta(details) | {"path": str(path), "created_utc": details.get("created_utc", "")})
        for name in (*ROW_TABLES, "artifacts", "info", "directory", *EDITABLE_TABS):
            rows = []
            for number, (text,) in enumerate(connection.execute("SELECT data FROM rows WHERE tab = ? ORDER BY seq", (name,)), 1):
                rows.append(from_json(unpack(text), records))
                if number % BATCH == 0:
                    check_cancel(cancel)
                    done += BATCH
                    if progress:
                        progress(f"Loading {name.replace('_', ' ')}", min(done, total), total)
            if name in ROW_TABLES:
                setattr(case, name, rows)
            elif name == "artifacts":
                case.artifacts = rows[0] if rows else []
            elif name == "tags":
                case.tags = rows[0] if rows else {}
            elif name == "searches":
                case.searches = rows[0] if rows else []
            else:
                setattr(case, name, rows[0] if rows else None)
        case.info = case.info or {}
        return case
    finally:
        connection.close()
