"""Reads Chromium IndexedDB folders into raw records, with each stored version and its state."""

import contextlib
import enum
import io
import json
import math
import os
import platform
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, fields, is_dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import snappy
from dfindexeddb import errors as leveldb_errors
from dfindexeddb.indexeddb import types as idb_types
from dfindexeddb.indexeddb.chromium import blink, record as chrome, v8
from dfindexeddb.leveldb import record as leveldb_record
from dfindexeddb.leveldb import utils as leveldb_utils
from dfindexeddb.version import __version__ as DECODER_VERSION

from teamsleuth import blinkobjects, checked, log, reading  # noqa: F401 (blinkobjects adds to the library on import)
from teamsleuth.aliases import Cancel, Progress, Row
from teamsleuth.util import norm_path, read_varint

V8_MAX_VERSION = 16
V8_VERIFIED_VERSION = 15
v8.ValueDeserializer.LATEST_VERSION = V8_MAX_VERSION
SPARSE_ARRAY_LIMIT = 5_000_000

CURRENT = "current"
HISTORICAL = "historical"
DELETED = "deleted"
TOMBSTONE = "tombstone"
UNVERIFIED = "unverified"
RECOVERED = "recovered"
STATES = (CURRENT, HISTORICAL, DELETED, TOMBSTONE, RECOVERED, UNVERIFIED)
ORIGIN_RE = re.compile(r"^(?P<scheme>[a-z]+)_(?P<host>.+?)_(?P<port>\d+)(?:@\d+)?$")
SSV_TAG = 0xFF
SSV_TRAILER_TAG = 0xFE
SSV_TRAILER_SIZE = 13
SSV_FIRST_WITH_TRAILER = 21
DELETED_KIND = "DELETED"
BLOB_SEQ_TOLERANCE = 16
RAW_PREVIEW_BYTES = 96
LEVELDB_SUFFIXES = (".log", ".ldb")
APPLE_DOUBLE = "._"
FIREFOX_SUFFIX = ".sqlite"
SAFARI_NAME = "IndexedDB.sqlite3"
SQLITE_NAME_RE = re.compile(r"^[A-Z2-7]{52}$")
BLOBS_SUFFIX = ".blobs"
LOG_PAGE_FLAG = "from-log-page"
PARTS_FLAG = "log-page-parts-unproven"
UNUSED_FLAG = "from-unused-space"
REBUILT_FLAG = "start-rebuilt"
OVERLAP_FLAG = "another-record-inside"
REUSED_FILE_FLAG = "value-file-may-be-reused"
STITCHED_STATE = "unverified, may be stitched"
STITCHED_NOTE = "it may be stitched together from unrelated data, because the further pages it continues on, or a part of it that other data seems to have been written over, could not be proven to be its own: do not rely on it without other support"
TESTED_DECODER = "20260210"
DECODER_KEY = "Decoder library"
SNAPPY_VALUE_HEADER = b"\xff\x11\x02"
DECODER_USED = f"dfindexeddb {DECODER_VERSION} (Python {platform.python_version()})"
DAMAGED_FLAG = "damaged-file"
RECORD_PREFIX = "OBJECT_STORE_DATA"
LOST_RECORDS = "lost_records"
CHECKSUM_FLAG = "failed-checksum"
DELETE_MARKER_FLAG = "deletion-marker"
NAME_FLAG = "name-from-failed-data"
BLOB_LINK_FLAG = "blob-link-from-failed-data"
BORROWED_FLAGS = (NAME_FLAG, BLOB_LINK_FLAG)
STOPPED_NOTE = "{name}: not read in full: {count} records read ({error})"
STOPPED_RE = re.compile(r"^(?P<name>.+?): (?:stopped after|not read in full:) (?P<count>\d+) records(?: read)? \((?P<error>.*)\)$", re.S)
MANIFEST_NOTE = "MANIFEST not usable: "
THREAD_DATABASE_PREFIX = "Teams:replychain-manager:"
THREAD_STORES = ("replychains", "replychains-2")
CHECK_EVERY = 4096


