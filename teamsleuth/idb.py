import contextlib
import enum
import io
import json
import math
import re
from dataclasses import dataclass, field, fields, is_dataclass
from datetime import datetime
from pathlib import Path

from dfindexeddb.indexeddb import types as idb_types
from dfindexeddb.indexeddb.chromium import blink, record as chrome, v8
from dfindexeddb.leveldb import record as leveldb_record

from teamsleuth import log
from teamsleuth.util import norm_path, read_varint

# dfindexeddb 20260210 rejects V8 serialization format > 15; recent WebView2 writes 16
V8_MAX_VERSION = 16
V8_VERIFIED_VERSION = 15
v8.ValueDeserializer.LATEST_VERSION = V8_MAX_VERSION

CURRENT = "current"
HISTORICAL = "historical"
DELETED = "deleted"
TOMBSTONE = "tombstone"
STATES = (CURRENT, HISTORICAL, DELETED, TOMBSTONE)
ORIGIN_RE = re.compile(r"^(?P<scheme>[a-z]+)_(?P<host>.+?)_(?P<port>\d+)(?:@\d+)?$")
SSV_TAG = 0xFF
SSV_TRAILER_TAG = 0xFE
SSV_TRAILER_SIZE = 13
SSV_FIRST_WITH_TRAILER = 21
DELETED_KIND = "DELETED"
BLOB_SEQ_TOLERANCE = 16
RAW_PREVIEW_BYTES = 96
LEVELDB_SUFFIXES = (".log", ".ldb")


class Cancelled(Exception):
    pass


@dataclass
class Version:
    seq: int
    offset: int
    kind: str
    value: bytes
    files: list = field(default_factory=list)


@dataclass
class IdbDatabase:
    id: int
    name: str
    origin: str
    stores: dict = field(default_factory=dict)
    deleted: bool = False


@dataclass
class IdbRecord:
    source: str
    origin: str
    database: str
    database_id: int
    store: str
    store_id: int
    key: object
    key_text: str
    value: object
    state: str
    seq: int
    offset: int
    files: list
    flags: list = field(default_factory=list)
    blobs: list = field(default_factory=list)
    error: str = ""
    raw_preview: str = ""
    idb_version: int = 0
    versions: int = 1
    deleted_db: bool = False


@dataclass
class IdbDump:
    path: str
    origin: str
    databases: dict = field(default_factory=dict)
    records: list = field(default_factory=list)
    messages: list = field(default_factory=list)
    stats: dict = field(default_factory=dict)
    files: list = field(default_factory=list)
    active_files: list = field(default_factory=list)
    blob_dir: str = ""
    blob_files: list = field(default_factory=list)
    kind: str = "indexeddb"


class _Undefined:
    def __reduce__(self):
        return "UNDEFINED"


UNDEFINED = _Undefined()


def to_plain(value):
    result = _plain(value)
    return None if result is UNDEFINED else result


def _plain(value):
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


def _plain_array(array):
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


def ssv_versions(buffer, skip_idb_version=True):
    index = read_varint(buffer, 0)[1] if skip_idb_version else 0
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


def origin_from_name(name):
    match = ORIGIN_RE.match(name or "")
    if not match:
        return name or ""
    port = match.group("port")
    suffix = "" if port in ("0", "443", "80") else f":{port}"
    return f"{match.group('scheme')}://{match.group('host')}{suffix}"


def key_text(value):
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)


def check_cancel(cancel):
    if cancel and cancel():
        raise Cancelled()


