"""Reads the Teams data that Firefox keeps in its storage folders: IndexedDB, Local Storage, the web cache, private files and site details."""

from __future__ import annotations

import base64
import contextlib
import os
import re
import sqlite3
from collections import Counter
from collections.abc import Collection, Iterable, Sequence
from pathlib import Path
from typing import Any

from teamsleuth import checked, ffpages, gecko, idb, idbsqlite, log, reading, sources
from teamsleuth.aliases import Cancel, Progress, Row
from teamsleuth.files import SqliteSnapshot
from teamsleuth.reading import PathLike
from teamsleuth.util import fmt_ts, loads_loose, norm_path

IDB_FOLDER = "idb"
LS_FOLDER = "ls"
LS_DATABASE = "data.sqlite"
LS_LABEL = "Local Storage"
CACHE_FOLDER = "cache"
CACHE_DATABASE = "caches.sqlite"
BODIES_FOLDER = "morgue"
BODY_SUFFIX = ".final"
PRIVATE_FOLDER = "fs"
PRIVATE_DATABASE = "metadata.sqlite"
SITE_FILE = ".metadata-v2"
SITE_PARTS = (IDB_FOLDER, LS_FOLDER, CACHE_FOLDER, PRIVATE_FOLDER, SITE_FILE)
PRIVATE_DEPTH = 32
SITE_FILE_START = 9
LS_PACKED = (0, 1)
LS_ENCODINGS = ("utf-16-le", "utf-8")
LENGTH_PROBLEM = "the value read does not have the length stored with it"
STORAGE_FOLDER = "storage"
STORAGE_KINDS = ("default", "permanent", "temporary")
ORIGIN_RE = re.compile(r"^(?P<scheme>https?)\+\+\+(?P<host>[^+^]+)(?:\+(?P<port>\d+))?(?P<attributes>\^.*)?$", re.I)
LABEL = "Firefox"
FILES_SUFFIX = ".files"
VALUE_PREFIX = "."
FILE_TYPES = {VALUE_PREFIX: "EXTERNAL_VALUE", "-": "MUTABLE_FILE", "/": "WASM_BYTECODE", "\\": "WASM_COMPILED"}
FLAG_SHIFT = 32
INDEX_MASK = 0xFFFFFFFF
COMPRESSED = 1
KEY_PROBLEM = "key not decoded"
NEVER_MISSING = "Not available. The SQLite databases that Firefox, Safari and newer Chromium browsers keep IndexedDB in do not keep the index leftovers this list is built from."
PARTLY_MISSING = "None can come from the SQLite databases (Firefox, Safari or newer Chromium storage) in this case, which do not keep the index leftovers this list is built from."
CHECKSUM_FAILED = "a checksum in this file did not match, so the record read from it is shown as unverified"
INFO_KEY = "Firefox data"
INFO_NOTE = (
    "Teams data from Firefox is read by TeamSleuth’s own Firefox reader. "
    "Older and deleted versions are recovered from the write-ahead log and unused database space where possible, and are marked “unverified” because they cannot be proven whole."
)


def origin_parts(folder_name: str | None) -> tuple[str, str]:
    """Give the host and the address that a site folder name stands for."""
    found = ORIGIN_RE.match(folder_name or "")
    if not found:
        return "", ""
    port = f":{found['port']}" if found["port"] else ""
    return found["host"].lower(), f"{found['scheme'].lower()}://{found['host']}{port}"


def is_database_folder(path: PathLike, files: Collection[str] | None = None) -> bool:
    """Tell whether a folder holds the IndexedDB databases of a site."""
    path = Path(path)
    if path.name.lower() != IDB_FOLDER or not origin_parts(path.parent.name)[0]:
        return False
    if files is None:
        try:
            files = os.listdir(path)
        except OSError:
            return False
    return any(name.endswith(idb.FIREFOX_SUFFIX) for name in files)


def _site_folder(path: PathLike, files: Collection[str] | None, folder: str, database: str) -> bool:
    """Tell whether a folder is a site's folder of one kind, going by its name and the database it holds."""
    path = Path(path)
    if path.name.lower() != folder or not origin_parts(path.parent.name)[0]:
        return False
    return database in files if files is not None else (path / database).is_file()


