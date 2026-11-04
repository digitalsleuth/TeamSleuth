import contextlib
import io
from pathlib import Path

from teamsleuth.idb import (
    DELETED_KIND,
    IdbDump,
    IdbRecord,
    check_cancel,
    collect_versions,
    read_manifest,
    version_states,
)
from teamsleuth import log
from teamsleuth.util import fmt_ts, from_chromium_us, loads_loose, norm_path, parse_protobuf

KIND_LOCAL = "local_storage"
KIND_SESSION = "session_storage"
KIND_SERVICE_WORKER = "serviceworker_db"
KIND_GENERIC = "leveldb"
LABELS = {
    KIND_LOCAL: "Local Storage",
    KIND_SESSION: "Session Storage",
    KIND_SERVICE_WORKER: "Service Worker DB",
}
SERVICE_WORKER_FIELDS = {
    1: "registration_id",
    2: "scope_url",
    3: "script_url",
    4: "version_id",
    5: "is_active",
    6: "has_fetch_handler",
    7: "last_update_check_time",
    8: "resources_total_size_bytes",
}
PREVIEW_BYTES = 96
PRINTABLE_RATIO = 0.85


def _text(raw):
    return raw.decode("utf-8", "backslashreplace")


def _is_texty(raw):
    if not raw:
        return True
    text = raw.decode("utf-8", "replace")
    return sum(char.isprintable() or char in "\r\n\t" for char in text) / len(text) >= PRINTABLE_RATIO


def _generic_value(raw):
    if raw is None:
        return None
    if _is_texty(raw):
        return loads_loose(_text(raw)) or _text(raw)
    return f"<{len(raw)} bytes> {raw[:PREVIEW_BYTES].hex()}"


def _local_text(raw):
    if not raw:
        return ""
    body = raw[1:]
    if raw[0] == 0:
        return body.decode("utf-16-le", "replace")
    if raw[0] == 1:
        return body.decode("latin-1")
    return raw.decode("utf-8", "replace")


def _structured(text):
    return loads_loose(text) or text


def decode_local(raw_key, raw_value, context):
    if raw_key.startswith(b"_"):
        origin, _, name = raw_key[1:].partition(b"\x00")
        return _text(origin), _local_text(name), None if raw_value is None else _structured(_local_text(raw_value))
    if raw_key.startswith((b"META:", b"METAACCESS:")):
        label, _, origin = raw_key.partition(b":")
        fields = parse_protobuf(raw_value or b"")
        first = from_chromium_us(fields.get(1, [None])[0])
        value = {"last_accessed" if label == b"METAACCESS" else "last_modified": fmt_ts(first)}
        if 2 in fields:
            value["size_bytes"] = fields[2][0]
        return _text(origin), f"[{_text(label)}]", None if raw_value is None else value
    return "", _text(raw_key), _generic_value(raw_value)


def prepare_session(groups):
    origins = {}
    for raw_key, bucket in groups.items():
        if not raw_key.startswith(b"namespace-"):
            continue
        _, _, rest = raw_key.partition(b"-")
        _, _, origin = rest.partition(b"-")
        for item in bucket.values():
            if item.value:
                origins[item.value.decode("ascii", "ignore")] = _text(origin)
    return origins


def decode_session(raw_key, raw_value, context):
    if raw_key.startswith(b"map-"):
        _, _, rest = raw_key.partition(b"-")
        map_id, _, name = rest.partition(b"-")
        value = None if raw_value is None else _structured(raw_value.decode("utf-16-le", "replace"))
        return context.get(map_id.decode("ascii", "ignore"), f"map {_text(map_id)}"), _text(name), value
    if raw_key.startswith(b"namespace-"):
        _, _, rest = raw_key.partition(b"-")
        guid, _, origin = rest.partition(b"-")
        return _text(origin), f"[namespace {_text(guid)}]", None if raw_value is None else _text(raw_value)
    return "", _text(raw_key), _generic_value(raw_value)


def decode_service_worker(raw_key, raw_value, context):
    prefix, _, rest = raw_key.partition(b":")
    store = _text(prefix)
    key = _text(rest).replace("\x00", " | ")
    if prefix == b"REG" and raw_value is not None:
        fields = parse_protobuf(raw_value)
        value = {}
        for number, items in fields.items():
            name = SERVICE_WORKER_FIELDS.get(number, f"field_{number}")
            item = items[0]
            value[name] = fmt_ts(from_chromium_us(item)) if name == "last_update_check_time" else item
        return store, key, value
    return store or "[meta]", key or _text(raw_key), _generic_value(raw_value)


DECODERS = {
    KIND_LOCAL: (decode_local, None),
    KIND_SESSION: (decode_session, prepare_session),
    KIND_SERVICE_WORKER: (decode_service_worker, None),
}


def decode_generic(raw_key, raw_value, context):
    return "", _text(raw_key), _generic_value(raw_value)


def load_leveldb(folder, kind=KIND_GENERIC, progress=None, cancel=None):
    folder = Path(folder)
    dump = IdbDump(path=norm_path(folder), origin="", kind=kind)
    dump.files = [
        (item.name, item.stat().st_size) for item in sorted(folder.iterdir()) if item.is_file()
    ]
    with contextlib.redirect_stderr(io.StringIO()):
        active = read_manifest(folder, dump)
        groups = collect_versions(folder, dump, progress, cancel)
    decoder, prepare = DECODERS.get(kind, (decode_generic, None))
    context = prepare(groups) if prepare else {}
    label = LABELS.get(kind, f"LevelDB ({folder.name})")
    for number, (raw_key, bucket) in enumerate(groups.items()):
        if number % 4096 == 0:
            check_cancel(cancel)
        ordered = sorted(bucket.values(), key=lambda item: (item.seq, item.offset))
        for item, state in zip(ordered, version_states(ordered)):
            try:
                store, key, value = decoder(
                    raw_key, None if item.kind == DELETED_KIND else item.value, context
                )
                error = ""
            except Exception as failure:
                store, key, value, error = "", _text(raw_key), None, f"{type(failure).__name__}: {failure}"
                log.skipped("LevelDB record could not be decoded", f"{folder.name}: {error}")
            record = IdbRecord(
                source=dump.path,
                origin=store if store.startswith(("http", "file", "chrome")) else "",
                database=label,
                database_id=0,
                store=store,
                store_id=0,
                key=key,
                key_text=key,
                value=value,
                state=state,
                seq=item.seq,
                offset=item.offset,
                files=item.files,
                versions=len(ordered),
                error=error,
                raw_preview=item.value[:PREVIEW_BYTES].hex() if error else "",
            )
            if active and not any(name in active for name in item.files):
                record.flags.append("orphaned-file")
            dump.records.append(record)
    dump.records.sort(key=lambda item: (item.store, item.key_text, item.seq))
    dump.stats["records"] = len(dump.records)
    return dump