def _bounded_sparse_array(deserializer: Any, read: Callable[[Any], Any] = v8.ValueDeserializer.ReadSparseJSArray) -> Any:
    """Read a sparse array unless it claims an absurd number of items."""
    start = deserializer.decoder.stream.tell()
    length = deserializer.decoder.DecodeUint32Varint()[1]
    deserializer.decoder.stream.seek(start)
    if length > SPARSE_ARRAY_LIMIT:
        raise ValueError(f"a sparse array claims {length:,} items")
    return read(deserializer)


v8.ValueDeserializer.ReadSparseJSArray = _bounded_sparse_array


def _key_string(buffer: bytes) -> str:
    """Decode a UTF-16 big-endian key string."""
    return buffer.decode("utf-16-be", "surrogatepass").encode("utf-8", "backslashreplace").decode("utf-8")


def _string_to_end(decoder: Any) -> tuple[int, str]:
    """Read a key string that runs to the end of the key."""
    offset = decoder.stream.tell()
    buffer = decoder.stream.read()
    if len(buffer) % 2:
        raise leveldb_errors.DecoderError(f"Odd number of bytes encountered at offset {offset}")
    return offset, _key_string(buffer)


def _string_with_length(decoder: Any, encoding: str = "utf-16-be") -> tuple[int, str]:
    """Read a key string that starts with its length."""
    offset, length = decoder.DecodeUint64Varint()
    buffer = decoder.ReadBytes(length * 2)[1]
    return offset, _key_string(buffer) if encoding == "utf-16-be" else buffer.decode(encoding)


leveldb_utils.LevelDBDecoder.DecodeString = _string_to_end
leveldb_utils.LevelDBDecoder.DecodeStringWithLength = _string_with_length


class _AnyDate(datetime):
    @classmethod
    def utcfromtimestamp(cls, seconds: float) -> Any:
        """Accept times that the standard datetime refuses."""
        return datetime(1970, 1, 1) + timedelta(seconds=seconds)


chrome.datetime = _AnyDate


class Cancelled(Exception):
    pass


@dataclass
class Version:
    seq: int
    offset: int
    kind: str
    value: bytes
    files: list[str] = field(default_factory=list)
    unverified: bool = False


@dataclass
class IdbDatabase:
    id: int
    name: str
    origin: str
    stores: dict[int, str] = field(default_factory=dict)
    deleted: bool = False


@dataclass
class IdbRecord:
    source: str
    origin: str
    database: str
    database_id: int
    store: str
    store_id: int
    key: Any
    key_text: str
    value: Any
    state: str
    seq: int
    offset: int
    files: list[str]
    flags: list[str] = field(default_factory=list)
    blobs: list[Row] = field(default_factory=list)
    error: str = ""
    raw_preview: str = ""
    idb_version: int = 0
    versions: int = 1
    deleted_db: bool = False


@dataclass
class IdbDump:
    path: str
    origin: str
    databases: dict[int, IdbDatabase] = field(default_factory=dict)
    records: list[IdbRecord] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)
    files: list[tuple[str, int]] = field(default_factory=list)
    active_files: list[str] = field(default_factory=list)
    blob_dir: str = ""
    blob_files: list[Row] = field(default_factory=list)
    kind: str = "indexeddb"
    thread_leftovers: list[Row] = field(default_factory=list)
    linked: dict[str, Any] = field(default_factory=dict)


class _Undefined:
    def __reduce__(self) -> str:
        """Pickle as the single UNDEFINED value."""
        return "UNDEFINED"


UNDEFINED = _Undefined()


def to_plain(value: Any) -> Any:
    """Turn a decoded value into plain Python data."""
    result = _plain(value)
    return None if result is UNDEFINED else result


def _plain(value: Any) -> Any:
    """Turn one decoded value into plain data, keeping UNDEFINED as a marker."""
    if isinstance(value, idb_types.Undefined):
        return UNDEFINED
    if value is None or isinstance(value, idb_types.Null):
        return None
    if isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, datetime):
        return f"{value.strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3]}Z"
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, idb_types.JSArray):
        return _plain_array(value)
    if isinstance(value, idb_types.JSSet):
        return {"__set__": [_plain(item) for item in value.values]}
    if isinstance(value, idb_types.RegExp):
        return f"/{value.pattern}/{value.flags}"
    if isinstance(value, dict):
        converted = {str(key): _plain(item) for key, item in value.items()}
        return {key: item for key, item in converted.items() if item is not UNDEFINED}
    if isinstance(value, (set, frozenset)):
        value = sorted(value, key=repr)
    if isinstance(value, (list, tuple)):
        return [None if item is UNDEFINED else item for item in map(_plain, value)]
    if isinstance(value, enum.Enum):
        return value.name
    if is_dataclass(value):
        converted = {"__class__": type(value).__name__}
        for item in fields(value):
            plain = _plain(getattr(value, item.name))
            if plain is not UNDEFINED:
                converted[item.name] = plain
        return converted
    return str(value)


