# ruff: noqa: F401, F811
"""Saves and loads case files (SQLite databases holding the parsed records and tables), and carries embedded files and the audit trail from one case file to the next."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import sqlite3
import zlib
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import fields, is_dataclass
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import Any
from teamsleuth import __version__, attribution, cache, checked, credentials, downloads, log, logevents, logs, notifications, profiles, reading, sources, userprofile, visits
from teamsleuth.aliases import Cancel, Progress
from teamsleuth.appdata import STATE_SOURCES
from teamsleuth.discover import Artifact
from teamsleuth.idb import TOMBSTONE, UNDEFINED, UNVERIFIED, IdbDatabase, IdbDump, IdbRecord, Version, check_cancel, stitched
from teamsleuth.links import row_records
from teamsleuth.meetings import RECORDING_PREVIEW
from teamsleuth.origins import REPORT_FIELDS
from teamsleuth.profiles import PROFILE
from teamsleuth.reading import PathLike
from teamsleuth.reactions import FOLLOW_CATEGORY, FOLLOW_KEY, reaction_text
from teamsleuth.teams import CALL_CATEGORIES,MESSAGE_CATEGORIES, PREVIEW, QUOTE_LIMIT, last_call, SHARED_FILES, SHARED_MEDIA, SPECIAL_THREADS, SUMMARY_LIMIT, TABLE_ORDER, TENANT_USERS, Directory, TeamsCase, build_directory, describe_system_message, extract_app_tables, extract_conversations, extract_follows, extract_links, extract_people, extract_user_profiles, extract_workspace,extract_meetings, extract_messages, extract_notifications, log_event_entry, mark_threads,notification_entry, shared_file_fields, shared_media_rows, store_key, teams_records, title_map, with_folded
from teamsleuth.util import NO_TIME, fmt_ts, html_to_text, shorten, ts_key
from teamsleuth.casebase import (
    APPLICATION_ID,
    CLASSES,
    EXTENSION,
    FORMAT_VERSION,
    PACKED_VERSION,
    READS_UP_TO,
    ROW_TABLES,
    TAG,
    UNSAVED_DUMP_FIELDS,
    _dump_json,
    encode,
    every_copy,
    from_json,
    source_parts,
    to_json,
    unpack,
)
from teamsleuth.casemessages import (
    CONVERSATION_PEOPLE,
    MESSAGE_ENTRIES,
    OLD_CALL_TEXT,
    TITLED_SUMMARIES,
    TITLE_QUOTES,
    attribute_old_messages,
    complete_old_deletions,
    complete_shared_files,
    credit_old_calls,
    credit_old_copies,
    mark_old_threads,
    name_wordless_messages,
    refresh_call_text,
    refresh_conversation_people,
    refresh_previews,
    requote,
    retitle,
    separate_follows,
)
from teamsleuth.casetables import (
    ARRIVAL_DETAIL,
    BARE_SECONDS,
    MOVED_TABLES,
    OLD_FEED_CATEGORY,
    OLD_FEED_TIMELINE,
    RAW_SCOPE,
    WORKSPACE_TABLES,
    add_missing_state_rows,
    add_missing_tenant_users,
    build_user_profiles,
    correct_log_times,
    embedded_settings,
    move_notifications,
    move_tags,
    rebuild_tables,
    repair_times,
    reread_log,
)
from teamsleuth.caseupgrade import (
    LATER_TABLES,
    MISSING_NOT_COLLECTED,
    MISSING_NOT_COLLECTED_KEY,
    ROW_LAYOUT,
    TAG_LAYOUTS,
    upgrade,
)


PACK_LEVEL = 3
PARTIAL_SUFFIX = ".partial"
BATCH = 500
TABLES_KEY = "tables"
PROBLEMS_ROWS = "file_problems"
TAG_ROWS_KEY = "tag_row_layout"
META_FIELDS = ("name", "number", "examiner", "notes", *REPORT_FIELDS)
DIGEST_KEY = "content_sha256"
AUDIT_BASE_KEY = "audit_base"
AUDIT_SCHEMA = """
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
CARRIED_TABLES = (
    ("sources", ("id", "path", "size", "sha256", "chunks")),
    ("source_chunks", ("source", "seq", "data")),
    ("audit", ("id", "time", "user", "host", "app", "action", "detail", "chain")),
)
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