def is_storage_folder(path: PathLike, files: Collection[str] | None = None) -> bool:
    """Tell whether a folder holds the Local Storage of a site."""
    return _site_folder(path, files, LS_FOLDER, LS_DATABASE)


def is_cache_folder(path: PathLike, files: Collection[str] | None = None) -> bool:
    """Tell whether a folder holds the web cache of a site."""
    return _site_folder(path, files, CACHE_FOLDER, CACHE_DATABASE)


def is_private_folder(path: PathLike, files: Collection[str] | None = None) -> bool:
    """Tell whether a folder holds the private file system of a site."""
    return _site_folder(path, files, PRIVATE_FOLDER, PRIVATE_DATABASE)


def _stored_name(value: Any) -> str:
    """Read a name stored as bytes or text."""
    return value.decode("utf-16-le", "replace") if isinstance(value, bytes) else str(value or "")


def files_below(folder: PathLike) -> dict[str, Path]:
    """Map the name of each file below a folder to its path."""
    return {name: Path(current, name) for current, _, names in os.walk(folder) for name in names}


def private_files(folder: PathLike) -> list[tuple[Path, str]]:
    """List the files of a site's private file system with the names the site gave them."""
    folder = Path(folder)
    on_disk = {name: path for name, path in files_below(folder).items() if not name.startswith(PRIVATE_DATABASE)}
    named: dict[str, str] = {}
    try:
        snapshot = SqliteSnapshot(folder / PRIVATE_DATABASE)
        try:
            connection = snapshot.connection
            parents = dict(connection.execute("SELECT handle, parent FROM Entries"))
            folders = dict(connection.execute("SELECT handle, name FROM Directories"))
            stored = dict(connection.execute("SELECT handle, fileId FROM MainFiles"))
            for handle, name in connection.execute("SELECT handle, name FROM Files"):
                chain, above = [_stored_name(name)], parents.get(handle)
                while above in folders and len(chain) < PRIVATE_DEPTH:
                    chain.append(_stored_name(folders[above]))
                    above = parents.get(above)
                if isinstance(stored.get(handle), bytes):
                    named[base64.b32encode(stored[handle]).decode().rstrip("=")] = "/".join(reversed(chain))
        finally:
            snapshot.close()
    except (OSError, sqlite3.Error) as failure:
        log.warning("The names in %s could not be read (%s); its files are listed without them", folder / PRIVATE_DATABASE, failure)
    return [(path, named.get(name, "")) for name, path in sorted(on_disk.items(), key=lambda pair: named.get(pair[0], pair[0]))]


def site_note(path: PathLike) -> str:
    """Describe the storage details file of a site."""
    try:
        data = reading.read_bytes(sources.resolve(path))
        stamp = fmt_ts(int.from_bytes(data[:8], "big") / 1000)
        persisted = data[SITE_FILE_START - 1]
        found = re.search(rb"https?://", data[SITE_FILE_START:])
        start = SITE_FILE_START + found.start() if found else 0
        address = data[start : start + int.from_bytes(data[start - 4 : start], "big")].decode("utf-8", "replace") if found else ""
    except (OSError, IndexError):
        return "Firefox site storage details: could not be read"
    return (
        f"Firefox site storage details: {address or 'no address found'}; time stored in the file {stamp or '(none)'} UTC "
        f"(Firefox keeps the last access time here); persistent storage: {'yes' if persisted else 'no'}"
    )


def in_dumps(dumps: Iterable[idb.IdbDump]) -> bool:
    """Tell whether any IndexedDB source was read from Firefox."""
    return any(dump.kind == "indexeddb" and idb.from_firefox(name for name, _ in dump.files) for dump in dumps)


def missing_note(dumps: Iterable[idb.IdbDump]) -> str:
    """Say why no missing threads can be listed from SQLite IndexedDB sources, if any are present."""
    kinds = [in_dumps([dump]) or idb.from_safari(name for name, _ in dump.files) or idb.from_sqlite(name for name, _ in dump.files) for dump in dumps if dump.kind == "indexeddb"]
    if not any(kinds):
        return ""
    return NEVER_MISSING if all(kinds) else PARTLY_MISSING