def _plain_array(array: Any) -> Any:
    """Turn a JavaScript array, with any extra properties, into a list or a dictionary."""
    items = [_plain(item) for item in array.values]
    props = {str(key): _plain(item) for key, item in array.properties.items()}
    props = {key: item for key, item in props.items() if item is not UNDEFINED}
    if not props:
        return [None if item is UNDEFINED else item for item in items]
    if all(item is UNDEFINED for item in items) and all(key.isdigit() for key in props):
        return [props[key] for key in sorted(props, key=int)]
    return {
        "__array__": [None if item is UNDEFINED else item for item in items],
        "__properties__": props,
    }


def ssv_versions(buffer: bytes, skip_idb_version: bool = True) -> tuple[int | None, int | None]:
    """Read the Blink and V8 format versions from the start of a stored value."""
    index = read_varint(buffer, 0)[1] if skip_idb_version else 0
    if buffer[index : index + len(SNAPPY_VALUE_HEADER)] == SNAPPY_VALUE_HEADER:
        try:
            return ssv_versions(snappy.decompress(bytes(buffer[index + len(SNAPPY_VALUE_HEADER) :])), skip_idb_version=False)
        except Exception:
            return None, None
    if index >= len(buffer) or buffer[index] != SSV_TAG:
        return None, None
    blink_version, index = read_varint(buffer, index + 1)
    if blink_version is None:
        return None, None
    if (
        blink_version >= SSV_FIRST_WITH_TRAILER
        and index < len(buffer)
        and buffer[index] == SSV_TRAILER_TAG
    ):
        index += SSV_TRAILER_SIZE
    if index < len(buffer) and buffer[index] == SSV_TAG:
        return blink_version, read_varint(buffer, index + 1)[0]
    return blink_version, None


def origin_from_name(name: str | None) -> str:
    """Turn a folder-style origin name into a web address."""
    match = ORIGIN_RE.match(name or "")
    if not match:
        return name or ""
    port = match.group("port")
    suffix = "" if port in ("0", "443", "80") else f":{port}"
    return f"{match.group('scheme')}://{match.group('host')}{suffix}"


def key_text(value: Any) -> str:
    """Show a record key as text."""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)


def from_firefox(files: Iterable[str]) -> bool:
    """Tell whether the file names are those of a Firefox database."""
    return any(name.removesuffix("-wal").endswith(FIREFOX_SUFFIX) for name in files)


def from_safari(files: Iterable[str]) -> bool:
    """Tell whether the file names are those of a Safari database."""
    return any(name.removesuffix("-wal").endswith(SAFARI_NAME) for name in files)


def from_sqlite(files: Iterable[str]) -> bool:
    """Tell whether the file names are those of Chromium's SQLite storage."""
    return any(SQLITE_NAME_RE.match(name.removesuffix("-wal")) for name in files)


def stitched(item: Any) -> bool:
    """Tell whether a record, or the row built from it, may be stitched together."""
    if isinstance(item, dict):
        return stitched(item.get("rec") or item.get("row"))
    return PARTS_FLAG in getattr(item, "flags", ())


def shown_state(item: Any) -> str:
    """Give the state to show for a record or row."""
    if stitched(item):
        return STITCHED_STATE
    return item.get("state", "") if isinstance(item, dict) else item.state


def check_cancel(cancel: Cancel | None) -> None:
    """Raise Cancelled if the user asked to stop."""
    if cancel and cancel():
        raise Cancelled()


def read_file(path: Path, cancel: Cancel | None) -> tuple[list[Any], list[Any], str]:
    """Read one LevelDB file; give the sound and doubtful records and any failure."""
    try:
        return checked.read(path, lambda: check_cancel(cancel))
    except Cancelled:
        raise
    except Exception as error:
        return [], [], f"{type(error).__name__}: {error}"


