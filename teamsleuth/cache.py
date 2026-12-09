"""Reads the web caches that Chromium, Firefox and Safari keep (block-file, simple, Cache Storage, Firefox and Safari caches) into rows, and reads the bodies they hold."""

from __future__ import annotations

import gzip
import os
import re
import struct
import zlib
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO

from teamsleuth import firefox, gecko, log, reading, safari, safaricache, sources
from teamsleuth.aliases import Cancel, Progress, Row
from teamsleuth.files import SqliteSnapshot
from teamsleuth.idb import APPLE_DOUBLE, UNVERIFIED, IdbDump, check_cancel
from teamsleuth.reading import PathLike
from teamsleuth.util import fmt_ts, from_chromium_us, http_date, long_path, norm_path, parse_protobuf, ts_key

KIND_BLOCKFILE = "HTTP cache"
KIND_STORAGE = "Cache Storage"
KIND_SIMPLE = "Simple cache"
KIND_GECKO = "Firefox cache"
KIND_SAFARI = "Safari Cache Storage"
CANCEL_EVERY = 200
SNIFF_LENGTH = 512
SIMPLE_NAME_RE = re.compile(r"^[0-9a-f]{16}_0$")
SIMPLE_MAGIC = 0xFCFB6D1BA7725C30
SIMPLE_EOF_MAGIC = 0xF4FA6F45970D41D8
SIMPLE_HEADER = struct.Struct("<QIIII")
EOF_HAS_KEY_SHA256 = 2
SHA256_BYTES = 32
INDEX_MAGIC = 0xC103CAC3
BLOCK_MAGIC = 0xC104CAC3
BLOCK_HEADER_BYTES = 8192
ENTRY_SIZE_OFFSET = 12
ALLOCATION_MAP_OFFSET = 80
READ_THREADS = 8
URL_RE = re.compile(r"https?://[^\x00-\x20\"]+")
ALLOCATION_MAP_WORDS = 2028
ENTRY_BLOCK_BYTES = 256
ENTRY_STORE = struct.Struct("<IIIiiiQiI4i4II4iI")
BLOCK_SIZES = {1: 36, 2: 256, 3: 1024, 4: 4096}
ENTRY_STATES = {0: "normal", 1: "evicted", 2: "doomed"}
KEY_RE = re.compile(rb"^[ -~]{4,}$")
RESPONSE_FLAG_EXTRA = 1 << 31
BODY_LIMIT = 64 * 1024 * 1024
TEXT_TYPES = ("json", "text", "xml", "javascript", "html", "css", "svg")
SCRIPT_URL_NOTE = "URL resolved from the Service Worker database"
CODE_KEY_PREFIX = "_key"
CODE_KEY_SEPARATOR = " \n"
CODE_HEADER = struct.Struct("<qI")
CODE_HASH_CHARS = 64
CODE_NOTE = "Code cache entry: compiled script, not interpreted. The time is when the script’s response was first received (later “not modified” checks do not change it), not when anyone used it."
CODE_NOTE_NO_TIME = "Code cache entry: compiled script, not interpreted. No time was read from it."
CODE_NOTE_OLD = "Code cache entry: compiled script, not interpreted. This case was saved before its time was read: parse the source folders again to see it."
STATUS_RE = re.compile(r"^HTTP/\S+\s+(\d{3})")
MAGIC_TYPES = (
    (b"\x89PNG", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF8", "image/gif"),
    (b"%PDF", "application/pdf"),
    (b"PK\x03\x04", "application/zip"),
    (b"\x1f\x8b", "application/gzip"),
    (b"\x00asm", "application/wasm"),
    (b"wOF2", "font/woff2"),
    (b"wOFF", "font/woff"),
)


def _plausible(us: Any) -> datetime | None:
    """Read a Chromium time in microseconds, or None if it is not one."""
    return from_chromium_us(us) if isinstance(us, int) and us > 0 else None


def _time(us: Any) -> str:
    """Give a Chromium time as text, or an empty text if it is not plausible."""
    moment = _plausible(us)
    return fmt_ts(moment) if moment and 2000 <= moment.year <= 2100 else ""


def code_cache_key(key: str) -> tuple[str, str] | None:
    """Split the key of a code cache entry into the script address and the sites that loaded it."""
    if not key.startswith(CODE_KEY_PREFIX) or CODE_KEY_SEPARATOR not in key:
        return None
    address, *sites = key.removeprefix(CODE_KEY_PREFIX).split(CODE_KEY_SEPARATOR)
    return address, "; ".join(sites)


def _code_time(details: bytes, code_bytes: int) -> int:
    """Read the time a script's response was first received from the details of a code cache entry."""
    if len(details) < CODE_HEADER.size:
        return 0
    stamp, size = CODE_HEADER.unpack_from(details)
    extra = len(details) - CODE_HEADER.size
    fits = (extra == size and not code_bytes) or (not extra and code_bytes == size) or (extra == CODE_HASH_CHARS and not code_bytes)
    return stamp if fits else 0


def name_code_entry(row: Row) -> None:
    """Give a code cache row the script address and the sites that loaded it."""
    code = code_cache_key(row.get("key") or "")
    row["loaded_by"] = ""
    if code:
        row["url"], row["loaded_by"] = code
        row["note"] = row.get("note") or CODE_NOTE_OLD


def _url_from_key(key: str) -> str:
    """Give the address out of a cache key."""
    if "_dk_" in key or key.startswith(("1/", "0/")):
        return key.rsplit(" ", 1)[-1]
    return key


def parse_response_info(data: bytes) -> Row:
    """Read the status, headers and times from the stored response information."""
    info: Row = {"status": "", "headers": [], "request_time": "", "response_time": ""}
    start = data.find(b"HTTP/")
    if start < 0:
        return info
    end = data.find(b"\x00\x00", start)
    lines = data[start : end if end > 0 else len(data)].decode("utf-8", "replace").split("\x00")
    match = STATUS_RE.match(lines[0])
    info["status"] = int(match.group(1)) if match else ""
    info["headers"] = [tuple(line.split(":", 1)) for line in lines[1:] if ":" in line]
    info["headers"] = [(name.strip(), value.strip()) for name, value in info["headers"]]
    if len(data) >= 28:
        offset = 8 + (4 if struct.unpack_from("<I", data, 4)[0] & RESPONSE_FLAG_EXTRA else 0)
        requested, responded = struct.unpack_from("<qq", data, offset)
        info["request_time"], info["response_time"] = _time(requested), _time(responded)
    return info


def parse_cache_metadata(data: bytes) -> Row:
    """Read the status, headers and times from Cache Storage metadata."""
    fields = parse_protobuf(data)
    response = parse_protobuf(fields.get(2, [b""])[0]) if isinstance(fields.get(2, [b""])[0], bytes) else {}
    headers: list[tuple[str, str]] = []
    for item in response.get(4, []):
        pair = parse_protobuf(item) if isinstance(item, bytes) else {}
        headers.append((str(pair.get(1, [""])[0]), str(pair.get(2, [""])[0])))
    request = fields.get(1, [b""])[0]
    request = parse_protobuf(request) if isinstance(request, bytes) else {}
    return {
        "status": response.get(1, [""])[0],
        "headers": headers,
        "response_time": _time(response.get(6, [None])[0]),
        "request_time": _time(fields.get(3, [None])[0]),
        "method": str(request.get(1, [""])[0]),
    }


def header(headers: Iterable[tuple[str, str]], name: str) -> str:
    """Give the value of a header by name, or an empty text."""
    name = name.lower()
    return next((value for key, value in headers if key.lower() == name), "")


def _row(kind: str, cache: str, source: str, key: str, info: Row, body_size: int, location: Row, state: str, note: str = "", created: str = "") -> Row:
    """Build a cache row."""
    headers = info["headers"]
    server_date = fmt_ts(http_date(header(headers, "date")))
    code = code_cache_key(key)
    return {
        "time": info["response_time"] or server_date or created,
        "_time": ts_key(info["response_time"] or server_date or created),
        "url": code[0] if code else _url_from_key(key),
        "loaded_by": code[1] if code else "",
        "key": key,
        "method": info.get("method", ""),
        "status": info["status"],
        "content_type": header(headers, "content-type").split(";")[0],
        "encoding": header(headers, "content-encoding"),
        "body_size": body_size,
        "cache": f"{kind}: {cache}" if cache else kind,
        "date": server_date,
        "last_modified": fmt_ts(http_date(header(headers, "last-modified"))),
        "request_time": info["request_time"],
        "created": created,
        "headers": headers,
        "state": state,
        "note": note,
        "source": source,
        "body": location,
    }


def _simple_eof(handle: BinaryIO, position: int) -> tuple[int, int] | None:
    """Read the end record of a simple cache entry, giving its flags and the size of its metadata."""
    handle.seek(position)
    raw = handle.read(SIMPLE_HEADER.size)
    magic, flags, _, size, _ = SIMPLE_HEADER.unpack(raw) if len(raw) == SIMPLE_HEADER.size else (0, 0, 0, 0, 0)
    return (flags, size) if magic == SIMPLE_EOF_MAGIC else None


def read_simple_entry(path: PathLike, kind: str, cache_name: str) -> Row | None:
    """Read one simple cache or Cache Storage entry file into a row."""
    path = Path(path)
    total = path.stat().st_size
    with reading.whole(path) as handle:
        magic, _, key_length, _, _ = SIMPLE_HEADER.unpack(handle.read(SIMPLE_HEADER.size))
        if magic != SIMPLE_MAGIC:
            return None
        key = handle.read(key_length).decode("utf-8", "replace")
        tail = _simple_eof(handle, total - SIMPLE_HEADER.size)
        if tail is None:
            return None
        flags, meta_size = tail
        meta_start = total - SIMPLE_HEADER.size - (SHA256_BYTES if flags & EOF_HAS_KEY_SHA256 else 0) - meta_size
        handle.seek(meta_start)
        meta = handle.read(meta_size)
    body_start = SIMPLE_HEADER.size + key_length
    body_size = max(meta_start - SIMPLE_HEADER.size - body_start, 0)
    note = ""
    info: Row
    if code_cache_key(key):
        info = {"status": "", "headers": [], "request_time": "", "response_time": _time(_code_time(meta, body_size))}
        note = CODE_NOTE if info["response_time"] else CODE_NOTE_NO_TIME
    else:
        info = parse_cache_metadata(meta) if kind == KIND_STORAGE else parse_response_info(meta)
        if kind == KIND_STORAGE and not info["headers"]:
            info = parse_response_info(meta)
    return _row(
        kind,
        cache_name,
        norm_path(path),
        key,
        info,
        body_size,
        {"type": "file", "path": norm_path(path), "start": body_start, "size": body_size},
        "current",
        note,
    )


def _storage_index(folder: Path) -> dict[str, str]:
    """Map the folder names of a Cache Storage to the cache names its index gives."""
    names: dict[str, str] = {}
    index = folder / "index.txt"
    try:
        stored = reading.read_bytes(index) if index.is_file() else b""
    except OSError:
        return names
    for entry in parse_protobuf(stored).get(1, []):
        fields = parse_protobuf(entry) if isinstance(entry, bytes) else {}
        if 1 in fields and 2 in fields:
            names[str(fields[2][0])] = str(fields[1][0])
    return names


class BlockCache:
    def __init__(self, folder: PathLike) -> None:
        """Set up reading the block files of a cache folder."""
        self.folder = Path(folder)
        self.files: dict[int, bytes] = {}
        self.allocation: dict[int, tuple[int, ...]] = {}

    def block_file(self, number: int) -> bytes:
        """Read a block file, or give empty bytes if it cannot be read."""
        if number not in self.files:
            path = self.folder / f"data_{number}"
            try:
                self.files[number] = reading.read_bytes(sources.resolve(path)) if sources.is_file(path) else b""
            except OSError:
                self.files[number] = b""
        return self.files[number]

    def allocated(self, number: int, block: int) -> bool:
        """Tell whether a block of a block file is marked as in use."""
        if number not in self.allocation:
            data = self.block_file(number)
            self.allocation[number] = struct.unpack_from(f"<{ALLOCATION_MAP_WORDS}I", data, ALLOCATION_MAP_OFFSET) if len(data) >= BLOCK_HEADER_BYTES else ()
        words = self.allocation[number]
        return bool(words and block // 32 < len(words) and words[block // 32] >> (block % 32) & 1)

    def read(self, address: int, size: int) -> bytes:
        """Read the bytes that a cache address points to."""
        if not address & 0x80000000 or size <= 0:
            return b""
        kind = (address >> 28) & 7
        if kind == 0:
            path, offset = self.folder / f"f_{address & 0x0FFFFFFF:06x}", 0
        elif kind in BLOCK_SIZES:
            path = self.folder / f"data_{(address >> 16) & 0xFF}"
            offset = BLOCK_HEADER_BYTES + (address & 0xFFFF) * BLOCK_SIZES[kind]
        else:
            return b""
        try:
            if not sources.is_file(path):
                return b""
            with reading.whole(sources.resolve(path)) as handle:
                handle.seek(offset)
                return handle.read(size)
        except OSError:
            return b""

    def where(self, address: int) -> str:
        """Describe where a cache address points to."""
        if not address & 0x80000000:
            return ""
        kind = (address >> 28) & 7
        return f"f_{address & 0x0FFFFFFF:06x}" if kind == 0 else f"data_{(address >> 16) & 0xFF} block {address & 0xFFFF}"


def sniff_type(head: bytes) -> str:
    """Guess a content type from the first bytes of a body."""
    for magic, label in MAGIC_TYPES:
        if head.startswith(magic):
            return label
    if head[4:8] == b"ftyp":
        return "video/mp4 (ISO media)"
    if head.lstrip()[:1] in (b"{", b"["):
        return "application/json (guessed)"
    if head.lstrip().lower().startswith((b"<!doctype", b"<html")):
        return "text/html (guessed)"
    return "unknown"


def orphan_files(cache: BlockCache, referenced: Collection[int]) -> list[Row]:
    """Give rows for the data files in a block cache that no entry refers to."""
    rows: list[Row] = []
    for path in sorted(cache.folder.glob("f_??????")):
        number = int(path.name[2:], 16)
        if number in referenced or not path.is_file():
            continue
        try:
            with reading.whole(path) as handle:
                head = handle.read(32)
            size = path.stat().st_size
            modified = fmt_ts(path.stat().st_mtime * 1000)
        except OSError:
            continue
        info: Row = {"status": "", "headers": [], "request_time": "", "response_time": ""}
        rows.append(
            _row(
                KIND_BLOCKFILE,
                "orphaned data file",
                norm_path(cache.folder),
                path.name,
                info,
                size,
                {"type": "file", "path": norm_path(path), "start": 0, "size": size},
                "deleted",
                "no surviving cache entry; time is the file's modified time; type sniffed from content",
                modified,
            )
            | {"url": f"(no entry) {path.name}", "content_type": sniff_type(head)}
        )
    return rows


def scan_blockfile(folder: PathLike, progress: Progress | None = None, cancel: Cancel | None = None) -> list[Row]:
    """Read a block-file cache folder into rows, with its orphaned data files."""
    cache = BlockCache(folder)
    rows: list[Row] = []
    referenced: set[int] = set()
    for number in range(1, 16):
        data = cache.block_file(number)
        if len(data) < BLOCK_HEADER_BYTES or struct.unpack_from("<I", data, 0)[0] != BLOCK_MAGIC:
            continue
        if struct.unpack_from("<i", data, ENTRY_SIZE_OFFSET)[0] != ENTRY_BLOCK_BYTES:
            continue
        blocks = (len(data) - BLOCK_HEADER_BYTES) // ENTRY_BLOCK_BYTES
        for block in range(blocks):
            if block % 2048 == 0:
                check_cancel(cancel)
            offset = BLOCK_HEADER_BYTES + block * ENTRY_BLOCK_BYTES
            row = _blockfile_entry(cache, data, offset, number, block)
            if row:
                rows.append(row)
                referenced.update(row.pop("external"))
    return rows + orphan_files(cache, referenced)


def _blockfile_entry(cache: BlockCache, data: bytes, offset: int, number: int, block: int) -> Row | None:
    """Read one entry of a block file into a row, or None if the block holds no entry."""
    fields = ENTRY_STORE.unpack_from(data, offset)
    _, _, _, _, _, state, created, key_length, long_key = fields[:9]
    sizes, addresses = fields[9:13], fields[13:17]
    if state not in ENTRY_STATES or not 0 < key_length < 1 << 16 or not _time(created):
        return None
    raw_key = cache.read(long_key, key_length) if long_key else data[offset + ENTRY_STORE.size : offset + ENTRY_STORE.size + key_length]
    if not KEY_RE.match(raw_key):
        return None
    key = raw_key.decode("utf-8", "replace")
    info = parse_response_info(cache.read(addresses[0], sizes[0]))
    allocated = cache.allocated(number, block)
    notes = [] if allocated else ["unallocated block (recovered)"]
    if state != 0:
        notes.append(f"entry {ENTRY_STATES[state]}")
    location = {"type": "block", "folder": norm_path(cache.folder), "address": addresses[1], "size": sizes[1]}
    row = _row(
        KIND_BLOCKFILE,
        "",
        norm_path(cache.folder),
        key,
        info,
        max(sizes[1], 0),
        location,
        "current" if allocated and state == 0 else "deleted",
        "; ".join(notes) + (f" [{cache.where(addresses[1])}]" if addresses[1] else ""),
        _time(created),
    )
    row["external"] = [address & 0x0FFFFFFF for address in (long_key, *addresses) if address & 0x80000000 and (address >> 28) & 7 == 0]
    return row


def _read_task(task: tuple[Path, str, str]) -> tuple[Row | None, Path]:
    """Read one simple cache entry, giving its row, or None with the entry's path if it cannot be read."""
    try:
        return read_simple_entry(*task), task[0]
    except (OSError, struct.error):
        return None, task[0]


def _gecko_body(path: PathLike, limit: int = BODY_LIMIT) -> bytes:
    """Read the body of a Firefox cache entry, up to a limit."""
    content, sound = gecko.unframe(reading.read_bytes(sources.resolve(path)))
    if not sound:
        log.warning("%s: a checksum in this cached body did not match, so it may be damaged", path)
    return content[:limit]


def _gecko_row(cache_name: str, source: str, url: str, info: Row, path: Path, state: str, note: str = "", created: str = "") -> Row:
    """Build a row for a Firefox cache entry."""
    present = path.is_file()
    row = _row(
        KIND_GECKO,
        cache_name,
        source,
        url,
        info,
        path.stat().st_size if present else 0,
        {"type": "gecko", "path": norm_path(path), "size": path.stat().st_size if present else 0},
        state,
        "; ".join(filter(None, [note, "" if present else "its body file is not present or cannot be opened"])),
        created,
    )
    row["url"] = url
    return row


def scan_gecko(folder: PathLike, progress: Progress | None = None, cancel: Cancel | None = None) -> list[Row]:
    """Read a Firefox cache folder into rows, with its orphaned body files."""
    folder = Path(folder)
    bodies = firefox.files_below(folder / firefox.BODIES_FOLDER)
    rows: list[Row]
    used: set[str]
    rows, used = [], set()
    snapshot = SqliteSnapshot(folder / firefox.CACHE_DATABASE)
    try:
        connection = snapshot.connection
        names = {number: key.decode("utf-16-le", "replace") if isinstance(key, bytes) else str(key or "") for key, number in connection.execute("SELECT key, cache_id FROM storage")}
        headers: defaultdict[Any, list[tuple[str, str]]] = defaultdict(list)
        for name, value, entry in connection.execute("SELECT name, value, entry_id FROM response_headers"):
            headers[entry].append((str(name), str(value)))
        found = connection.execute("SELECT id, request_method, request_url_no_query, request_url_query, response_status, response_body_id, cache_id FROM entries ORDER BY id")
        for number, (entry, method, address, query, status, body, cache_id) in enumerate(found):
            if number % CANCEL_EVERY == 0:
                check_cancel(cancel)
            file = f"{body}{firefox.BODY_SUFFIX}" if body else ""
            path = bodies.get(file, folder / firefox.BODIES_FOLDER / (file or "(no body)"))
            used.add(file)
            query = str(query or "")
            info: Row = {"status": status, "headers": headers.get(entry, []), "request_time": "", "response_time": "", "method": str(method or "")}
            row = _gecko_row(names.get(cache_id, ""), norm_path(folder), f"{address}{query if not query or query.startswith('?') else '?' + query}", info, path, "current")
            if row["encoding"]:
                row.update(note="; ".join(filter(None, [row["note"], f"Firefox stored the body already decompressed (sent as {row['encoding']})"])), encoding="")
            rows.append(row)
    finally:
        snapshot.close()
    for name, path in sorted(bodies.items()):
        if name in used:
            continue
        try:
            kind = sniff_type(_gecko_body(path, SNIFF_LENGTH))
        except (OSError, ValueError):
            kind = "unknown"
        row = _gecko_row(
            "orphaned body file",
            norm_path(folder),
            name,
            {"status": "", "headers": [], "request_time": "", "response_time": ""},
            path,
            "deleted",
            "no cache entry refers to it; time is the file’s modified time; type sniffed from content",
            fmt_ts(path.stat().st_mtime * 1000) if path.is_file() else "",
        )
        rows.append(row | {"url": f"(no entry) {name}", "content_type": kind})
    return rows


def _children(folder: Path) -> list[tuple[Path, bool]]:
    """List what a folder holds, as paths with whether each is a folder, however long the paths are."""
    with os.scandir(long_path(folder)) as entries:
        return sorted((folder / entry.name, entry.is_dir()) for entry in entries)


def _modified(path: Path) -> str:
    """Give the time a file was last written."""
    return fmt_ts(os.stat(long_path(path)).st_mtime * 1000)


def _safari_row(record: Path, identifier: str, name: str, salt: bytes, folder: Path) -> Row:
    """Build a row for one record of Safari's Cache Storage."""
    found = safaricache.read_record(record, salt)
    request, response = found["request"], found["response"]
    notes: list[str] = []
    if found["body_path"]:
        body = Path(found["body_path"])
        present = sources.is_file(body)
        sound = safaricache.body_sound(found, salt) if present else None
        size = int(found["body_size"]) if present else 0
        location = {"type": "file", "path": norm_path(body), "start": 0, "size": size}
        notes.append("" if present else "its body file is not present or cannot be opened")
    else:
        sound = found["body_sound"]
        size = int(found["body_size"])
        location = {"type": "file", "path": norm_path(record), "start": found["body_start"], "size": size}
    notes += [
        "" if found["header_sound"] and sound is not False else "a hash in this record did not match, so it may be damaged",
        "" if found["version"] in safaricache.TESTED_VERSIONS else f"format version {found['version']} was not tried on real data",
        "" if name else "its cache is not in the list of caches, so it was probably deleted",
        "the time is when the file was last written",
    ]
    info: Row = {"status": response["status"], "headers": response["headers"], "request_time": "", "response_time": "", "method": request["method"] or ""}
    row = _row(KIND_SAFARI, name or identifier, norm_path(folder), request["url"] or "", info, size, location, "current" if name else "deleted", "; ".join(filter(None, notes)), _modified(record))
    row["url"] = request["url"] or ""
    return row


def scan_safari(folder: PathLike, progress: Progress | None = None, cancel: Cancel | None = None) -> tuple[list[Row], list[str]]:
    """Read the Cache Storage folder of a site in Safari into rows, with the paths of records that could not be read."""
    folder = Path(folder)
    version = safaricache.version_folder(folder)
    rows: list[Row]
    failed: list[str]
    rows, failed = [], []
    if version is None:
        return rows, [norm_path(folder)]
    salt, names = safaricache.salt_of(version), safaricache.cache_names(folder)
    kept: set[Path] = set()
    for origin, _ in (item for item in _children(version / safaricache.RECORDS_FOLDER) if item[1]):
        for cache, _ in (item for item in _children(origin) if item[1]):
            if progress:
                progress(f"Reading Cache Storage {names.get(cache.name) or cache.name}", 0, 0)
            files = [item for item, is_folder in _children(cache) if not is_folder and not item.name.startswith(APPLE_DOUBLE)]
            for number, record in enumerate(item for item in files if not item.name.endswith(safaricache.BODY_SUFFIX)):
                if number % CANCEL_EVERY == 0:
                    check_cancel(cancel)
                kept.add(record.with_name(record.name + safaricache.BODY_SUFFIX))
                try:
                    rows.append(_safari_row(record, cache.name, names.get(cache.name, ""), salt, folder))
                except (OSError, ValueError, struct.error, UnicodeDecodeError) as failure:
                    log.skipped("Cache Storage record could not be read", f"{record}: {failure}")
                    failed.append(norm_path(record))
            for body in (item for item in files if item.name.endswith(safaricache.BODY_SUFFIX) and item not in kept):
                rows.append(
                    _row(KIND_SAFARI, names.get(cache.name) or cache.name, norm_path(folder), body.name, {"status": "", "headers": [], "request_time": "", "response_time": "", "method": ""}, sources.size(body) or 0, {"type": "file", "path": norm_path(body), "start": 0, "size": sources.size(body) or 0}, "deleted", "no record refers to this body file; time is the file’s modified time", _modified(body))
                    | {"url": f"(no entry) {body.name}"}
                )
    return rows, failed


def scan(path: PathLike, progress: Progress | None = None, cancel: Cancel | None = None) -> tuple[list[Row], list[str]]:
    """Read every web cache under a path into rows, with the paths of entries that could not be read."""
    if safari.is_cache_folder(path):
        return scan_safari(path, progress, cancel)
    if firefox.is_cache_folder(path):
        return scan_gecko(path, progress, cancel), []
    rows: list[Row]
    notes: list[str]
    tasks: list[tuple[Path, str, str]]
    rows, notes, tasks = [], [], []
    for current, _dirs, files in os.walk(path, onerror=reading.not_listed):
        check_cancel(cancel)
        folder = Path(current)
        names = set(files)
        if "index" in names and "data_1" in names:
            if progress:
                progress(f"Reading HTTP cache {folder.name}", 0, 0)
            rows.extend(scan_blockfile(folder, progress, cancel))
            continue
        entries = sorted(name for name in files if SIMPLE_NAME_RE.match(name))
        if entries:
            storage = (folder.parent / "index.txt").is_file() or (folder / "index.txt").is_file()
            label = _storage_index(folder.parent).get(folder.name, folder.name) if storage else folder.name
            tasks.extend((folder / name, KIND_STORAGE if storage else KIND_SIMPLE, label) for name in entries)
    pool = ThreadPoolExecutor(max_workers=READ_THREADS)
    try:
        for number, (row, entry) in enumerate(pool.map(_read_task, tasks), 1):
            if number % 200 == 0:
                check_cancel(cancel)
                if progress:
                    progress(f"Reading cache entries of {Path(path).name}", number, len(tasks))
            if row:
                rows.append(row)
            else:
                notes.append(str(entry))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return rows, notes


def script_urls(dumps: Iterable[IdbDump]) -> dict[str, str]:
    """Map the cache keys of service worker scripts to their addresses, from the Service Worker database."""
    urls: dict[str, str] = {}
    for dump in dumps:
        if dump.kind != "serviceworker_db":
            continue
        for record in dump.records:
            match = URL_RE.search(str(record.value or "")) if record.store == "RES" and record.state != UNVERIFIED else None
            if match:
                urls[record.key_text.rsplit("|", 1)[-1].strip()] = match.group(0)
    return urls


def apply_script_urls(rows: Iterable[Row], urls: Mapping[str, str]) -> None:
    """Give the script cache rows the addresses found in the Service Worker database."""
    for row in rows:
        if row["cache"].endswith("ScriptCache") and row["key"] in urls:
            row["url"] = urls[row["key"]]
            row["note"] = SCRIPT_URL_NOTE


def drop_script_urls(rows: Iterable[Row], dumps: Iterable[IdbDump]) -> None:
    """Take back the script addresses that the remaining Service Worker databases no longer give."""
    found = {(key, url) for dump in dumps for key, url in script_urls([dump]).items()}
    for row in rows:
        if row.get("note") == SCRIPT_URL_NOTE and (row["key"], row["url"]) not in found:
            row.update(url=_url_from_key(row["key"]), note="")


def decode_body(raw: bytes, encoding: str | None) -> tuple[bytes, str]:
    """Decompress a body, giving it with a note if that could not be done."""
    encoding = (encoding or "").lower()
    try:
        if "gzip" in encoding:
            return gzip.decompress(raw), ""
        if "deflate" in encoding:
            return zlib.decompress(raw), ""
        if "br" in encoding:
            import brotli

            return brotli.decompress(raw), ""
        if "zstd" in encoding:
            import zstd

            return zstd.decompress(raw), ""
    except ImportError:
        return raw, f"{encoding} decoder not installed — showing raw bytes"
    except Exception as error:
        log.skipped("Cached body could not be decoded", f"{encoding}: {error}")
        return raw, f"could not decode {encoding}: {error}"
    return raw, ""


def read_body(row: Row, limit: int = BODY_LIMIT) -> bytes:
    """Read the body of a cache row, up to a limit."""
    location = row["body"]
    if location["type"] == "gecko":
        if not sources.is_file(location["path"]):
            return b""
        try:
            return _gecko_body(location["path"], limit)
        except ValueError as failure:
            log.skipped("Cached body could not be decoded", f"{location['path']}: {failure}")
            return b""
    if location["type"] == "file":
        with reading.whole(sources.resolve(location["path"])) as handle:
            handle.seek(location["start"])
            return handle.read(min(location["size"], limit))
    return BlockCache(location["folder"]).read(location["address"], min(location["size"], limit))


def is_texty(row: Row) -> bool:
    """Tell whether a cache row holds a body of a text type."""
    kind = (row["content_type"] or "").lower()
    return any(item in kind for item in TEXT_TYPES)