def profile_of(parts: Sequence[str]) -> tuple[Sequence[str], str] | None:
    """Give the profile folder parts above a site folder and the label for its client, or None if it is not one."""
    for number in range(1, len(parts)):
        if parts[number].lower() not in SITE_PARTS or not origin_parts(parts[number - 1])[0]:
            continue
        above = parts[: number - 1]
        if len(above) > 2 and above[-1].lower() in STORAGE_KINDS and above[-2].lower() == STORAGE_FOLDER:
            return above[:-2], f"{LABEL} ({above[-3]})"
        return above, LABEL
    return None


def _failed(record: idb.IdbRecord, error: str, counters: Counter[str], data: Any) -> None:
    """Mark a record as one that could not be decoded."""
    counters["decode_errors"] += 1
    record.error = "; ".join(filter(None, [record.error, error]))
    record.raw_preview = bytes(data)[: idb.RAW_PREVIEW_BYTES].hex() if isinstance(data, bytes) else ""
    if "blob-missing" not in record.flags and "decode-error" not in record.flags:
        record.flags.append("decode-error")
    log.skipped("IndexedDB record could not be decoded", f"{record.database} / {record.store} / {record.key_text[:60]}: {error}")


def _entry(token: str, folder: Path) -> tuple[str, int, Path] | None:
    """Read a file reference of a record into its kind, number and path."""
    prefix = token[:1] if token[:1] in FILE_TYPES else ""
    number = token[len(prefix) :]
    return (prefix, int(number), folder / number) if number.isascii() and number.isdigit() else None


def _external(dump: idb.IdbDump, record: idb.IdbRecord, folder: Path, tokens: list[str], stored: int) -> bytes:
    """Read a value that Firefox stored in a separate file."""
    flags, position = stored >> FLAG_SHIFT, stored & INDEX_MASK
    record.flags.append("blob-wrapped")
    entry = _entry(tokens[position], folder) if position < len(tokens) else None
    if entry is None or entry[0] != VALUE_PREFIX:
        raise ValueError("the record does not say which file holds its value")
    path = entry[2]
    if not sources.is_file(path):
        record.flags.append("blob-missing")
        raise FileNotFoundError(f"the value is stored in a separate file that is not present ({norm_path(path)})")
    if sources.size(path) > checked.UNPACKED_LIMIT:  # type: ignore[operator]
        raise ValueError("the file holding the value is too large to read")
    data = reading.read_bytes(sources.resolve(path))
    if not flags & COMPRESSED:
        return data
    content, sound = gecko.unframe(data)
    if not sound:
        record.state = idb.UNVERIFIED
        record.flags.append(idb.CHECKSUM_FLAG)
        dump.messages.append(idb.STOPPED_NOTE.format(name=f"{folder.name}/{path.name}", count=1, error=CHECKSUM_FAILED))
        log.warning("%s: %s", path, CHECKSUM_FAILED)
    return content


def _references(tokens: list[str], folder: Path, attached: dict[int, Row]) -> list[Row]:
    """List the files a record refers to."""
    found: list[Row] = []
    for position, token in enumerate(tokens):
        entry = _entry(token, folder)
        if entry is None:
            log.skipped("IndexedDB file reference not read", f"{folder.name}: {token[:40]!r}")
            continue
        prefix, number, path = entry
        about = attached.get(position, {})
        exists = sources.is_file(path)
        size = about.get("size")
        found.append(
            {
                "type": FILE_TYPES.get(prefix) or about.get("__class__", "Blob").upper(),
                "number": number,
                "mime": about.get("type", ""),
                "size": sources.size(path) if size is None and exists else size,
                "filename": about.get("name"),
                "path": norm_path(path),
                "exists": exists,
            }
        )
    return found