def collect_versions(folder: Path, dump: IdbDump, progress: Progress | None, cancel: Cancel | None) -> tuple[dict[Any, dict[Any, Version]], set[str]]:
    """Read every file of the folder and group the stored versions by key."""
    groups: dict[Any, dict[Any, Version]] = {}
    damaged: set[str] = set()
    files = sorted(
        (item for item in folder.iterdir() if item.suffix in LEVELDB_SUFFIXES and not item.name.startswith(APPLE_DOUBLE)),
        key=lambda item: item.name,
    )
    for number, path in enumerate(files, 1):
        check_cancel(cancel)
        if progress:
            progress(f"Reading {path.name}", number, len(files))
        found, doubtful, failure = read_file(path, cancel)
        for raw, unverified in (*((item, False) for item in found), *((item, True) for item in doubtful)):
            bucket = groups.setdefault(raw.key, {})
            signature = (raw.sequence_number, raw.record_type.name, raw.value)
            existing = bucket.get(signature)
            if existing is None:
                bucket[signature] = Version(
                    raw.sequence_number,
                    raw.offset,
                    raw.record_type.name,
                    raw.value,
                    [path.name],
                    unverified,
                )
                continue
            if existing.unverified and not unverified:
                existing.unverified, existing.offset = False, raw.offset
            if path.name not in existing.files:
                existing.files.append(path.name)
        count = len(found) + len(doubtful)
        if failure:
            damaged.add(path.name)
            dump.messages.append(STOPPED_NOTE.format(name=path.name, count=count, error=failure))
            log.warning("%s: %s record(s) read (%s)", path, count, failure)
        dump.stats[path.name] = count
    return groups, damaged


def split_versions(bucket: dict[Any, Version]) -> tuple[list[Version], list[Version]]:
    """Split a key's versions into sound and unverified ones, oldest first."""
    ordered = sorted(bucket.values(), key=lambda item: (item.seq, item.offset))
    return [item for item in ordered if not item.unverified], [item for item in ordered if item.unverified]


def listed_versions(sound: list[Version], unverified: list[Version]) -> list[tuple[Version, str]]:
    """Pair every version with its state."""
    return [*zip(sound, version_states(sound) if sound else ()), *((item, UNVERIFIED) for item in unverified)]


def storage_flags(item: Version, state: str, active: set[str], damaged: set[str]) -> list[str]:
    """Flag a version that came from an orphaned, damaged or unverified file."""
    flags = ["orphaned-file"] if active and not any(name in active for name in item.files) else []
    if state == UNVERIFIED:
        return flags + [CHECKSUM_FLAG] + ([DELETE_MARKER_FLAG] if item.kind == DELETED_KIND else [])
    return flags + ([DAMAGED_FLAG] if damaged.issuperset(item.files) else [])


def read_manifest(folder: Path, dump: IdbDump) -> set[str]:
    """Read the MANIFEST and give the names of the files it still uses."""
    try:
        reader = leveldb_record.FolderReader(folder)
        problems = checked.manifest_problems(reader.GetCurrentManifestPath())
        if problems:
            raise ValueError(f"checksum and structure check: {problems}")
        latest = reader.GetLatestVersion()
    except Exception as error:
        dump.messages.append(f"{MANIFEST_NOTE}{error}")
        log.warning("%s: the MANIFEST is not usable (%s); every file is read and none is flagged as orphaned", folder, error)
        return set()
    active = {name for level in latest.active_files.values() for name in level}
    if latest.current_log:
        active.add(latest.current_log)
    dump.active_files = sorted(active)
    return active


def version_states(ordered: list[Version]) -> list[str]:
    """Give the state of each version of a key, oldest first."""
    last_value = max(
        (index for index, item in enumerate(ordered) if item.kind != DELETED_KIND),
        default=-1,
    )
    final_deleted = ordered[-1].kind == DELETED_KIND
    states: list[str] = []
    for index, item in enumerate(ordered):
        if item.kind == DELETED_KIND:
            states.append(TOMBSTONE)
        elif index == len(ordered) - 1:
            states.append(CURRENT)
        elif final_deleted and index == last_value:
            states.append(DELETED)
        else:
            states.append(HISTORICAL)
    return states