def collect_versions(folder, dump, progress, cancel):
    groups = {}
    files = sorted(
        (item for item in folder.iterdir() if item.suffix in LEVELDB_SUFFIXES),
        key=lambda item: item.name,
    )
    for number, path in enumerate(files, 1):
        check_cancel(cancel)
        if progress:
            progress(f"Reading {path.name}", number, len(files))
        count = 0
        try:
            for item in leveldb_record.LevelDBRecord.FromFile(path):
                raw = item.record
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
                    )
                elif path.name not in existing.files:
                    existing.files.append(path.name)
                count += 1
        except Exception as error:
            dump.messages.append(
                f"{path.name}: stopped after {count} records ({type(error).__name__}: {error})"
            )
            log.warning("%s: stopped after %s records (%s: %s)", path, count, type(error).__name__, error)
        dump.stats[path.name] = count
    return groups


def read_manifest(folder, dump):
    try:
        latest = leveldb_record.FolderReader(folder).GetLatestVersion()
    except Exception as error:
        dump.messages.append(f"MANIFEST not usable: {error}")
        log.warning("%s: the MANIFEST is not usable (%s); every file is read and none is flagged as orphaned", folder, error)
        return set()
    active = {name for level in latest.active_files.values() for name in level}
    if latest.current_log:
        active.add(latest.current_log)
    dump.active_files = sorted(active)
    return active


def version_states(ordered):
    last_value = max(
        (index for index, item in enumerate(ordered) if item.kind != DELETED_KIND),
        default=-1,
    )
    final_deleted = ordered[-1].kind == DELETED_KIND
    states = []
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


def _blob_path(blob_dir, database_id, number):
    return blob_dir / f"{database_id:x}" / f"{(number & 0xFF00) >> 8:02x}" / f"{number:x}"


def _nearest(versions, seq):
    candidates = [item for item in versions if item.kind != DELETED_KIND]
    if not candidates:
        return None
    close = [item for item in candidates if abs(item.seq - seq) <= BLOB_SEQ_TOLERANCE]
    pool = close or [item for item in candidates if item.seq <= seq] or candidates
    return min(pool, key=lambda item: abs(item.seq - seq))


def _blob_refs(entry_key, version, seq, blob_dir, database_id):
    nearest = _nearest(version, seq) if version else None
    if nearest is None:
        return []
    try:
        external = entry_key.ParseValue(nearest.value)
    except Exception as failure:
        log.skipped("IndexedDB blob reference not read", f"{type(failure).__name__}: {failure}")
        return []
    refs = []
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


def _decode_version(key, version, blob_versions, entry_key, blob_dir, database_id):
    flags = []
    blobs = []
    parsed = key.ParseValue(version.value)
    if parsed is None:
        return None, 0, flags, blobs
    blink_version, v8_version = ssv_versions(version.value)
    if v8_version and v8_version > V8_VERIFIED_VERSION:
        flags.append(f"v8-format-{v8_version}")
    if parsed.blob_size is None:
        if entry_key is not None and blob_versions:
            blobs = _blob_refs(entry_key, blob_versions, version.seq, blob_dir, database_id)
        return to_plain(parsed.value), parsed.version, flags, blobs
    flags.append("blob-wrapped")
    blobs = _blob_refs(entry_key, blob_versions, version.seq, blob_dir, database_id) if entry_key else []
    wrapper = next((item for item in blobs if item["exists"]), None)
    if wrapper is None:
        flags.append("blob-missing")
        raise FileNotFoundError(
            "value is stored in an external blob file that is not present"
            + (f" ({blobs[0]['path']})" if blobs else "")
        )
    data = Path(wrapper["path"]).read_bytes()
    wrapped_blink, wrapped_v8 = ssv_versions(data, skip_idb_version=False)
    if wrapped_v8 and wrapped_v8 > V8_VERIFIED_VERSION:
        flags.append(f"v8-format-{wrapped_v8}")
    return to_plain(blink.V8ScriptValueDecoder.FromBytes(data)), parsed.version, flags, blobs