def _record(dump: idb.IdbDump, number: int, path: Path, key: tuple[int, bytes], item: idb.Version, row: tuple[Any, Any, Any, Any], state: str, counters: Counter[str]) -> idb.IdbRecord:
    """Build a record from a database row."""
    store_id, raw_key = key
    _, _, data, file_ids = row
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
        record.key = gecko.decode_key(raw_key)
        record.key_text = idb.key_text(record.key)
    except Exception as failure:
        counters["unparsed_keys"] += 1
        record.key_text = raw_key.hex()
        _failed(record, f"{KEY_PROBLEM}: {type(failure).__name__}: {failure}", counters, raw_key)
    if item.kind == idb.DELETED_KIND:
        return record
    folder = path.with_suffix(FILES_SUFFIX)
    tokens = file_ids.split(" ") if file_ids else []
    attached: dict[int, Row] = {}
    try:
        content = _external(dump, record, folder, tokens, data) if isinstance(data, int) else gecko.unpack(data)
        record.value, attached = gecko.decode_value(content)
    except Exception as failure:
        _failed(record, f"{type(failure).__name__}: {failure}", counters, data)
    record.blobs = _references(tokens, folder, attached)
    if tokens and record.state != idb.CURRENT:
        record.flags.append(idb.REUSED_FILE_FLAG)
        if isinstance(data, int) and record.value is not None:
            record.state = idb.UNVERIFIED
    return record


def _connect(image: Path) -> contextlib.closing[sqlite3.Connection]:
    """Open a database file read-only, as a connection that closes when done with."""
    connection = sqlite3.connect(f"{image.as_uri()}?mode=ro&immutable=1", uri=True)
    connection.text_factory = lambda raw: raw.decode("utf-8", "replace")
    return contextlib.closing(connection)


def _holds_database(image: Path) -> bool:
    """Tell whether a database file holds an IndexedDB database with data."""
    with _connect(image) as connection:
        if not connection.execute("SELECT count(*) FROM sqlite_master WHERE name = 'database'").fetchone()[0]:
            return False
        return connection.execute("SELECT count(*) FROM database").fetchone()[0] > 0


def _read_state(image: Path) -> idbsqlite.State:
    """Read the stores and rows of an IndexedDB database file."""
    with _connect(image) as connection:
        name, origin = connection.execute("SELECT name, origin FROM database").fetchone()
        state = idbsqlite.State(name, origin=origin or "", stores=dict(connection.execute("SELECT id, name FROM object_store")))
        known = tuple(sorted(state.stores))
        queries: list[tuple[Any, str, tuple[Any, ...]]]
        queries = [(store, "object_store_id = ?", (store,)) for store in known]
        queries.append((None,f"object_store_id NOT IN ({', '.join('?' * len(known))})", known))
        for store, condition, values in queries:
            try:
                for found, key, data, file_ids in connection.execute(f"SELECT object_store_id, key, data, file_ids FROM object_data WHERE {condition} ORDER BY object_store_id, key", values):
                    state.rows[(found, bytes(key))] = (None, None, data, file_ids)
            except sqlite3.Error as failure:
                state.failed.add(store)
                state.errors.append(str(failure))
        state.errors = list(dict.fromkeys(state.errors))
        return state


def _trust(reasons: Collection[str]) -> tuple[bool, int]:
    """Rank how much a value can be trusted by the reasons for doubt, lower being better."""
    return idb.UNUSED_FLAG in reasons, len(reasons)


def _doubts(row: Any) -> tuple[str, ...]:
    """Give the flags for what makes a row found in a page doubtful."""
    return (*((idb.PARTS_FLAG,) if row.spilled or row.overlapped else ()), *((idb.OVERLAP_FLAG,) if row.overlapped else ()))