def _blob_path(blob_dir: Path, database_id: int, number: int) -> Path:
    """Give the path of a blob file in the blob folder."""
    return blob_dir / f"{database_id:x}" / f"{(number & 0xFF00) >> 8:02x}" / f"{number:x}"


def _nearest(versions: list[Version], seq: int) -> Version | None:
    """Pick the version of a blob entry that was written closest to a record's sequence number."""
    candidates = [item for item in versions if item.kind != DELETED_KIND]
    if not candidates:
        return None
    close = [item for item in candidates if abs(item.seq - seq) <= BLOB_SEQ_TOLERANCE]
    pool = close or [item for item in candidates if item.seq <= seq] or candidates
    return min(pool, key=lambda item: abs(item.seq - seq))


def _blob_refs(entry_key: Any, version: list[Version] | None, seq: int, blob_dir: Path | None, database_id: int) -> list[Row]:
    """List the blobs that a record points to."""
    nearest = _nearest(version, seq) if version else None
    if nearest is None:
        return []
    try:
        external = entry_key.ParseValue(nearest.value)
    except Exception as failure:
        log.skipped("IndexedDB blob reference not read", f"{type(failure).__name__}: {failure}")
        return []
    refs: list[Row] = []
    for entry in external.entries:
        number = entry.blob_number
        path = _blob_path(blob_dir, database_id, number) if number is not None and blob_dir else None
        refs.append(
            {
                "type": entry.object_type.name,
                "number": number,
                "mime": entry.mime_type,
                "size": entry.size,
                "filename": entry.filename,
                "path": norm_path(path) if path else "",
                "exists": bool(path and path.exists()),
            }
        )
    return refs


def _flag_format(record: IdbRecord, buffer: bytes, skip_idb_version: bool = True) -> None:
    """Flag a record whose V8 format is newer than the ones checked."""
    v8_version = ssv_versions(buffer, skip_idb_version)[1]
    if v8_version and v8_version > V8_VERIFIED_VERSION:
        record.flags.append(f"v8-format-{v8_version}")


def _decode_version(record: IdbRecord, key: Any, version: Version, blob_versions: list[Version] | None, entry_key: Any, blob_dir: Path | None, database_id: int) -> tuple[Any, int]:
    """Decode one stored version; give its value and IndexedDB version."""
    _flag_format(record, version.value)
    parsed = key.ParseValue(version.value)
    if parsed is None:
        return None, 0
    if parsed.blob_size is None:
        if entry_key is not None and blob_versions:
            record.blobs = _blob_refs(entry_key, blob_versions, version.seq, blob_dir, database_id)
        return to_plain(parsed.value), parsed.version
    record.blobs = _blob_refs(entry_key, blob_versions, version.seq, blob_dir, database_id) if entry_key else []
    return decode_wrapped(record, parsed.blob_offset), parsed.version


def decode_wrapped(record: IdbRecord, position: int, locate: Callable[[str], Any] = str) -> Any:
    """Decode a value that is stored in an external blob file."""
    record.flags.append("blob-wrapped")
    wrapper = record.blobs[position] if position < len(record.blobs) else None
    if wrapper is None or not wrapper["exists"]:
        record.flags.append("blob-missing")
        raise FileNotFoundError("value is stored in an external blob file that is not present" + (f" ({wrapper['path']})" if wrapper else ""))
    data = reading.read_bytes(locate(wrapper["path"]))
    if not data:
        raise ValueError(
            "the external blob file is empty (0 bytes)"
            + (f", although the database records {wrapper['size']:,} bytes for it" if wrapper["size"] else "")
            + f" ({wrapper['path']})"
        )
    _flag_format(record, data, skip_idb_version=False)
    return to_plain(blink.V8ScriptValueDecoder.FromBytes(data))


def recorded_blobs(blob_keys: dict[Any, Any]) -> Iterator[tuple[int, int, int]]:
    """Give the database, number and size of every blob that the database records."""
    for (database_id, _, _), (key, ordered) in blob_keys.items():
        live = [version for version in ordered if version.kind != DELETED_KIND]
        if not live:
            continue
        try:
            entries = key.ParseValue(live[-1].value).entries
        except Exception:
            continue
        for entry in entries:
            if entry.blob_number is not None and entry.size is not None:
                yield database_id, entry.blob_number, entry.size


