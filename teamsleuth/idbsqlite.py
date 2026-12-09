"""Reads Chromium's newer SQLite-based IndexedDB storage, rebuilding earlier states from the write-ahead log."""

from __future__ import annotations

import atexit
import base64
import contextlib
import hashlib
import io
import os
import shutil
import sqlite3
import struct
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

import snappy
import zstd
from dfindexeddb.indexeddb.chromium import blink, definitions
from dfindexeddb.indexeddb.chromium import record as chrome

from teamsleuth import checked, idb, log, reading, sources
from teamsleuth.aliases import Cancel, Progress, Rows
from teamsleuth.files import SQLITE_MAGIC
from teamsleuth.util import from_units, make_temp_dir, norm_path, read_varint

WAL_SUFFIX = "-wal"
LEGACY_BLOBS_SUFFIX = "_"
WRAPPED_HEADER = bytes((definitions.BlinkSerializationTag.VERSION, definitions.REQUIRES_PROCESSING_SSV_PSEUDO_VERSION, definitions.REPLACE_WITH_BLOB))
TEMP_PREFIX = "teamsleuth_idbsqlite_"
_extracted: dict[Any, Path] = {}
WAL_MAGIC = 0x377F0682
WAL_HEADER_BYTES = 32
WAL_HEADER_SUMMED = 24
FRAME_HEADER_BYTES = 24
FRAME_HEADER_SUMMED = 8
PAGE_SIZES = tuple(1 << bits for bits in range(9, 17))
PAGE_SIZE_AT = slice(16, 18)
RESERVED_AT = 20
PUT_KIND = "PUT"
FILE_OBJECT = 1
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
RECORDS_QUERY = "SELECT row_id, object_store_id, compression_type, key, value FROM records"
BLOBS_QUERY = (
    "SELECT r.record_row_id, b.row_id, b.object_type, b.mime_type, b.size_bytes, b.file_name, b.bytes IS NOT NULL "
    "FROM blob_references r JOIN blobs b ON b.row_id = r.blob_row_id WHERE r.record_row_id IS NOT NULL ORDER BY r.row_id"
)
CHECKSUM_FAILED = "a frame of the write-ahead log failed its checksum, so what it and the frames after it hold is shown only as unverified"
TABLE_LEAF = 0x0D
RECORD_COLUMNS = 5
SERIAL_INTEGERS = {1: 1, 2: 2, 3: 3, 4: 4, 5: 6, 6: 8}
SERIAL_ONE = 9
SERIAL_ZERO = 8
SERIAL_BLOB = 12
GONE_FLAG = "no-current-record"
UNCHECKABLE_FLAG = "log-page-not-checkable"
UNFINISHED_FLAG = "unfinished-write"
LABEL = "Chromium SQLite storage"
INFO_KEY = "Chromium SQLite storage"
INFO_NOTE = (
    "Some IndexedDB data is in Chromium’s newer storage, one SQLite file per database. SQLite reads these files; the decoder library decodes their keys and values. "
    "Older and deleted versions can come only from earlier pages still in a database’s write-ahead log (-wal file): each state that log can still show exactly is compared with the next. "
    "Where there is no -wal file, as after the browser is closed normally, only current records exist. In record details the sequence is the number of the write-ahead log commit in which a version "
    "was first seen, 0 being the main database file. A version that came and went between two such states cannot be seen that way. The pages that no such state holds are then read one by one "
    "(frames of states that could not be rebuilt, frames left from before the log last restarted, an unfinished write, and database-file pages older than the log): values found only there are marked "
    "“recovered”, or “unverified” where the page or the parts of the value could not be proven. Their place among the other versions is not known. One whose parts could not be proven to belong together "
    "can be stitched from unrelated data: it, and any table row built from it, is shown as “unverified, may be stitched”. Unused space within pages was not searched. "
    "No Missing threads can be listed from this storage. The main database file carries no checksums, so damage to it cannot be detected that way; the write-ahead log’s frames are checked where they can be."
)
Key = tuple[Any, bytes]
StoredRow = tuple[Any, ...]
Versions = list[tuple[idb.Version, StoredRow]]
History = dict[Key, tuple[Versions, Versions]]
Lookup = Callable[[int], tuple[bytes | None, bool]]
OldPages = dict[int, tuple[int, bytes, tuple[str, ...]]]
Recovered = tuple[Key, int, StoredRow, tuple[str, ...]]


@dataclass
class Commit:
    pages: dict[int, bytes]
    size: int
    unverified: bool = False
    frames: dict[int, int] = field(default_factory=dict)


@dataclass
class Wal:
    page_size: int = 0
    commits: list[Commit] = field(default_factory=list)
    leftover: int = 0
    unfinished: int = 0
    doubtful: int = 0
    problem: str = ""
    pending: Commit = field(default_factory=lambda: Commit({}, 0))
    old_start: int = 0
    order: str = ""


