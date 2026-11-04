import gzip
import os
import re
import struct
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from teamsleuth import log, sources
from teamsleuth.idb import check_cancel
from teamsleuth.util import fmt_ts, from_chromium_us, http_date, norm_path, parse_protobuf, ts_key

KIND_BLOCKFILE = "HTTP cache"
KIND_STORAGE = "Cache Storage"
KIND_SIMPLE = "Simple cache"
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
ENTRY_KEY_BYTES = 160
BLOCK_SIZES = {1: 36, 2: 256, 3: 1024, 4: 4096}
ENTRY_STATES = {0: "normal", 1: "evicted", 2: "doomed"}
KEY_RE = re.compile(rb"^[ -~]{4,}$")
RESPONSE_FLAG_EXTRA = 1 << 31
BODY_LIMIT = 64 * 1024 * 1024
TEXT_TYPES = ("json", "text", "xml", "javascript", "html", "css", "svg")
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


def _plausible(us):
    return from_chromium_us(us) if isinstance(us, int) and us > 0 else None


def _time(us):
    moment = _plausible(us)
    return fmt_ts(moment) if moment and 2000 <= moment.year <= 2100 else ""


def _url_from_key(key):
    if "_dk_" in key or key.startswith(("1/", "0/")):
        return key.rsplit(" ", 1)[-1]
    return key


def parse_response_info(data):
    info = {"status": "", "headers": [], "request_time": "", "response_time": ""}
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


def parse_cache_metadata(data):
    fields = parse_protobuf(data)
    response = parse_protobuf(fields.get(2, [b""])[0]) if isinstance(fields.get(2, [b""])[0], bytes) else {}
    headers = []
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


def header(headers, name):
    name = name.lower()
    return next((value for key, value in headers if key.lower() == name), "")


def _row(kind, cache, source, key, info, body_size, location, state, note="", created=""):
    headers = info["headers"]
    server_date = fmt_ts(http_date(header(headers, "date")))
    return {
        "time": info["response_time"] or server_date or created,
        "_time": ts_key(info["response_time"] or server_date or created),
        "url": _url_from_key(key),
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


def _simple_eof(handle, position):
    handle.seek(position)
    raw = handle.read(SIMPLE_HEADER.size)
    magic, flags, _, size, _ = SIMPLE_HEADER.unpack(raw) if len(raw) == SIMPLE_HEADER.size else (0, 0, 0, 0, 0)
    return (flags, size) if magic == SIMPLE_EOF_MAGIC else None


def read_simple_entry(path, kind, cache_name):
    path = Path(path)
    total = path.stat().st_size
    with open(path, "rb") as handle:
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
    body_end = meta_start - SIMPLE_HEADER.size
    info = parse_cache_metadata(meta) if kind == KIND_STORAGE else parse_response_info(meta)
    if kind == KIND_STORAGE and not info["headers"]:
        info = parse_response_info(meta)
    return _row(
        kind,
        cache_name,
        norm_path(path),
        key,
        info,
        max(body_end - body_start, 0),
        {"type": "file", "path": norm_path(path), "start": body_start, "size": max(body_end - body_start, 0)},
        "current",
    )


def _storage_index(folder):
    names = {}
    index = folder / "index.txt"
    if not index.is_file():
        return names
    for entry in parse_protobuf(index.read_bytes()).get(1, []):
        fields = parse_protobuf(entry) if isinstance(entry, bytes) else {}
        if 1 in fields and 2 in fields:
            names[str(fields[2][0])] = str(fields[1][0])
    return names


class BlockCache:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.files = {}
        self.allocation = {}

    def block_file(self, number):
        if number not in self.files:
            path = self.folder / f"data_{number}"
            self.files[number] = Path(sources.resolve(path)).read_bytes() if sources.is_file(path) else b""
        return self.files[number]

    def allocated(self, number, block):
        if number not in self.allocation:
            data = self.block_file(number)
            self.allocation[number] = struct.unpack_from(f"<{ALLOCATION_MAP_WORDS}I", data, ALLOCATION_MAP_OFFSET) if len(data) >= BLOCK_HEADER_BYTES else ()
        words = self.allocation[number]
        return bool(words and block // 32 < len(words) and words[block // 32] >> (block % 32) & 1)

    def read(self, address, size):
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
        if not sources.is_file(path):
            return b""
        with open(sources.resolve(path), "rb") as handle:
            handle.seek(offset)
            return handle.read(size)

    def where(self, address):
        if not address & 0x80000000:
            return ""
        kind = (address >> 28) & 7
        return f"f_{address & 0x0FFFFFFF:06x}" if kind == 0 else f"data_{(address >> 16) & 0xFF} block {address & 0xFFFF}"


def sniff_type(head):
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


def orphan_files(cache, referenced):
    rows = []
    for path in sorted(cache.folder.glob("f_??????")):
        number = int(path.name[2:], 16)
        if number in referenced or not path.is_file():
            continue
        with open(path, "rb") as handle:
            head = handle.read(32)
        size = path.stat().st_size
        modified = fmt_ts(path.stat().st_mtime * 1000)
        info = {"status": "", "headers": [], "request_time": "", "response_time": ""}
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


def scan_blockfile(folder, progress=None, cancel=None):
    cache = BlockCache(folder)
    rows = []
    referenced = set()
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


def _blockfile_entry(cache, data, offset, number, block):
    fields = ENTRY_STORE.unpack_from(data, offset)
    _, _, _, _, _, state, created, key_length, long_key = fields[:9]
    sizes, addresses = fields[9:13], fields[13:17]
    if state not in ENTRY_STATES or not 0 < key_length < 1 << 16 or not _time(created):
        return None
    if key_length < ENTRY_KEY_BYTES:
        raw_key = data[offset + ENTRY_STORE.size : offset + ENTRY_STORE.size + key_length]
    else:
        raw_key = cache.read(long_key, key_length)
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
    row["external"] = [address & 0x0FFFFFFF for address in addresses if address & 0x80000000 and (address >> 28) & 7 == 0]
    return row


def _read_task(task):
    try:
        return read_simple_entry(*task), task[0]
    except (OSError, struct.error):
        return None, task[0]


def scan(path, progress=None, cancel=None):
    rows, notes, tasks = [], [], []
    for current, _dirs, files in os.walk(path):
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


def script_urls(dumps):
    urls = {}
    for dump in dumps:
        if dump.kind != "serviceworker_db":
            continue
        for record in dump.records:
            match = URL_RE.search(str(record.value or "")) if record.store == "RES" else None
            if match:
                urls[record.key_text.rsplit("|", 1)[-1].strip()] = match.group(0)
    return urls


def apply_script_urls(rows, urls):
    for row in rows:
        if row["cache"].endswith("ScriptCache") and row["key"] in urls:
            row["url"] = urls[row["key"]]
            row["note"] = "URL resolved from the Service Worker database"


def decode_body(raw, encoding):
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


def read_body(row, limit=BODY_LIMIT):
    location = row["body"]
    if location["type"] == "file":
        with open(sources.resolve(location["path"]), "rb") as handle:
            handle.seek(location["start"])
            return handle.read(min(location["size"], limit))
    return BlockCache(location["folder"]).read(location["address"], min(location["size"], limit))


def is_texty(row):
    kind = (row["content_type"] or "").lower()
    return any(item in kind for item in TEXT_TYPES)