def matching_blob_dir(folder: Path, blob_keys: dict[Any, Any]) -> tuple[Path, int, int] | None:
    """Find a neighbouring folder whose files match the recorded blobs by number and size."""
    wanted = list(recorded_blobs(blob_keys))
    if not wanted:
        return None
    scores: dict[Path, int] = {}
    try:
        siblings = list(folder.parent.iterdir())
    except OSError:
        return None
    for sibling in siblings:
        claimed = sibling.name.endswith(".blob") and os.path.isdir(sibling.with_name(f"{sibling.name.removesuffix('.blob')}.leveldb"))
        if claimed or sibling == folder or not os.path.isdir(sibling):
            continue
        sizes = [(os.path.getsize(path), size) for database_id, number, size in wanted if os.path.isfile(path := _blob_path(sibling, database_id, number))]
        if sizes and all(actual == recorded for actual, recorded in sizes):
            scores[sibling] = len(sizes)
    best = [sibling for sibling, score in scores.items() if score == max(scores.values())]
    return (best[0], scores[best[0]], len(wanted)) if len(best) == 1 else None


def _key_path(found: tuple[Any, list[Version]] | None) -> Any:
    """Read the key path that an index description holds."""
    if not found:
        return None
    key, ordered = found
    for version in reversed(ordered):
        if version.kind != DELETED_KIND:
            try:
                return to_plain(key.ParseValue(version.value))["value"]
            except Exception as failure:
                log.skipped("IndexedDB index description not read", f"{type(failure).__name__}: {failure}")
    return None


def thread_leftovers(dump: IdbDump, index_entries: dict[Any, Any], index_paths: dict[Any, Any], data_keys: dict[Any, Any], active: set[str], damaged: set[str], cancel: Cancel | None) -> list[Row]:
    """Find threads that only the indexes still name, because their records are gone."""
    threads: dict[Any, Row] = {}
    number = 0
    for (database_id, store_id), entries in sorted(index_entries.items()):
        database = dump.databases.get(database_id)
        if database is None or not database.name.startswith(THREAD_DATABASE_PREFIX) or database.stores.get(store_id) not in THREAD_STORES:
            continue
        stored: set[str] = set()
        marked: set[str] = set()
        for key, sound, _ in data_keys.get((database_id, store_id), []):
            if sound:
                (stored if any(item.kind != DELETED_KIND for item in sound) else marked).add(key_text(to_plain(key.encoded_user_key.value)))
        for key, sound, unverified in entries:
            number += 1
            if number % CHECK_EVERY == 0:
                check_cancel(cancel)
            described: Any = index_paths.get((database_id, store_id, key.key_prefix.index_id))
            path, doubtful_path = _key_path(described), bool(described) and all(item.unverified for item in described[1])
            for version in (*sound, *unverified):
                if version.kind == DELETED_KIND:
                    continue
                try:
                    primary = to_plain(key.ParseValue(version.value)[1].value)
                    value = to_plain(key.encoded_user_key.value)
                except Exception as failure:
                    log.skipped("IndexedDB index entry not read", f"{database.name} / {database.stores[store_id]}: {type(failure).__name__}: {failure}")
                    continue
                text = key_text(primary)
                if text in stored or not (isinstance(primary, list) and len(primary) == 2):
                    continue
                threads.setdefault(
                    (database_id, store_id, text),
                    {
                        "database": database.name,
                        "store": database.stores[store_id],
                        "conversation_id": str(primary[0]),
                        "thread_id": str(primary[1]),
                        "marker": text in marked,
                        "entries": [],
                    },
                )["entries"].append(
                    {
                        "path": path or f"index #{key.key_prefix.index_id}",
                        "value": value,
                        "seq": version.seq,
                        "files": list(version.files),
                        "removed": bool(sound) and sound[-1].kind == DELETED_KIND,
                        "obsolete": bool(active) and not any(name in active for name in version.files),
                        "damaged": not version.unverified and damaged.issuperset(version.files),
                        "unverified": version.unverified or doubtful_path,
                    }
                )
    return list(threads.values())