def _page_values(replay: Any, history: dict[Any, Any], stores: Collection[Any], cancel: Cancel | None) -> list[Any]:
    """Find the values in log pages and unused space that no rebuilt state holds."""
    held = {(key, row[2], row[3]) for key, lists in history.items() for _, row in (*lists[0], *lists[1])}
    values: dict[Any, list[bytes]] = {}
    for key, data, _ in held:
        if isinstance(data, bytes):
            values.setdefault(key, []).append(data)
    usable = replay.wal.page_size - replay.main[idbsqlite.RESERVED_AT]
    found: dict[Any, Any] = {}

    def keep(row: Any, frame: Any, reasons: tuple[str, ...]) -> None:
        """Keep a value found in a page if it is new, or better trusted than one already found."""
        key = row.store, row.key
        identity = key, row.data, row.file_ids
        if row.spilled and not row.proven and row.here:
            start = row.data[: row.here]
            if any(len(data) == len(row.data) and data.startswith(start) for data in values.get(key, ())):
                return
            identity = key, (len(row.data), start), row.file_ids
        if (key, row.data, row.file_ids) not in held and (identity not in found or _trust(reasons) < _trust(found[identity][3])):
            found[identity] = key, frame, (None, None, row.data, row.file_ids), reasons

    for page in idbsqlite.skipped_pages(replay):
        idb.check_cancel(cancel)
        for row, listed in ffpages.rows(page.content, usable, page.lookup):
            if listed:
                keep(row, page.frame, page.reasons if row.proven else (*page.reasons, idb.PARTS_FLAG))
    for frame, content, lookup in idbsqlite.every_page(replay):
        idb.check_cancel(cancel)
        for row, _ in ffpages.rows(content, usable, lookup):
            keep(row, frame, (idb.UNUSED_FLAG, *_doubts(row)))
        for choices in ffpages.freed(content, usable, lookup):
            sound = [row for row in choices if isinstance(row.data, bytes) and row.store in stores and _readable(row.key, row.data)]
            if len({(row.store, row.key, row.data) for row in sound}) == 1:
                keep(sound[0], frame, (idb.UNUSED_FLAG, idb.REBUILT_FLAG, *_doubts(sound[0])))
    return sorted(found.values(), key=lambda item: (item[0], item[1]))


def _readable(raw_key: bytes, data: Any) -> bool:
    """Tell whether a key and value decode."""
    try:
        gecko.decode_key(raw_key)
        if isinstance(data, bytes):
            gecko.decode_value(gecko.unpack(data))
    except Exception:
        return False
    return True


def _recovered_records(dump: idb.IdbDump, number: int, path: Path, replay: Any, history: dict[Any, Any], newest_read: Any, counters: Counter[str], cancel: Cancel | None) -> tuple[list[tuple[Any, idb.IdbRecord]], int]:
    """Build the records for values found in log pages and unused space, and count the rows that could not be read."""
    current = {key for key, (sound, _) in history.items() if sound and sound[-1][0].kind != idb.DELETED_KIND}
    records: list[tuple[Any, idb.IdbRecord]]
    records, unread = [], 0
    for key, frame, row, reasons in _page_values(replay, history, dump.databases[number].stores, cancel):
        if reasons and (key[0] not in dump.databases[number].stores or not _readable(key[1], row[2])):
            unread += 1
            continue
        item = idb.Version(0, frame, idbsqlite.PUT_KIND, row[2], [path.name + idbsqlite.WAL_SUFFIX if frame else path.name], bool(reasons))
        tally: Counter[str] = Counter()
        record = _record(dump, number, path, key, item, row, idb.UNVERIFIED if reasons else idb.RECOVERED, tally)
        if reasons and record.error:
            unread += 1
            continue
        counters.update(tally)
        record.flags = [flag for flag in record.flags if flag != idb.CHECKSUM_FLAG or not reasons or isinstance(row[2], int)]
        record.flags += [*(() if idb.UNUSED_FLAG in reasons else (idb.LOG_PAGE_FLAG,)), *reasons, *((idbsqlite.GONE_FLAG,) if newest_read and key not in current else ())]
        records.append((key, record))
    return records, unread


def _read_database(dump: idb.IdbDump, number: int, path: Path, counters: Counter[str], cancel: Cancel | None) -> None:
    """Read one IndexedDB database file, with its log, into the dump."""
    with contextlib.closing(idbsqlite.Replay(path, cancel, _holds_database, _read_state)) as replay:
        history, name, origin, stores, problems, newest_read = idbsqlite.history_of(replay, (path.name, path.name + idbsqlite.WAL_SUFFIX))
        if not name:
            raise sqlite3.DatabaseError("; ".join(replay.problems) or "no IndexedDB tables were found")
        dump.databases[number] = idb.IdbDatabase(number, name, origin or dump.origin, stores)
        start = len(dump.records)
        recovered, unread = _recovered_records(dump, number, path, replay, history, newest_read and not problems, counters, cancel)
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
            path,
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


def _files(folder: PathLike) -> list[tuple[str, int, Path]]:
    """List the files in a folder with their sizes, by name."""
    with os.scandir(folder) as entries:
        return sorted(((entry.name, entry.stat().st_size, Path(entry.path)) for entry in entries if entry.is_file()), key=lambda found: found[0])