def _batches(items: Sequence[Any], size: int = BATCH) -> Iterator[Sequence[Any]]:
    """Give a list in batches."""
    for start in range(0, len(items), size):
        yield items[start : start + size]


def content_digest(connection: sqlite3.Connection, progress: Progress | None = None, cancel: Cancel | None = None) -> str:
    """Compute the checksum of the records and tables stored in a case file."""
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


def carry_over(connection: sqlite3.Connection, previous: PathLike, cancel: Cancel | None = None, wanted: Callable[[str], bool] | None = None) -> dict[str, str]:
    """Copy the embedded files and the audit trail of an earlier case file into a new one, and give the details to keep."""
    left_out: set[Any] = set()
    old = open_case_file(previous)
    try:
        details = dict(old.execute("SELECT key, value FROM meta"))
        present = {name for name, in old.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        connection.execute(AUDIT_SCHEMA)
        for table, columns in CARRIED_TABLES:
            if table not in present:
                continue
            for row in old.execute(f"SELECT {', '.join(columns)} FROM {table}"):
                check_cancel(cancel)
                if wanted and table == "sources" and not wanted(row[1]):
                    left_out.add(row[0])
                    continue
                if table == "source_chunks" and row[0] in left_out:
                    continue
                connection.execute(f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})", row)
    finally:
        old.close()
    return {AUDIT_BASE_KEY: details.get(AUDIT_BASE_KEY, details.get(DIGEST_KEY, "")), **({"created_utc": details["created_utc"]} if "created_utc" in details else {})}


def save_case(
    path: PathLike,
    case: TeamsCase,
    meta: Mapping[str, Any],
    embed: Collection[str] = (),
    progress: Progress | None = None,
    cancel: Cancel | None = None,
    tags: dict[str, Any] | None = None,
    searches: list[Any] | None = None,
    compress: bool = False,
    previous: PathLike | None = None,
    embed_from: list[Artifact] | None = None,
    carry_wanted: Callable[[str], bool] | None = None,
) -> int:
    """Save a case to a case file, giving how many source files were embedded."""
    version = PACKED_VERSION if compress else FORMAT_VERSION

    def pack(text: str) -> str | bytes:
        """Compress text if the case file is compressed."""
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
        carried = carry_over(connection, previous, cancel, carry_wanted) if previous else {}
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
        if case.accounts:
            connection.execute("INSERT INTO rows VALUES ('accounts', 0, ?)", (pack(to_json(case.accounts)),))
        if tags:
            connection.execute("INSERT INTO rows VALUES ('tags', 0, ?)", (json.dumps(tags, separators=(",", ":")),))
        if searches:
            connection.execute("INSERT INTO rows VALUES ('searches', 0, ?)", (json.dumps(searches, separators=(",", ":")),))
        files = [file for artifact in (case.artifacts if embed_from is None else embed_from) if artifact.kind in embed for file in sources.artifact_files(artifact)]
        stored = {sources.key_of(name) for name, in connection.execute("SELECT path FROM sources")}
        files = [file for file in files if sources.key_of(file) not in stored]
        count, failed = sources.embed_files(connection, files, progress, cancel) if files else (0, {})
        tried = {sources.key_of(file) for file in files}
        problems = [item for item in case.file_problems if item["problem"] != reading.NOT_EMBEDDED or (previous and sources.key_of(item["path"]) not in tried)]
        problems += [{"path": file, "problem": reading.NOT_EMBEDDED, "reason": reason} for file, reason in failed.items()]
        if problems:
            connection.execute("INSERT INTO rows VALUES (?, 0, ?)", (PROBLEMS_ROWS, pack(to_json(problems))))
        details = {
            "format": str(version),
            "compressed": "1" if compress else "0",
            "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            "app_version": __version__,
            "root": case.root,
            "embedded_files": str(len(stored) + count),
            TABLES_KEY: ",".join(ROW_TABLES),
            DIGEST_KEY: content_digest(connection, progress, cancel),
            **{f"case_{key}": meta.get(key, "") for key in META_FIELDS},
            **carried,
        }
        connection.executemany("INSERT INTO meta VALUES (?, ?)", details.items())
        connection.commit()
    except BaseException:
        connection.close()
        Path(partial).unlink(missing_ok=True)
        raise
    connection.close()
    os.replace(partial, path)
    case.file_problems = problems
    return count