def _is_record_key(raw_key: bytes) -> bool:
    """Tell whether a raw key is that of a stored record."""
    try:
        return chrome.KeyPrefix.FromBytes(raw_key).GetKeyPrefixType().name == RECORD_PREFIX
    except Exception:
        return False


def load_indexeddb(folder: str | Path, progress: Progress | None = None, cancel: Cancel | None = None) -> IdbDump:
    """Read an IndexedDB folder into a dump of its databases and records."""
    folder = Path(folder)
    dump = IdbDump(path=norm_path(folder), origin="")
    blob_dir = folder.with_name(f"{folder.name.removesuffix('.leveldb')}.blob")
    dump.blob_dir = norm_path(blob_dir) if blob_dir.is_dir() else ""
    dump.files = [
        (item.name, item.stat().st_size) for item in sorted(folder.iterdir()) if item.is_file()
    ]
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr):
        active = read_manifest(folder, dump)
        groups, damaged = collect_versions(folder, dump, progress, cancel)
    names: dict[Any, Any] = {}
    store_names: dict[Any, Any] = {}
    data_keys: dict[Any, Any] = {}
    blob_keys: dict[Any, Any] = {}
    index_entries: dict[Any, Any] = {}
    index_paths: dict[Any, Any] = {}
    identity: tuple[Any, ...]
    unparsed = lost = 0
    for number, (raw_key, bucket) in enumerate(groups.items()):
        if number % CHECK_EVERY == 0:
            check_cancel(cancel)
        sound, unverified = split_versions(bucket)
        trusted = sound or unverified
        try:
            key = chrome.IndexedDbKey.FromBytes(raw_key, base_offset=trusted[0].offset)
        except Exception as failure:
            unparsed += 1
            lost += _is_record_key(raw_key) and any(item.kind != DELETED_KIND for item in trusted)
            log.skipped("IndexedDB key not parsed", f"{folder.name}: {type(failure).__name__}: {failure}")
            continue
        if isinstance(key, chrome.DatabaseNameKey):
            for item in trusted:
                if item.kind == DELETED_KIND:
                    continue
                database_id = int.from_bytes(item.value, "little")
                previous = names.get(database_id)
                if previous is None or (bool(sound), item.seq) >= previous[3]:
                    names[database_id] = (key.origin, key.database_name, trusted[-1].kind == DELETED_KIND, (bool(sound), item.seq))
        elif isinstance(key, chrome.ObjectStoreMetaDataKey):
            if key.metadata_type.name == "OBJECT_STORE_NAME":
                for item in trusted:
                    if item.kind == DELETED_KIND:
                        continue
                    try:
                        name = key.ParseValue(item.value)
                    except Exception as failure:
                        log.skipped("IndexedDB object-store name not read", f"{folder.name}: {type(failure).__name__}: {failure}")
                        continue
                    identity = (key.key_prefix.database_id, key.object_store_id)
                    if identity not in store_names or (bool(sound), item.seq) >= store_names[identity][1]:
                        store_names[identity] = (name, (bool(sound), item.seq))
        elif isinstance(key, chrome.ObjectStoreDataKey):
            identity = (key.key_prefix.database_id, key.key_prefix.object_store_id)
            data_keys.setdefault(identity, []).append((key, sound, unverified))
        elif isinstance(key, chrome.BlobEntryKey):
            identity = (
                key.key_prefix.database_id,
                key.key_prefix.object_store_id,
                key_text(to_plain(key.user_key.value)),
            )
            if sound or identity not in blob_keys:
                blob_keys[identity] = (key, trusted)
        elif isinstance(key, chrome.IndexDataKey):
            index_entries.setdefault((key.key_prefix.database_id, key.key_prefix.object_store_id), []).append((key, sound, unverified))
        elif isinstance(key, chrome.IndexMetaDataKey) and key.metadata_type.name == "KEY_PATH":
            identity = (key.key_prefix.database_id, key.object_store_id, key.index_id)
            if sound or identity not in index_paths:
                index_paths[identity] = (key, trusted)
    match =None if dump.blob_dir else matching_blob_dir(folder, blob_keys)
    if match:
        blob_dir, found, expected = match
        dump.blob_dir = norm_path(blob_dir)
        dump.messages.append(f"The folder {blob_dir.name} was used as the blob store: it matches {found:,} of {expected:,} recorded blobs by number and size")
        log.info("%s: %s", folder, dump.messages[-1])
    for database_id, (origin, name, deleted, _) in sorted(names.items(), key=lambda pair: not pair[1][3][0]):
        dump.databases[database_id] = IdbDatabase(database_id, name, origin_from_name(origin), deleted=deleted)
    dump.origin = next((item.origin for item in dump.databases.values() if item.origin), "")
    for (database_id, store_id), (name, _) in store_names.items():
        database = dump.databases.setdefault(
            database_id, IdbDatabase(database_id, f"database#{database_id}", dump.origin)
        )
        database.stores[store_id] = name
    total = sum(len(items) for items in data_keys.values())
    done = 0
    counters = {"decode_errors": 0, "records": 0}
    for (database_id, store_id), items in sorted(data_keys.items()):
        database = dump.databases.setdefault(
            database_id, IdbDatabase(database_id, f"database#{database_id}", dump.origin)
        )
        store_name = database.stores.get(store_id, f"store#{store_id}")
        borrowed_name = (database_id in names and not names[database_id][3][0]) or ((database_id, store_id) in store_names and not store_names[(database_id, store_id)][1][0])
        for key, sound, unverified in items:
            done += 1
            if done % 2048 == 0:
                check_cancel(cancel)
                if progress:
                    progress("Decoding records", done, total)
            plain_key = to_plain(key.encoded_user_key.value)
            text = key_text(plain_key)
            entry_key, blob_versions = blob_keys.get((database_id, store_id, text), (None, None))
            versions = listed_versions(sound, unverified)
            for item, state in versions:
                record = IdbRecord(
                    source=dump.path,
                    origin=dump.origin,
                    database=database.name,
                    database_id=database_id,
                    store=store_name,
                    store_id=store_id,
                    key=plain_key,
                    key_text=text,
                    value=None,
                    state=state,
                    seq=item.seq,
                    offset=item.offset,
                    files=item.files,
                    versions=len(versions),
                    deleted_db=database.deleted,
                )
                record.flags.extend(storage_flags(item, state, active, damaged))
                if item.kind != DELETED_KIND:
                    try:
                        record.value, record.idb_version = _decode_version(
                            record, key, item, blob_versions, entry_key, blob_dir, database_id
                        )
                    except Exception as error:
                        counters["decode_errors"] += 1
                        record.error = f"{type(error).__name__}: {error}"
                        log.skipped("IndexedDB record could not be decoded", f"{database.name} / {store_name} / {text[:60]}: {record.error}")
                        record.raw_preview = item.value[:RAW_PREVIEW_BYTES].hex()
                        if "blob-missing" not in record.flags:
                            record.flags.append("decode-error")
                if state != UNVERIFIED:
                    if borrowed_name:
                        record.flags.append(NAME_FLAG)
                    if record.blobs and all(version.unverified for version in blob_versions):
                        record.flags.append(BLOB_LINK_FLAG)
                dump.records.append(record)
                counters["records"] += 1
    dump.thread_leftovers = thread_leftovers(dump, index_entries, index_paths, data_keys, active, damaged, cancel)
    referenced ={item["path"] for record in dump.records for item in record.blobs}
    if dump.blob_dir:
        dump.blob_files = [
            {"path": norm_path(item), "size": item.stat().st_size, "referenced": norm_path(item) in referenced}
            for item in sorted(blob_dir.rglob("*"))
            if item.is_file()
        ]
    dump.stats.update(counters)
    dump.stats["unparsed_keys"] = unparsed
    if lost:
        dump.stats[LOST_RECORDS] = lost
    for line in stderr.getvalue().splitlines():
        if line.startswith("Unsupported file type"):
            dump.messages.append(line)
    return dump


def record_summary(record: IdbRecord) -> Row:
    """Give the main fields of a record as a dictionary."""
    return {
        "database": record.database,
        "store": record.store,
        "key": record.key,
        "state": record.state,
        "sequence": record.seq,
        "files": record.files,
        "flags": record.flags,
        "blobs": record.blobs,
        "error": record.error,
        "value": record.value,
    }