def _storage_record(dump: idb.IdbDump, row: tuple[Any, ...]) -> idb.IdbRecord:
    """Build a record from a Local Storage row."""
    key, length, conversion, compression, value = row
    record = idb.IdbRecord(
        source=dump.path,
        origin=dump.origin,
        database=LS_LABEL,
        database_id=0,
        store=dump.origin,
        store_id=0,
        key=str(key),
        key_text=str(key),
        value=None,
        state=idb.CURRENT,
        seq=0,
        offset=0,
        files=[LS_DATABASE],
    )
    try:
        if compression not in LS_PACKED or conversion not in range(len(LS_ENCODINGS)):
            raise ValueError(f"unknown way of storing a value (conversion {conversion}, compression {compression})")
        raw = gecko.unpack(value) if compression else bytes(value)
        text = raw.decode(LS_ENCODINGS[conversion], "replace")
        record.value = loads_loose(text) or text
        if len(text.encode("utf-16-le", "surrogatepass")) // 2 != length:
            raise ValueError(LENGTH_PROBLEM)
    except Exception as failure:
        record.error = f"{type(failure).__name__}: {failure}"
        record.flags.append("decode-error")
        record.raw_preview = bytes(value)[: idb.RAW_PREVIEW_BYTES].hex() if isinstance(value, bytes) else ""
        log.skipped("Local Storage entry could not be decoded", f"{dump.origin} / {str(key)[:60]}: {record.error}")
    return record


def load_local_storage(folder: PathLike, progress: Progress | None = None, cancel: Cancel | None = None) -> idb.IdbDump:
    """Read the Local Storage of a site into a dump."""
    folder = Path(folder)
    dump = idb.IdbDump(path=norm_path(folder), origin=origin_parts(folder.parent.name)[1], kind="local_storage")
    dump.files = [(name, size) for name, size, _ in _files(folder)]
    try:
        snapshot = SqliteSnapshot(folder / LS_DATABASE)
        try:
            for number, row in enumerate(snapshot.connection.execute("SELECT key, utf16_length, conversion_type, compression_type, value FROM data ORDER BY key")):
                if number % idb.CHECK_EVERY == 0:
                    idb.check_cancel(cancel)
                dump.records.append(_storage_record(dump, row))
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


def load(folder: PathLike, progress: Progress | None = None, cancel: Cancel | None = None, only: str | None = None) -> idb.IdbDump:
    """Read the IndexedDB databases of a site into a dump, or only the named database."""
    folder = Path(folder)
    dump = idb.IdbDump(path=norm_path(folder), origin=origin_parts(folder.parent.name)[1])
    dump.files = [(name, size) for name, size, _ in _files(folder) if only is None or name.removesuffix(idbsqlite.WAL_SUFFIX) == only]
    counters = Counter(records=0, decode_errors=0, unparsed_keys=0)
    databases = [name for name, _ in dump.files if name.endswith(idb.FIREFOX_SUFFIX)]
    for number, name in enumerate(databases, 1):
        idb.check_cancel(cancel)
        if progress:
            progress(f"Reading {name}", number, len(databases))
        before = len(dump.records)
        try:
            _read_database(dump, number, folder / name, counters, cancel)
        except idb.Cancelled:
            raise
        except Exception as failure:
            error = f"{type(failure).__name__}: {failure}"
            dump.stats[name] = len(dump.records) - before
            dump.messages.append(idb.STOPPED_NOTE.format(name=name, count=len(dump.records) - before, error=error))
            log.warning("%s: %s record(s) read (%s)", folder / name, len(dump.records) - before, error)
    referenced = {item["path"] for record in dump.records for item in record.blobs}
    dump.blob_files = [
        {"path": norm_path(path), "size": size, "referenced": norm_path(path) in referenced}
        for files in sorted(folder.glob(f"*{FILES_SUFFIX}"))
        if files.is_dir() and (only is None or files.name == Path(only).with_suffix(FILES_SUFFIX).name)
        for _, size, path in _files(files)
    ]
    dump.stats.update(counters)
    return dump
