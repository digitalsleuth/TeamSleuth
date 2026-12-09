"""Reads the Teams data that Safari (WebKit) keeps in its website data folders: IndexedDB and Local Storage."""

from __future__ import annotations

import contextlib
import os
import re
import sqlite3
from collections import Counter
from collections.abc import Collection, Iterable
from pathlib import Path
from urllib.parse import urlsplit
from typing import Any

from teamsleuth import idb, idbsqlite, log, reading, sources, webkit, wkpages
from teamsleuth.aliases import Cancel, Progress
from teamsleuth.files import SqliteSnapshot
from teamsleuth.reading import PathLike
from teamsleuth.util import loads_loose, long_path, norm_path, teams_site

LABEL = "Safari"
IDB_FOLDER = "IndexedDB"
LS_FOLDER = "LocalStorage"
CACHE_FOLDER = "CacheStorage"
FILES_FOLDER = "FileSystem"
IDB_DATABASE = "IndexedDB.sqlite3"
LS_DATABASE = "localstorage.sqlite3"
LS_LABEL = "Local Storage"
ORIGIN_FILE = "origin"
BLOB_SUFFIX = ".blob"
KEY_PROBLEM = "key not decoded"
UTF16_VERSION = b"2"
TABLES = {"Records", "IDBDatabaseInfo", "ObjectStoreInfo"}
INFO_KEY = "Safari data"
INFO_NOTE = (
    "Teams data from Safari is read by TeamSleuth’s own Safari reader. "
    "Older and deleted versions are recovered from the write-ahead log where possible, and are marked “unverified” because they cannot be proven whole."
)
HASH_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
Row = tuple[Any, ...]


def is_site_hash(name: str) -> bool:
    """Tell whether a folder name looks like the hash Safari names a site folder with."""
    return bool(HASH_RE.match(name))


def origin_of(site: PathLike) -> str:
    """Give the address of the site whose data a folder holds, from the origin file beside its storage folders, or an empty text."""
    try:
        return webkit.read_origin(reading.read_bytes(sources.resolve(Path(site) / ORIGIN_FILE)))[1]
    except (OSError, ValueError):
        return ""


def host_of(site: PathLike) -> str:
    """Give the host name of the site whose data a folder holds."""
    return urlsplit(origin_of(site)).hostname or ""


def in_dumps(dumps: Iterable[idb.IdbDump]) -> bool:
    """Tell whether any IndexedDB source was read from Safari."""
    return any(dump.kind == "indexeddb" and idb.from_safari(name for name, _ in dump.files) for dump in dumps)


def holds_teams(data: PathLike) -> bool:
    """Tell whether Safari's website data folder holds the data of a Teams site."""
    try:
        return any(
            teams_site(host_of(site.path))
            for top in os.scandir(data)
            if top.is_dir()
            for site in os.scandir(top.path)
            if site.is_dir() and (Path(site.path) / IDB_FOLDER).is_dir()
        )
    except OSError:
        return False


def _has_origin(folder: Path) -> bool:
    """Tell whether the origin file of a site lies beside a storage folder."""
    return os.path.isfile(long_path(folder.parent / ORIGIN_FILE))


def _holds(path: PathLike, files: Any, folder: str, database: str) -> bool:
    """Tell whether a folder is a Safari storage folder of one kind, going by its name and the sibling origin file."""
    path = Path(path)
    if path.name != folder or not _has_origin(path):
        return False
    try:
        return any((path / name / database).is_file() for name in os.listdir(path)) if database == IDB_DATABASE else (path / database).is_file()
    except OSError:
        return False


def is_database_folder(path: PathLike, files: Any = None) -> bool:
    """Tell whether a folder holds the IndexedDB databases of a site, as Safari keeps them."""
    return _holds(path, files, IDB_FOLDER, IDB_DATABASE)


def is_cache_folder(path: PathLike, files: Any = None) -> bool:
    """Tell whether a folder holds the Cache Storage of a site, as Safari keeps it."""
    path = Path(path)
    return path.name == CACHE_FOLDER and _has_origin(path)


def is_private_folder(path: PathLike) -> bool:
    """Tell whether a folder is a site's private file system, as Safari keeps it."""
    path = Path(path)
    return path.name == FILES_FOLDER and _has_origin(path)


def is_storage_folder(path: PathLike, files: Any = None) -> bool:
    """Tell whether a folder holds the Local Storage of a site, as Safari keeps it."""
    return _holds(path, files, LS_FOLDER, LS_DATABASE)


def _name(raw: Any, utf16: bool) -> str:
    """Read a name that Safari stored as bytes in one of two encodings."""
    if not isinstance(raw, bytes):
        return str(raw or "")
    return raw.decode("utf-16-le" if utf16 or b"\x00" in raw else "utf-8", "replace")