@dataclass
class LogPage:
    frame: int
    content: bytes
    reasons: tuple[str, ...]
    lookup: Lookup


@dataclass
class State:
    name: str = ""
    version: int = 0
    stores: dict[int, str] = field(default_factory=dict)
    rows: dict[Key, StoredRow] = field(default_factory=dict)
    failed: set[Any] = field(default_factory=set)
    no_blobs: bool = False
    errors: list[str] = field(default_factory=list)
    origin: str = ""


def _key_value(value: Any) -> Any:
    """Convert the text in a decoded key back to its stored form."""
    if isinstance(value, str):
        return from_units(value)
    return [_key_value(item) for item in value] if isinstance(value, list) else value


def is_database_folder(path: reading.PathLike, files: Iterable[str] | None = None) -> bool:
    """Tell whether a folder holds an SQLite IndexedDB database."""
    path = Path(path)
    if files is None:
        try:
            files = os.listdir(path)
        except OSError:
            return False
    return any(idb.SQLITE_NAME_RE.match(name) and _could_be_database(path / name) for name in files)


def _could_be_database(path: Path) -> bool:
    """Tell whether a file begins as an SQLite database."""
    with reading.unrecorded():
        try:
            with reading.whole(sources.resolve(path)) as handle:
                return handle.read(len(SQLITE_MAGIC)) == SQLITE_MAGIC
        except PermissionError:
            return reading.INDEXEDDB_FOLDER in path.parts
        except OSError:
            return False


def in_dumps(dumps: Iterable[idb.IdbDump]) -> bool:
    """Tell whether any dump holds an SQLite IndexedDB database."""
    return any(dump.kind == "indexeddb" and idb.from_sqlite(name for name, _ in dump.files) for dump in dumps)


def _checksum(data: bytes, order: str, first: int, second: int) -> tuple[int, int]:
    """Add data to a write-ahead log checksum."""
    words = struct.unpack(f"{order}{len(data) // 4}I", data)
    for left, right in zip(words[::2], words[1::2]):
        first = (first + left + second) & 0xFFFFFFFF
        second = (second + right + first) & 0xFFFFFFFF
    return first, second


def read_wal(data: bytes, cancel: Cancel | None = None) -> Wal:
    """Read the frames of a write-ahead log into commits."""
    if not data:
        return Wal()
    if len(data) < WAL_HEADER_BYTES:
        return Wal(problem="the write-ahead log is shorter than its header")
    magic, _, page_size = struct.unpack(">3I", data[:12])
    if magic & ~1 != WAL_MAGIC or page_size not in PAGE_SIZES:
        return Wal(problem="the write-ahead log does not begin as one")
    order = ">" if magic & 1 else "<"
    running = _checksum(data[:WAL_HEADER_SUMMED], order, 0, 0)
    sound = running == struct.unpack(">2I", data[WAL_HEADER_SUMMED:WAL_HEADER_BYTES])
    pending: dict[int, bytes]
    frames: dict[int, int]
    wal, pending, frames, length = Wal(page_size, order=order), {}, {}, FRAME_HEADER_BYTES + page_size
    for frame, offset in enumerate(range(WAL_HEADER_BYTES, len(data) - length + 1, length), 1):
        idb.check_cancel(cancel)
        head, page = data[offset : offset + FRAME_HEADER_BYTES], data[offset + FRAME_HEADER_BYTES : offset + length]
        if head[8:16] != data[16:24]:
            wal.leftover = (len(data) - offset) // length
            wal.old_start = offset
            break
        if sound:
            running = _checksum(page, order, *_checksum(head[:FRAME_HEADER_SUMMED], order, *running))
            sound = running == struct.unpack(">2I", head[16:])
        wal.doubtful += not sound
        number, size = struct.unpack(">2I", head[:FRAME_HEADER_SUMMED])
        pending[number], frames[number] = page, frame
        wal.unfinished += 1
        if size:
            wal.commits.append(Commit(pending, size, not sound, frames))
            pending, frames, wal.unfinished = {}, {}, 0
    wal.pending = Commit(pending, 0, not sound, frames)
    return wal


def _page_size(main: bytes) -> int:
    """Give the page size of an SQLite database file."""
    size = int.from_bytes(main[PAGE_SIZE_AT], "big")
    return PAGE_SIZES[-1] if size == 1 else size


def _copied(main: bytes, wal: Wal) -> tuple[dict[int, int], set[int]]:
    """Find the first commit of each page, and the pages SQLite already copied into the database file."""
    first: dict[int, int]
    copied: set[int]
    size, first, copied = wal.page_size, {}, set()
    for number, commit in enumerate(wal.commits, 1):
        for page, content in commit.pages.items():
            first.setdefault(page, number)
            if main[(page - 1) * size : page * size] == content:
                copied.add(page)
    return first, copied