def read_meta(path: PathLike) -> dict[str, str]:
    """Read the details stored in a case file."""
    connection = open_case_file(path)
    try:
        return {key: value for key, value in connection.execute("SELECT key, value FROM meta")}
    finally:
        connection.close()


def write_meta(path: PathLike, meta: Mapping[str, Any]) -> None:
    """Write the case details into a case file."""
    connection = sqlite3.connect(path)
    try:
        connection.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)", [(f"case_{key}", meta.get(key, "")) for key in META_FIELDS])
        connection.commit()
    finally:
        connection.close()


def write_tags(path: PathLike, tags: dict[str, Any]) -> None:
    """Write the tags and notes into a case file."""
    connection = sqlite3.connect(path)
    try:
        connection.execute("INSERT OR REPLACE INTO rows VALUES ('tags', 0, ?)", (json.dumps(tags, separators=(",", ":")),))
        connection.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (TAG_ROWS_KEY, ROW_LAYOUT))
        connection.commit()
    finally:
        connection.close()


def write_searches(path: PathLike, searches: list[Any]) -> None:
    """Write the saved searches into a case file."""
    connection = sqlite3.connect(path)
    try:
        connection.execute("INSERT OR REPLACE INTO rows VALUES ('searches', 0, ?)", (json.dumps(searches, separators=(",", ":")),))
        connection.commit()
    finally:
        connection.close()


def open_case_file(path: PathLike) -> sqlite3.Connection:
    """Open a case file read-only, after checking that it is one this version can read."""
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


def case_meta(details: Mapping[str, str]) -> dict[str, str]:
    """Pick the case details out of the details stored in a case file."""
    return {key: details.get(f"case_{key}", "") for key in META_FIELDS}


def load_case(path: PathLike, progress: Progress | None = None, cancel: Cancel | None = None) -> TeamsCase:
    """Load a case from a case file."""
    connection = open_case_file(path)
    try:
        details = {key: value for key, value in connection.execute("SELECT key, value FROM meta")}
        total = connection.execute("SELECT COUNT(*) FROM records").fetchone()[0] + connection.execute("SELECT COUNT(*) FROM rows").fetchone()[0] or 1
        records: list[Any]
        records, done = [], 0
        for number, (text,) in enumerate(connection.execute("SELECT data FROM records ORDER BY id"), 1):
            records.append(from_json(unpack(text)))
            done += 1
            if number % BATCH == 0:
                check_cancel(cancel)
                if progress:
                    progress("Loading raw records", done, total)
        by_dump: dict[int, list[Any]] = {number: [] for number, in connection.execute("SELECT id FROM dumps")}
        for record_id, dump_id in connection.execute("SELECT id, dump FROM records ORDER BY id"):
            by_dump[dump_id].append(records[record_id])
        dumps: list[IdbDump] = []
        for number, (text,) in enumerate(connection.execute("SELECT data FROM dumps ORDER BY id")):
            dump = from_json(text)
            dump.records = by_dump[number]
            dumps.append(dump)
        case = TeamsCase(root=details.get("root", ""), dumps=dumps, compressed=details.get("compressed") == "1", meta=case_meta(details) | {"path": str(path), "created_utc": details.get("created_utc", "")})
        for name in (*ROW_TABLES, "artifacts", "info", "directory", "accounts", PROBLEMS_ROWS, *EDITABLE_TABS):
            rows: list[Any] = []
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
            elif name == PROBLEMS_ROWS:
                case.file_problems = rows[0] if rows else []
            elif name == "tags":
                case.tags = rows[0] if rows else {}
            elif name == "searches":
                case.searches = rows[0] if rows else []
            else:
                setattr(case, name, rows[0] if rows else None)
        case.info = case.info or {}
        case.accounts = case.accounts or {}
        upgrade(case, details.get(TABLES_KEY, "").split(","), details.get(TAG_ROWS_KEY, ""), progress, cancel)
        return case
    finally:
        connection.close()