def _holds_database(image: Path) -> bool:
    """Tell whether a database file holds an IndexedDB database."""
    connection = sqlite3.connect(f"{image.as_uri()}?mode=ro&immutable=1", uri=True)
    with contextlib.closing(connection):
        tables = {name for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        return TABLES <= tables and bool(connection.execute("SELECT count(*) FROM IDBDatabaseInfo WHERE key = 'DatabaseName'").fetchone()[0])


def _read_state(image: Path) -> idbsqlite.State:
    """Read the name, stores and rows of an IndexedDB database file."""
    connection = sqlite3.connect(f"{image.as_uri()}?mode=ro&immutable=1", uri=True)
    connection.text_factory = bytes
    with contextlib.closing(connection):
        info = dict(connection.execute("SELECT key, value FROM IDBDatabaseInfo"))
        utf16 = info.get(b"MetadataVersion") == UTF16_VERSION
        stores = {int(number): _name(name, False) for number, name in connection.execute("SELECT id, name FROM ObjectStoreInfo")}
        state = idbsqlite.State(_name(info.get(b"DatabaseName"), utf16), stores=stores)
        names: dict[Any, str] = {}
        try:
            files = dict(connection.execute("SELECT blobURL, fileName FROM BlobFiles"))
            for record, url in connection.execute("SELECT objectStoreRow, blobURL FROM BlobRecords ORDER BY rowid"):
                if url in files:
                    names[record] = f"{names[record]} {_name(files[url], False)}" if record in names else _name(files[url], False)
        except sqlite3.Error as failure:
            state.no_blobs = True
            state.errors.append(f"blob names not read ({failure})")
        try:
            for store, key, value, record in connection.execute("SELECT objectStoreID, CAST(key AS BLOB), CAST(value AS BLOB), recordID FROM Records"):
                state.rows[(int(store), bytes(key))] = (None, None, bytes(value) if value is not None else b"", names.get(record, ""))
        except sqlite3.Error as failure:
            state.failed.add(None)
            state.errors.append(str(failure))
        return state


def _failed(record: idb.IdbRecord, error: str, counters: Counter[str], data: Any) -> None:
    """Mark a record as one that could not be decoded."""
    counters["decode_errors"] += 1
    record.error = "; ".join(filter(None, [record.error, error]))
    record.raw_preview = bytes(data)[: idb.RAW_PREVIEW_BYTES].hex() if isinstance(data, bytes) else ""
    if "decode-error" not in record.flags:
        record.flags.append("decode-error")
    log.skipped("IndexedDB record could not be decoded", f"{record.database} / {record.store} / {record.key_text[:60]}: {error}")


def _record(dump: idb.IdbDump, number: int, path: Path, key: tuple[int, bytes], item: idb.Version, row: Row, state: str, counters: Counter[str]) -> idb.IdbRecord:
    """Build a record from a database row."""
    store_id, raw_key = key
    _, _, data, names = row
    database = dump.databases[number]
    record = idb.IdbRecord(
        source=dump.path,
        origin=database.origin,
        database=database.name,
        database_id=number,
        store=database.stores.get(store_id, f"store#{store_id}"),
        store_id=store_id,
        key=None,
        key_text="",
        value=None,
        state=state,
        seq=item.seq,
        offset=item.offset,
        files=list(item.files),
    )
    record.flags.extend(idb.storage_flags(item, state, set(), set()))
    try:
        record.key = webkit.decode_key(raw_key)
        record.key_text = idb.key_text(record.key)
    except Exception as failure:
        counters["unparsed_keys"] += 1
        record.key_text = raw_key.hex()
        _failed(record, f"{KEY_PROBLEM}: {type(failure).__name__}: {failure}", counters, raw_key)
    if item.kind == idb.DELETED_KIND:
        return record
    try:
        record.value, _ = webkit.decode_value(data)
    except Exception as failure:
        _failed(record, f"{type(failure).__name__}: {failure}", counters, data)
    for name in filter(None, names.split(" ")):
        blob = path.parent / name
        exists = sources.is_file(blob)
        record.blobs.append({"type": "BLOB", "number": 0, "mime": "", "size": sources.size(blob) if exists else None, "filename": None, "path": norm_path(blob), "exists": exists})
    return record


def _readable(raw_key: bytes, data: Any) -> bool:
    """Tell whether a key and value decode."""
    try:
        webkit.decode_key(raw_key)
        webkit.decode_value(data)
    except Exception:
        return False
    return True


def _page_values(replay: Any, history: dict[Any, Any], stores: Collection[Any], cancel: Cancel | None) -> list[Any]:
    """Find the values in log pages and unused space that no rebuilt state holds."""
    held = {(key, row[2]) for key, lists in history.items() for _, row in (*lists[0], *lists[1])}
    usable = replay.wal.page_size - replay.main[idbsqlite.RESERVED_AT]
    found: dict[Any, Any] = {}

    def keep(store: int, raw_key: bytes, data: bytes, frame: int, reasons: tuple[str, ...]) -> None:
        """Keep a value found in a page if it is new, or better trusted than one already found."""
        identity = (store, raw_key), data
        if identity not in held and (identity not in found or len(reasons) < len(found[identity][3])):
            found[identity] = (store, raw_key), frame, (None, None, data, ""), reasons

    for page in idbsqlite.skipped_pages(replay):
        idb.check_cancel(cancel)
        for _, store, raw_key, data, proven in wkpages.listed(page.content, usable, page.lookup):
            keep(store, raw_key, data, page.frame, page.reasons if proven else (*page.reasons, idb.PARTS_FLAG))
    for frame, content, lookup in idbsqlite.every_page(replay):
        idb.check_cancel(cancel)
        inside = {row[1:4] for row in wkpages.listed(content, usable, lookup)}
        for row in wkpages.intact(content, usable):
            if row not in inside:
                keep(*row, frame, (idb.UNUSED_FLAG,))
        for choices in wkpages.freed(content, usable):
            sound = {row for row in choices if row[0] in stores and _readable(row[1], row[2])}
            if len(sound) == 1:
                keep(*next(iter(sound)), frame, (idb.UNUSED_FLAG, idb.REBUILT_FLAG))
    return sorted(found.values(), key=lambda item: (item[0], item[1]))


def _recovered_records(dump: idb.IdbDump, number: int, path: Path, label: str, replay: Any, history: dict[Any, Any], newest_read: bool, counters: Counter[str], cancel: Cancel | None) -> tuple[list[tuple[Any, idb.IdbRecord]], int]:
    """Build the records for values found in log pages and unused space, and count the rows that could not be read."""
    current = {key for key, (sound, _) in history.items() if sound and sound[-1][0].kind != idb.DELETED_KIND}
    records: list[tuple[Any, idb.IdbRecord]]
    records, unread = [], 0
    for key, frame, row, reasons in _page_values(replay, history, dump.databases[number].stores, cancel):
        if reasons and (key[0] not in dump.databases[number].stores or not _readable(key[1], row[2])):
            unread += 1
            continue
        item = idb.Version(0, frame, idbsqlite.PUT_KIND, row[2], [label + idbsqlite.WAL_SUFFIX if frame else label], bool(reasons))
        tally: Counter[str] = Counter()
        record = _record(dump, number, path, key, item, row, idb.UNVERIFIED if reasons else idb.RECOVERED, tally)
        if reasons and record.error:
            unread += 1
            continue
        counters.update(tally)
        record.flags += [*(() if idb.UNUSED_FLAG in reasons else (idb.LOG_PAGE_FLAG,)), *reasons, *((idbsqlite.GONE_FLAG,) if newest_read and key not in current else ())]
        records.append((key, record))
    return records, unread


def _read_database(dump: idb.IdbDump, number: int, path: Path, counters: Counter[str], cancel: Cancel | None) -> None:
    """Read one IndexedDB database file, with its log, into the dump."""
    label = f"{path.parent.name}_{path.name}"
    with contextlib.closing(idbsqlite.Replay(path, cancel, _holds_database, _read_state)) as replay:
        history, name, origin, stores, problems, newest_read = idbsqlite.history_of(replay, (label, label + idbsqlite.WAL_SUFFIX))
        if not name:
            raise sqlite3.DatabaseError("; ".join(replay.problems) or "no IndexedDB tables were found")
        dump.databases[number] = idb.IdbDatabase(number, name, origin or dump.origin, stores)
        start = len(dump.records)
        recovered, unread = _recovered_records(dump, number, path, label, replay, history, newest_read and not problems, counters, cancel)
        extra: dict[Any, list[idb.IdbRecord]] = {}
        for key, record in recovered:
            extra.setdefault(key, []).append(record)
        for count, key in enumerate(sorted({*history, *extra})):
            if count % idb.CHECK_EVERY == 0:
                idb.check_cancel(cancel)
            sound, unverified = history.get(key, ([], []))
            versions = idb.listed_versions([item for item, _ in sound], [item for item, _ in unverified])
            made = [_record(dump, number, path, key, item, row, state, counters) for (item, row), (_, state) in zip((*sound, *unverified), versions)]
            made += extra.get(key, [])
            for record in made:
                record.versions = len(made)
            dump.records += made
            counters["records"] += len(made)
        listed = [record for _, record in recovered]
        unused = sum(idb.UNUSED_FLAG in record.flags for record in listed)
        idbsqlite.report(
            dump,
            path.with_name(label),
            replay,
            start,
            problems,
            newest_read,
            (
                (sum(record.state == idb.RECOVERED for record in listed), "value(s) that no rebuilt state holds were recovered by reading log pages one by one"),
                (sum(record.state == idb.UNVERIFIED for record in listed) - unused, "further value(s) found that way are shown only as unverified"),
                (unused, "value(s) read from unused space inside pages are shown as unverified"),
                (unread, "further row(s) found in pages could be neither proven nor read, and are not listed"),
            ),
        )


def load(folder: PathLike, progress: Progress | None = None, cancel: Cancel | None = None, only: str | None = None) -> idb.IdbDump:
    """Read the IndexedDB databases of a site into a dump."""
    folder = Path(folder)
    dump = idb.IdbDump(path=norm_path(folder), origin=origin_of(folder.parent))
    databases = sorted(item for item in folder.iterdir() if (item / IDB_DATABASE).is_file())
    for item in databases:
        dump.files += [(f"{item.name}_{name}", size) for name, size in _sizes(item)]
    counters = Counter(records=0, decode_errors=0, unparsed_keys=0)
    for number, item in enumerate(databases, 1):
        idb.check_cancel(cancel)
        if progress:
            progress(f"Reading {item.name}", number, len(databases))
        before = len(dump.records)
        try:
            _read_database(dump, number, item / IDB_DATABASE, counters, cancel)
        except idb.Cancelled:
            raise
        except Exception as failure:
            error = f"{type(failure).__name__}: {failure}"
            dump.stats[item.name] = len(dump.records) - before
            dump.messages.append(idb.STOPPED_NOTE.format(name=item.name, count=len(dump.records) - before, error=error))
            log.warning("%s: %s record(s) read (%s)", item, len(dump.records) - before, error)
    referenced = {blob["path"] for record in dump.records for blob in record.blobs}
    dump.blob_files = [
        {"path": norm_path(path), "size": size, "referenced": norm_path(path) in referenced}
        for item in databases
        for name, size in _sizes(item)
        if name.endswith(BLOB_SUFFIX)
        for path in [item / name]
    ]
    dump.stats.update(counters)
    return dump


def _sizes(folder: Path) -> list[tuple[str, int]]:
    """List the files in a folder with their sizes, by name."""
    with os.scandir(folder) as entries:
        return sorted((entry.name, entry.stat().st_size) for entry in entries if entry.is_file())


def _storage_record(dump: idb.IdbDump, key: Any, value: Any) -> idb.IdbRecord:
    """Build a record from a Local Storage row."""
    name = _name(key, False)
    record = idb.IdbRecord(
        source=dump.path,
        origin=dump.origin,
        database=LS_LABEL,
        database_id=0,
        store=dump.origin,
        store_id=0,
        key=name,
        key_text=name,
        value=None,
        state=idb.CURRENT,
        seq=0,
        offset=0,
        files=[LS_DATABASE],
    )
    try:
        text = webkit.local_storage_value(bytes(value))
        record.value = loads_loose(text) or text
    except Exception as failure:
        record.error = f"{type(failure).__name__}: {failure}"
        record.flags.append("decode-error")
        record.raw_preview = bytes(value)[: idb.RAW_PREVIEW_BYTES].hex() if isinstance(value, bytes) else ""
        log.skipped("Local Storage entry could not be decoded", f"{dump.origin} / {name[:60]}: {record.error}")
    return record


def load_local_storage(folder: PathLike, progress: Progress | None = None, cancel: Cancel | None = None) -> idb.IdbDump:
    """Read the Local Storage of a site into a dump."""
    folder = Path(folder)
    dump = idb.IdbDump(path=norm_path(folder), origin=origin_of(folder.parent), kind="local_storage")
    dump.files = _sizes(folder)
    try:
        snapshot = SqliteSnapshot(folder / LS_DATABASE)
        try:
            snapshot.connection.text_factory = bytes
            for number, (key, value) in enumerate(snapshot.connection.execute("SELECT key, value FROM ItemTable ORDER BY key")):
                if number % idb.CHECK_EVERY == 0:
                    idb.check_cancel(cancel)
                dump.records.append(_storage_record(dump, key, value))
        finally:
            snapshot.close()
    except idb.Cancelled:
        raise
    except Exception as failure:
        error = f"{type(failure).__name__}: {failure}"
        dump.messages.append(idb.STOPPED_NOTE.format(name=LS_DATABASE, count=len(dump.records), error=error))
        log.warning("%s: %s record(s) read (%s)", folder / LS_DATABASE, len(dump.records), error)
    dump.stats.update({LS_DATABASE: len(dump.records), "records": len(dump.records)})
    return dump