def load_indexeddb(folder, progress=None, cancel=None):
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
        groups = collect_versions(folder, dump, progress, cancel)
    names, store_names, data_keys, blob_keys = {}, {}, {}, {}
    unparsed = 0
    for number, (raw_key, bucket) in enumerate(groups.items()):
        if number % 4096 == 0:
            check_cancel(cancel)
        ordered = sorted(bucket.values(), key=lambda item: (item.seq, item.offset))
        try:
            key = chrome.IndexedDbKey.FromBytes(raw_key, base_offset=ordered[0].offset)
        except Exception as failure:
            unparsed += 1
            log.skipped("IndexedDB key not parsed", f"{folder.name}: {type(failure).__name__}: {failure}")
            continue
        if isinstance(key, chrome.DatabaseNameKey):
            for item in ordered:
                if item.kind == DELETED_KIND:
                    continue
                database_id = int.from_bytes(item.value, "little")
                previous = names.get(database_id)
                if previous is None or item.seq >= previous[3]:
                    names[database_id] = (key.origin, key.database_name, ordered[-1].kind == DELETED_KIND, item.seq)
        elif isinstance(key, chrome.ObjectStoreMetaDataKey):
            if key.metadata_type.name == "OBJECT_STORE_NAME":
                for item in ordered:
                    if item.kind == DELETED_KIND:
                        continue
                    try:
                        name = key.ParseValue(item.value)
                    except Exception as failure:
                        log.skipped("IndexedDB object-store name not read", f"{folder.name}: {type(failure).__name__}: {failure}")
                        continue
                    identity = (key.key_prefix.database_id, key.object_store_id)
                    if identity not in store_names or item.seq >= store_names[identity][1]:
                        store_names[identity] = (name, item.seq)
        elif isinstance(key, chrome.ObjectStoreDataKey):
            identity = (key.key_prefix.database_id, key.key_prefix.object_store_id)
            data_keys.setdefault(identity, []).append((key, ordered))
        elif isinstance(key, chrome.BlobEntryKey):
            identity = (
                key.key_prefix.database_id,
                key.key_prefix.object_store_id,
                key_text(to_plain(key.user_key.value)),
            )
            blob_keys[identity] = (key, ordered)
    for database_id, (origin, name, deleted, _) in names.items():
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
        for key, ordered in items:
            done += 1
            if done % 2048 == 0:
                check_cancel(cancel)
                if progress:
                    progress("Decoding records", done, total)
            plain_key = to_plain(key.encoded_user_key.value)
            text = key_text(plain_key)
            entry_key, blob_versions = blob_keys.get((database_id, store_id, text), (None, None))
            states = version_states(ordered)
            for item, state in zip(ordered, states):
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
                    versions=len(ordered),
                    deleted_db=database.deleted,
                )
                if active and not any(name in active for name in item.files):
                    record.flags.append("orphaned-file")
                if item.kind != DELETED_KIND:
                    try:
                        value, version, flags, blobs = _decode_version(
                            key, item, blob_versions, entry_key, blob_dir, database_id
                        )
                        record.value, record.idb_version = value, version
                        record.flags.extend(flags)
                        record.blobs = blobs
                    except Exception as error:
                        counters["decode_errors"] += 1
                        record.error = f"{type(error).__name__}: {error}"
                        log.skipped("IndexedDB record could not be decoded", f"{database.name} / {store_name} / {text[:60]}: {record.error}")
                        record.raw_preview = item.value[:RAW_PREVIEW_BYTES].hex()
                        if "blob-missing" not in record.flags:
                            record.flags.append("decode-error")
                dump.records.append(record)
                counters["records"] += 1
    referenced = {item["path"] for record in dump.records for item in record.blobs}
    if dump.blob_dir:
        dump.blob_files = [
            {"path": norm_path(item), "size": item.stat().st_size, "referenced": norm_path(item) in referenced}
            for item in sorted(blob_dir.rglob("*"))
            if item.is_file()
        ]
    dump.stats.update(counters)
    dump.stats["unparsed_keys"] = unparsed
    for line in stderr.getvalue().splitlines():
        if line.startswith("Unsupported file type"):
            dump.messages.append(line)
    return dump


def record_summary(record):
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