def buildable(main: bytes, wal: Wal) -> tuple[list[bool], int]:
    """Tell which states of the database can be rebuilt exactly, and which is the newest."""
    size = wal.page_size
    first, copied = _copied(main, wal)
    sizes = [len(main) // size if size else 0, *(commit.size for commit in wal.commits)]
    good = [all(first[page] <= number or page > sizes[number] for page in copied) for number in range(len(wal.commits) + 1)]
    newest = max((number for number, commit in enumerate(wal.commits, 1) if not commit.unverified), default=0)
    good[newest] = True
    return good, newest


def _images(main: bytes, wal: Wal, folder: Path) -> Iterator[tuple[int, Path]]:
    """Rebuild each state of the database as a file, yielding those that can be rebuilt exactly."""
    image = folder / "state.sqlite"
    image.write_bytes(main)
    good, _ = buildable(main, wal)
    if good[0] and main:
        yield 0, image
    for number, commit in enumerate(wal.commits, 1):
        with open(image, "r+b") as handle:
            for page, content in commit.pages.items():
                handle.seek((page - 1) * wal.page_size)
                handle.write(content)
            handle.truncate(commit.size * wal.page_size)
        if good[number]:
            yield number, image


def _read_state(image: Path) -> State:
    """Read the metadata, object stores and records of one database image."""
    connection = sqlite3.connect(f"{image.as_uri()}?mode=ro&immutable=1", uri=True)
    try:
        name, version = connection.execute("SELECT name, version FROM indexed_db_metadata").fetchone()
        state = State(name.decode("utf-16-le", "replace"), version)
        state.stores = {number: stored.decode("utf-16-le", "replace") for number, stored in connection.execute("SELECT id, name FROM object_stores")}
        blobs: dict[Any, list[tuple[Any, ...]]] = {}
        try:
            for owner, *about in connection.execute(BLOBS_QUERY):
                blobs.setdefault(owner, []).append(tuple(about))
        except sqlite3.Error as failure:
            state.no_blobs = True
            state.errors.append(f"blob list: {failure}")
        try:
            for row_id, store, compression, key, value in connection.execute(RECORDS_QUERY):
                state.rows[(store, bytes(key))] = (row_id, compression, value, tuple(blobs.get(row_id, ())))
        except sqlite3.Error:
            known = tuple(state.stores)
            queries: list[tuple[Any, str, tuple[Any, ...]]]
            queries = [(store, "object_store_id = ?", (store,)) for store in known]
            queries.append((None, f"object_store_id NOT IN ({', '.join('?' * len(known))})", known))
            for store, condition, values in queries:
                try:
                    for row_id, found, compression, key, value in connection.execute(f"{RECORDS_QUERY} WHERE {condition}", values):
                        state.rows[(found, bytes(key))] = (row_id, compression, value, tuple(blobs.get(row_id, ())))
                except sqlite3.Error as failure:
                    state.failed.add(store)
                    state.errors.append(f"store {state.stores.get(store, 'unknown')}: {failure}")
        return state
    finally:
        connection.close()


def _has_database(image: Path) -> bool:
    """Tell whether an image holds an IndexedDB database with metadata."""
    connection = sqlite3.connect(f"{image.as_uri()}?mode=ro&immutable=1", uri=True)
    try:
        if not connection.execute("SELECT count(*) FROM sqlite_master WHERE name = 'indexed_db_metadata'").fetchone()[0]:
            return False
        return connection.execute("SELECT count(*) FROM indexed_db_metadata").fetchone()[0] > 0
    finally:
        connection.close()


def _load_files(path: Path) -> tuple[bytes, bytes]:
    """Read a database file and the write-ahead log beside it."""
    main = reading.read_bytes(sources.resolve(path))
    beside = path.with_name(path.name + WAL_SUFFIX)
    return main, reading.read_bytes(sources.resolve(beside)) if sources.is_file(beside) else b""


def database_name(path: reading.PathLike) -> str:
    """Give the name of the IndexedDB database in a file."""
    with contextlib.closing(Replay(path)) as replay:
        newest: str | None = None
        for number, state in replay.states():
            if state and number <= replay.newest:
                newest = state.name
        if newest is None:
            raise sqlite3.DatabaseError("; ".join(replay.problems) or "no database name was found")
        return newest


class Replay:
    def __init__(self, path: reading.PathLike, cancel: Cancel | None = None, opens: Callable[[Path], bool] = _has_database, reader: Callable[[Path], State] = _read_state) -> None:
        """Read a database and its write-ahead log, and prepare to rebuild each state."""
        self.opens, self.reader = opens, reader
        self.main, self.log = _load_files(Path(path))
        if not self.main.startswith(SQLITE_MAGIC):
            raise sqlite3.DatabaseError("the file does not begin as an SQLite database")
        self.wal = read_wal(self.log, cancel)
        self.problems = [self.wal.problem] if self.wal.problem else []
        if self.wal.commits and self.wal.page_size != _page_size(self.main):
            self.problems.append("the write-ahead log’s page size differs from the database’s, so it was not read")
            self.wal = Wal()
        if not self.wal.page_size:
            self.wal.page_size = _page_size(self.main)
        self.good, self.newest = buildable(self.main, self.wal)
        self.not_rebuilt = self.good.count(False)
        self.cancel = cancel
        self.folder = Path(make_temp_dir(TEMP_PREFIX))

    def states(self) -> Iterator[tuple[int, State | None]]:
        """Yield each state number with the state read from its image, or None if it could not be read."""
        for number, image in _images(self.main, self.wal, self.folder):
            idb.check_cancel(self.cancel)
            try:
                if self.opens(image):
                    yield number, self.reader(image)
            except (sqlite3.Error, TypeError) as failure:
                self.problems.append(f"state {number}: {failure}")
                yield number, None

    def close(self) -> None:
        """Delete the folder of rebuilt images."""
        shutil.rmtree(self.folder, ignore_errors=True)


def history_of(replay: Replay, names: Sequence[str]) -> tuple[History, str, str, dict[int, str], list[str], bool]:
    """Collect every version of every record across the states, with the database name, origin and stores."""
    history: History
    latest: dict[Key, Any]
    stores: dict[int, str]
    problems: list[str]
    history, latest, name, origin, stores, problems = {}, {}, "", "", {}, []
    newest_read = False
    for number, state in replay.states():
        if state is None:
            continue
        if number == replay.newest:
            newest_read, problems = True, state.errors
        elif state.errors:
            log.skipped("IndexedDB write-ahead log state read only in part", f"{names[0]}, state {number}: {'; '.join(state.errors)}")
            if state.no_blobs:
                continue
        unverified = number > 0 and replay.wal.commits[number - 1].unverified
        if not unverified or not name:
            name, origin = state.name, state.origin
        stores = {**state.stores, **stores} if unverified else {**stores, **state.stores}
        files = [names[number > 0]]
        for key, row in state.rows.items():
            if latest.get(key) != row:
                history.setdefault(key, ([], []))[unverified].append((idb.Version(number, 0, PUT_KIND, row[2], files, unverified), row))
                latest[key] = row
        for key in [key for key, row in latest.items() if row is not None and key not in state.rows]:
            if key[0] in state.failed or (None in state.failed and key[0] not in state.stores):
                continue
            history[key][unverified].append((idb.Version(number, 0, idb.DELETED_KIND, b"", files, unverified), latest[key]))
            latest[key] = None
    return history, name, origin, stores, problems, newest_read


def _main_page(replay: Replay, copied: set[int], number: int) -> tuple[bytes | None, bool]:
    """Give a page of the database file, and whether its content can be relied on."""
    size = replay.wal.page_size
    if not 0 < number <= len(replay.main) // size:
        return None, False
    return replay.main[(number - 1) * size : number * size], number not in copied


def _page_as_of(replay: Replay, copied: set[int], commit: int, number: int) -> tuple[bytes | None, bool]:
    """Give a page as the log held it after a number of commits, and whether it can be relied on."""
    for earlier in reversed(replay.wal.commits[:commit]):
        if number in earlier.pages:
            return earlier.pages[number], not earlier.unverified
    return _main_page(replay, copied, number)


def _unfinished_page(replay: Replay, copied: set[int], number: int) -> tuple[bytes | None, bool]:
    """Give a page as of the end of the log, counting an unfinished write, and whether it can be relied on."""
    if number in replay.wal.pending.pages:
        return replay.wal.pending.pages[number], not replay.wal.pending.unverified
    return _page_as_of(replay, copied, len(replay.wal.commits), number)


def _old_writes(replay: Replay) -> Iterator[tuple[OldPages, bool]]:
    """Yield the groups of frames left from before the log last restarted, and whether each group completed."""
    wal, data = replay.wal, replay.log
    if not wal.old_start:
        return
    length = FRAME_HEADER_BYTES + wal.page_size
    pages: OldPages
    previous: tuple[bytes, tuple[int, int]] | None
    reasons: tuple[str, ...]
    pages, previous = {}, None
    for offset in range(wal.old_start, len(data) - length + 1, length):
        idb.check_cancel(replay.cancel)
        head, page = data[offset : offset + FRAME_HEADER_BYTES], data[offset + FRAME_HEADER_BYTES : offset + length]
        salt, stored = head[8:16], struct.unpack(">2I", head[16:])
        if previous and previous[0] != salt and pages:
            yield pages, False
            pages = {}
        if not previous or previous[0] != salt:
            reasons = (UNCHECKABLE_FLAG,)
        else:
            summed = _checksum(page, wal.order, *_checksum(head[:FRAME_HEADER_SUMMED], wal.order, *previous[1]))
            reasons = () if summed == stored else (idb.CHECKSUM_FLAG,)
        number, size = struct.unpack(">2I", head[:FRAME_HEADER_SUMMED])
        pages[number] = ((offset - WAL_HEADER_BYTES) // length + 1, page, reasons)
        previous = salt, stored
        if size:
            yield pages, True
            pages = {}
    if pages:
        yield pages, False


def _old_page(replay: Replay, copied: set[int], pages: OldPages, completed: bool, number: int) -> tuple[bytes | None, bool]:
    """Give a page as one group of old frames held it, and whether it can be relied on."""
    if number in pages:
        _, content, reasons = pages[number]
        return content, completed and not reasons
    return _main_page(replay, copied, number)[0], False


def _unproven_page(replay: Replay, copied: set[int], number: int) -> tuple[bytes | None, bool]:
    """Give a page of the database file, never as proven."""
    return _main_page(replay, copied, number)[0], False


def every_page(replay: Replay) -> Iterator[tuple[int, bytes, Lookup]]:
    """Yield every page the file and log hold, with its frame and how to look up the pages it points to."""
    wal = replay.wal
    _, copied = _copied(replay.main, wal)
    size = wal.page_size
    for number in range(len(replay.main) // size):
        yield 0, replay.main[number * size : (number + 1) * size], partial(_unproven_page, replay, copied)
    for number, commit in enumerate(wal.commits, 1):
        for page, content in commit.pages.items():
            yield commit.frames[page], content, partial(_page_as_of, replay, copied, number)
    for page, content in wal.pending.pages.items():
        yield wal.pending.frames[page], content, partial(_unfinished_page, replay, copied)
    for pages, completed in _old_writes(replay):
        for frame, content, _ in pages.values():
            yield frame, content, partial(_old_page, replay, copied, pages, completed)


def skipped_pages(replay: Replay) -> Iterator[LogPage]:
    """Yield the log pages that no rebuilt state could show."""
    wal = replay.wal
    _, copied = _copied(replay.main, wal)
    for number, commit in enumerate(wal.commits, 1):
        if not replay.good[number]:
            for page, content in commit.pages.items():
                yield LogPage(commit.frames[page], content, (idb.CHECKSUM_FLAG,) if commit.unverified else (), partial(_page_as_of, replay, copied, number))
    for page, content in wal.pending.pages.items():
        reasons = (UNFINISHED_FLAG, *((idb.CHECKSUM_FLAG,) if wal.pending.unverified else ()))
        yield LogPage(wal.pending.frames[page], content, reasons, partial(_unfinished_page, replay, copied))
    for pages, completed in _old_writes(replay):
        for frame, content, reasons in pages.values():
            yield LogPage(frame, content, reasons if completed else (*reasons, UNFINISHED_FLAG), partial(_old_page, replay, copied, pages, completed))
    if not replay.good[0]:
        for page in sorted({page for commit in wal.commits for page in commit.pages} - copied):
            image, _ = _main_page(replay, copied, page)
            if image:
                yield LogPage(0, image, (),partial(_unproven_page, replay, copied))


def sqlite_varint(data: bytes, position: int) -> tuple[int, int]:  # type: ignore[return-value]
    """Read an SQLite variable-length integer, giving it and the position after it."""
    value = 0
    for count in range(9):
        byte = data[position + count]
        if count == 8:
            return (value << 8) | byte, position + 9
        value = (value << 7) | (byte & 0x7F)
        if not byte & 0x80:
            return value, position + count + 1


def _record_row(payload: bytes) -> tuple[Any, ...] | None:
    """Read a row in the layout of the records table, or give None."""
    header, position = sqlite_varint(payload, 0)
    kinds: list[int] = []
    while position < header and len(kinds) <= RECORD_COLUMNS:
        kind, position = sqlite_varint(payload, position)
        kinds.append(kind)
    if len(kinds) != RECORD_COLUMNS or position != header or kinds[0] != 0:
        return None
    values: list[Any]
    values, position = [], header
    for place, kind in enumerate(kinds[1:], 1):
        if place < 3:
            if kind in (SERIAL_ZERO, SERIAL_ONE):
                values.append(kind - SERIAL_ZERO)
                continue
            if kind not in SERIAL_INTEGERS:
                return None
            width = SERIAL_INTEGERS[kind]
            values.append(int.from_bytes(payload[position : position + width], "big", signed=True))
        else:
            if kind < SERIAL_BLOB or kind % 2:
                return None
            width = (kind - SERIAL_BLOB) // 2
            values.append(payload[position : position + width])
        position += width
    return tuple(values) if position == len(payload) and values[1] in tuple(definitions.DatabaseCompressionType) else None


def page_rows(page: bytes, usable: int, lookup: Lookup, read: Callable[[bytes], tuple[Any, ...] | None] = _record_row) -> Iterator[tuple[Any, ...]]:
    """Yield the rows of a table found in a page, as the given reader reads them."""
    if len(page) < 8 or page[0] != TABLE_LEAF:
        return
    count = int.from_bytes(page[3:5], "big")
    if 8 + 2 * count > len(page):
        return
    for place in range(count):
        try:
            position = int.from_bytes(page[8 + 2 * place : 10 + 2 * place], "big")
            length, position = sqlite_varint(page, position)
            row_id, position = sqlite_varint(page, position)
            if length > checked.UNPACKED_LIMIT:
                continue
            proven = True
            payload: bytes | bytearray
            if length <= usable - 35:
                payload = page[position : position + length]
            else:
                least = (usable - 12) * 32 // 255 - 23
                kept = least + (length - least) % (usable - 4)
                kept = kept if kept <= usable - 35 else least
                payload = bytearray(page[position : position + kept])
                seen: set[int]
                following, seen = int.from_bytes(page[position + kept : position + kept + 4], "big"), set()
                while following and len(payload) < length and following not in seen:
                    seen.add(following)
                    further, sure = lookup(following)
                    if further is None:
                        break
                    proven &= sure
                    payload += further[4 : 4 + min(usable - 4, length - len(payload))]
                    following = int.from_bytes(further[:4], "big")
            if len(payload) == length and (row := read(bytes(payload))):
                yield row_id, *row, proven
        except (IndexError, TypeError):
            continue


def _recover(replay: Replay, history: History) -> list[Recovered]:
    """Find the values in log pages that no state holds."""
    held = {(key, row[1], bytes(row[2])) for key, lists in history.items() for _, row in (*lists[0], *lists[1])}
    found: dict[tuple[Any, ...], Recovered] = {}
    for page in skipped_pages(replay):
        idb.check_cancel(replay.cancel)
        for row_id, store, compression, key, value, proven in page_rows(page.content, replay.wal.page_size - replay.main[RESERVED_AT], page.lookup):
            identity = (store, key), compression, value
            if identity in held:
                continue
            reasons = page.reasons if proven else (*page.reasons, idb.PARTS_FLAG)
            if identity not in found or len(reasons) < len(found[identity][3]):
                found[identity] = (store, key), page.frame, (row_id, compression, value, ()), reasons
    return sorted(found.values(), key=lambda item: item[:2])


def _declared_size(data: bytes, compression: Any) -> int | None:
    """Read the unpacked size a compressed value states, or give None."""
    if compression == definitions.DatabaseCompressionType.SNAPPY:
        total = 0
        for position, byte in enumerate(data[:10]):
            total |= (byte & 0x7F) << (7 * position)
            if byte < 0x80:
                return total
        return None
    if not data.startswith(ZSTD_MAGIC) or len(data) < 6:
        return None
    flags = data[4]
    single, width = flags & 0x20, flags >> 6
    start = 5 + (0 if single else 1) + (0, 1, 2, 4)[flags & 3]
    length = (1 if single else 0, 2, 4, 8)[width]
    if not length:
        return None
    return int.from_bytes(data[start : start + length], "little") + (256 if width == 1 else 0)


def unpack(value: Any, compression: Any) -> bytes:
    """Decompress a stored value."""
    data = bytes(value)
    if compression == definitions.DatabaseCompressionType.UNCOMPRESSED:
        return data
    if compression not in (definitions.DatabaseCompressionType.ZSTD, definitions.DatabaseCompressionType.SNAPPY):
        raise ValueError(f"unknown compression type {compression}")
    size = _declared_size(data, compression)
    if size is None or size > checked.UNPACKED_LIMIT:
        raise ValueError("the compressed value does not state a usable unpacked size")
    return zstd.decompress(data) if compression == definitions.DatabaseCompressionType.ZSTD else snappy.decompress(data)


def _blob_entries(path: Path, blobs: Iterable[tuple[Any, ...]]) -> Rows:
    """List the blobs a record refers to."""
    found: Rows = []
    for number, kind, mime, size, name, inside in blobs:
        outside = path.with_name(path.name + LEGACY_BLOBS_SUFFIX) / f"{number:x}"
        found.append(
            {
                "type": "FILE" if kind == FILE_OBJECT else "BLOB",
                "number": number,
                "mime": mime or "",
                "size": size,
                "filename": name.decode("utf-16-le", "replace") if isinstance(name, bytes) else name,
                "path": norm_path(Path(f"{path}{idb.BLOBS_SUFFIX}") / str(number)) if inside else norm_path(outside),
                "exists": bool(inside) or sources.is_file(outside),
                **({"inside": True} if inside else {}),
            }
        )
    return found


def _record(dump: idb.IdbDump, number: int, path: Path, key: Key, item: idb.Version, row: StoredRow, state: str, counters: Counter[str]) -> idb.IdbRecord:
    """Build the record of one version of a stored value."""
    database = dump.databases[number]
    _, compression, value, blobs = row
    store_id = key[0]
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
        files=item.files,
    )
    record.flags.extend(idb.storage_flags(item, state, set(), set()))
    try:
        record.key = idb.to_plain(_key_value(chrome.SortableIDBKey.FromBytes(raw_data=key[1], base_offset=0).value))
        record.key_text = idb.key_text(record.key)
    except Exception as failure:
        counters["unparsed_keys"] += 1
        record.key_text = key[1].hex()
        record.error = f"key not decoded: {type(failure).__name__}: {failure}"
    if item.kind == idb.DELETED_KIND:
        return record
    record.blobs = _blob_entries(path, blobs)
    try:
        data = unpack(value, compression)
        if data.startswith(WRAPPED_HEADER):
            record.value = idb.decode_wrapped(record, read_varint(data, read_varint(data, len(WRAPPED_HEADER))[1])[0], sources.resolve)  # type: ignore[arg-type]
        else:
            idb._flag_format(record, data, skip_idb_version=False)
            record.value = idb.to_plain(blink.V8ScriptValueDecoder.FromBytes(data))
    except Exception as failure:
        record.error = "; ".join(filter(None, [record.error, f"{type(failure).__name__}: {failure}"]))
    if record.error:
        counters["decode_errors"] += 1
        record.raw_preview = bytes(value)[: idb.RAW_PREVIEW_BYTES].hex()
        record.flags.append("decode-error")
        log.skipped("IndexedDB record could not be decoded", f"{record.database} / {record.store} / {record.key_text[:60]}: {record.error}")
    return record


def _stopped(dump: idb.IdbDump, name: str, count: int, error: str) -> None:
    """Note that reading a file stopped before its end."""
    dump.messages.append(idb.STOPPED_NOTE.format(name=name, count=count, error=error))
    log.warning("%s: %s record(s) read (%s)", Path(dump.path) / name, count, error)


def _recovered_records(dump: idb.IdbDump, number: int, path: Path, replay: Replay, history: History, newest_read: bool, counters: Counter[str]) -> tuple[list[tuple[Key, idb.IdbRecord]], int]:
    """Build the records of values found only in log pages."""
    current = {key for key, (sound, _) in history.items() if sound and sound[-1][0].kind != idb.DELETED_KIND}
    records: list[tuple[Key, idb.IdbRecord]]
    records, unread = [], 0
    for key, frame, row, reasons in _recover(replay, history):
        item = idb.Version(0, frame, PUT_KIND, row[2], [path.name + WAL_SUFFIX if frame else path.name], bool(reasons))
        tally: Counter[str] = Counter()
        record = _record(dump, number, path, key, item, row, idb.UNVERIFIED if reasons else idb.RECOVERED, tally)
        if reasons and (record.error or key[0] not in dump.databases[number].stores):
            unread += 1
            continue
        counters.update(tally)
        record.flags = [flag for flag in record.flags if flag != idb.CHECKSUM_FLAG]
        record.flags += [idb.LOG_PAGE_FLAG, *reasons, *((GONE_FLAG,) if newest_read and key not in current else ())]
        records.append((key, record))
    return records, unread


def _read_database(dump: idb.IdbDump, number: int, path: Path, counters: Counter[str], cancel: Cancel | None) -> None:
    """Read every version of every record of one database into the dump."""
    log_name = path.name + WAL_SUFFIX
    with contextlib.closing(Replay(path, cancel)) as replay:
        history, name, _, stores, problems, newest_read = history_of(replay, (path.name, log_name))
        if not name:
            raise sqlite3.DatabaseError("; ".join(replay.problems) or "no IndexedDB tables were found")
        dump.databases[number] = idb.IdbDatabase(number, name, dump.origin, stores)
        start = len(dump.records)
        recovered, unread = _recovered_records(dump, number, path, replay, history, newest_read and not problems, counters)
        extra: dict[Key, list[idb.IdbRecord]] = {}
        for key, record in recovered:
            extra.setdefault(key, []).append(record)
        for key in sorted({*history, *extra}):
            idb.check_cancel(cancel)
            sound, unverified = history.get(key, ([], []))
            versions = idb.listed_versions([item for item, _ in sound], [item for item, _ in unverified])
            made: list[idb.IdbRecord] = []
            for (item, row), (_, state) in zip((*sound, *unverified), versions):
                made.append(_record(dump, number, path, key, item, row, state, counters))
            made += extra.get(key, [])
            for record in made:
                record.versions, record.idb_version = len(made), 0
            dump.records += made
            counters["records"] += len(made)
        report(
            dump,
            path,
            replay,
            start,
            problems,
            newest_read,
            (
                (sum(record.state == idb.RECOVERED for _, record in recovered), "value(s) that no rebuilt state holds were recovered by reading pages one by one"),
                (sum(record.state == idb.UNVERIFIED for _, record in recovered), "further value(s) found that way are shown only as unverified"),
                (unread, "further row(s) found that way could be neither proven nor read, and are not listed"),
            ),
        )


def report(dump: idb.IdbDump, path: Path, replay: Replay, start: int, problems: list[str], newest_read: bool, found_rows: Iterable[tuple[int, str]]) -> None:
    """Add the counts and notes of one database read to the dump."""
    log_name = path.name + WAL_SUFFIX
    found = Counter(item for record in dump.records[start:] for item in record.files)
    dump.stats.update({path.name: found[path.name], **({log_name: found[log_name]} if replay.wal.commits or found[log_name] else {})})
    if replay.wal.doubtful:
        _stopped(dump, log_name, sum(idb.CHECKSUM_FLAG in record.flags for record in dump.records[start:]), CHECKSUM_FAILED)
    if problems or not newest_read:
        _stopped(dump, path.name, found.total(), "; ".join(problems or replay.problems) or "the newest state could not be read")
    elif replay.problems:
        _stopped(dump, log_name, found[log_name], "; ".join(replay.problems))
    left = [
        f"{count:,} {what}"
        for count, what in (
            (replay.not_rebuilt, "earlier state(s) could not be rebuilt exactly, because SQLite had already copied later pages into the database file"),
            (replay.wal.leftover, "frame(s) left from before the log last started over are in the log"),
            (replay.wal.unfinished, "frame(s) of a write that was never completed were not applied"),
            *found_rows,
        )
        if count
    ]
    if left:
        dump.messages.append(f"{log_name if replay.log else path.name}: {'; '.join(left)}")
        log.info("%s: %s", path, "; ".join(left))


def file_name(database: str) -> str:
    """Give the file name Chromium stores a database under."""
    return base64.b32encode(hashlib.sha256(database.encode("utf-16-le")).digest()).decode().rstrip("=")


def load(folder: reading.PathLike, progress: Progress | None = None, cancel: Cancel | None = None, only: str | None = None) -> idb.IdbDump:
    """Read the SQLite IndexedDB databases in a folder into a dump."""
    folder = Path(folder)
    dump = idb.IdbDump(path=norm_path(folder), origin=idb.origin_from_name(folder.name) if idb.ORIGIN_RE.match(folder.name) else "")
    with os.scandir(folder) as entries:
        dump.files = sorted((entry.name, entry.stat().st_size) for entry in entries if entry.is_file() and (only is None or entry.name.removesuffix(WAL_SUFFIX) == only))
    counters = Counter(records=0, decode_errors=0, unparsed_keys=0)
    databases = [name for name, _ in dump.files if idb.SQLITE_NAME_RE.match(name)]
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr):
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
                dump.stats[name] = len(dump.records) - before
                _stopped(dump, name, len(dump.records) - before, f"{type(failure).__name__}: {failure}")
    for name, size in dump.files:
        if size and name.endswith(WAL_SUFFIX) and name.removesuffix(WAL_SUFFIX) not in databases:
            _stopped(dump, name, 0, "its database file is not in the folder, so it could not be read")
    held = {item["path"]: item["size"] for record in dump.records for item in record.blobs if item["exists"]}
    dump.blob_files = [{"path": path, "size": size, "referenced": True} for path, size in held.items()]
    dump.stats.update(counters)
    return dump


def _blob_bytes(image: Path) -> Iterator[tuple[int, bytes]]:
    """Yield the number and bytes of each blob stored in an image."""
    connection = sqlite3.connect(f"{image.as_uri()}?mode=ro&immutable=1", uri=True)
    try:
        for number, content in connection.execute("SELECT row_id, bytes FROM blobs WHERE bytes IS NOT NULL"):
            chunks = connection.execute("SELECT bytes FROM overflow_blob_chunks WHERE blob_row_id = ? ORDER BY chunk_index", (number,))
            yield number, b"".join([content, *(chunk for (chunk,) in chunks)])
    finally:
        connection.close()


def blob_file(path: reading.PathLike) -> str | None:
    """Extract the blobs of a database and give the path of one, or None."""
    path = Path(path)
    database = path.parent.with_name(path.parent.name.removesuffix(idb.BLOBS_SUFFIX))
    if not (path.parent.name.endswith(idb.BLOBS_SUFFIX) and idb.SQLITE_NAME_RE.match(database.name) and path.name.isdigit() and sources.is_file(database)):
        return None
    key = sources.resolve(database)
    if key not in _extracted:
        folder = Path(make_temp_dir(TEMP_PREFIX))
        try:
            with contextlib.closing(Replay(database)) as replay:
                for _, image in _images(replay.main, replay.wal, replay.folder):
                    try:
                        if not _has_database(image):
                            continue
                        for number, content in _blob_bytes(image):
                            if not (folder / str(number)).exists():
                                (folder / str(number)).write_bytes(content)
                    except sqlite3.Error as failure:
                        log.skipped("Blob list not read", f"{database}: {failure}")
        except (OSError, sqlite3.Error) as failure:
            log.warning("The blobs in %s could not be read (%s)", database, failure)
        _extracted[key] = folder
    found = _extracted[key] / path.name
    return str(found) if found.is_file() else None


def forget_blobs() -> None:
    """Delete the extracted blobs."""
    while _extracted:
        shutil.rmtree(_extracted.popitem()[1], ignore_errors=True)


sources.virtual_files.append(blob_file)
sources.on_detach.append(forget_blobs)
atexit.register(forget_blobs)
