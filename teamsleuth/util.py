import base64
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path

MIN_EPOCH_MS = 631152000000
MAX_EPOCH_MS = 4102444800000
WINDOWS_EPOCH_US = 11644473600 * 1000000
TS_FORMAT = "%Y-%m-%d %H:%M:%S"
HASH_CHUNK = 1 << 20
INLINE_BYTES_LIMIT = 65536
BLOCK_TAGS = frozenset(
    {
        "p",
        "div",
        "li",
        "ul",
        "ol",
        "tr",
        "table",
        "blockquote",
        "pre",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "hr",
    }
)
SKIP_TAGS = frozenset({"script", "style", "head"})
NUMBER_RE = re.compile(r"^\d+(\.\d+)?$")
SCRIPT_RE = re.compile(r"<(script|style)\b.*?</\1>", re.S | re.I)
IMG_RE = re.compile(r"<img\b[^>]*>", re.I)
ALT_RE = re.compile(r"\balt=\"([^\"]*)\"", re.I)
FRACTION_RE = re.compile(r"(\.\d+)")
BLANK_LINES_RE = re.compile(r"\n{3,}")
SPACES_RE = re.compile(r"[ \t\r\f\v]+")
SIZE_UNITS = ("B", "KB", "MB", "GB", "TB")
NO_TIME = ("0", "0.0")
TEMP_PREFIX = "teamsleuth_"
TEMP_OWNER_FILE = ".owner"
STALE_TEMP_SECONDS = 3600
PROCESS_QUERY_LIMITED = 0x1000
STILL_ACTIVE = 259
ACCESS_DENIED = 5


def norm_path(value):
    return os.path.normpath(str(value))


def tail_path(value, parts):
    return norm_path(os.path.join(*Path(value).parts[-parts:]))


def make_temp_dir(prefix):
    folder = tempfile.mkdtemp(prefix=prefix)
    Path(folder, TEMP_OWNER_FILE).write_text(str(os.getpid()), encoding="ascii")
    return folder


def process_running(pid):
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(PROCESS_QUERY_LIMITED, False, pid)
    if not handle:
        return ctypes.get_last_error() == ACCESS_DENIED
    code = wintypes.DWORD()
    alive = kernel.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value == STILL_ACTIVE
    kernel.CloseHandle(handle)
    return bool(alive)


def sweep_temp():
    removed = 0
    for folder in Path(tempfile.gettempdir()).glob(f"{TEMP_PREFIX}*"):
        try:
            owner = folder / TEMP_OWNER_FILE
            if owner.exists():
                pid = int(owner.read_text(encoding="ascii"))
                stale = pid != os.getpid() and not process_running(pid)
            else:
                stale = folder.is_dir() and time.time() - folder.stat().st_mtime > STALE_TEMP_SECONDS
        except (OSError, ValueError):
            continue
        if stale:
            shutil.rmtree(folder, ignore_errors=True)
            removed += not folder.exists()
    return removed


def parse_time(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if not NUMBER_RE.match(text):
            return _parse_iso(text)
        value = float(text)
    if isinstance(value, (int, float)) and MIN_EPOCH_MS <= value <= MAX_EPOCH_MS:
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
    return None


def _parse_iso(text):
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    text = FRACTION_RE.sub(lambda match: match.group(1)[:7].ljust(7, "0"), text, 1)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def fmt_ts(value):
    parsed = parse_time(value)
    if parsed is None:
        return "" if value in (None, "") or (not isinstance(value, bool) and str(value).strip() in NO_TIME) else str(value)
    parsed = parsed.astimezone(timezone.utc)
    text = parsed.strftime(TS_FORMAT)
    return f"{text}{parsed.strftime('.%f')[:4]}" if parsed.microsecond else text


def http_date(value):
    try:
        return parsedate_to_datetime(value) if value else None
    except (TypeError, ValueError):
        return None


def ts_key(value):
    parsed = parse_time(value)
    return parsed.timestamp() if parsed else 0.0


def from_chromium_us(value):
    if not isinstance(value, int) or value <= 0:
        return None
    return parse_time((value - WINDOWS_EPOCH_US) / 1000)


def read_varint(buffer, index):
    shift = result = 0
    while index < len(buffer):
        byte = buffer[index]
        index += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, index
        shift += 7
    return None, index


def parse_protobuf(buffer):
    fields = {}
    index = 0
    while index < len(buffer):
        tag, index = read_varint(buffer, index)
        if not tag:
            break
        number, wire = tag >> 3, tag & 7
        if wire == 0:
            value, index = read_varint(buffer, index)
        elif wire in (1, 5):
            width = 8 if wire == 1 else 4
            value = int.from_bytes(buffer[index : index + width], "little")
            index += width
        elif wire == 2:
            length, index = read_varint(buffer, index)
            if length is None or index + length > len(buffer):
                break
            value = buffer[index : index + length]
            index += length
            try:
                text = value.decode("utf-8")
            except UnicodeDecodeError:
                text = ""
            if text and text.isprintable():
                value = text
        else:
            break
        fields.setdefault(number, []).append(value)
    return fields


def human_size(size):
    size = float(size or 0)
    for unit in SIZE_UNITS:
        if size < 1024 or unit == SIZE_UNITS[-1]:
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024


def sha256_file(path, step=None):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(HASH_CHUNK), b""):
            digest.update(chunk)
            if step:
                step(len(chunk))
    return digest.hexdigest()


def shorten(text, limit=120):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip = 0

    def _newline(self):
        if self.parts and not self.parts[-1].endswith("\n"):
            self.parts.append("\n")

    def handle_starttag(self, tag, attrs):
        if tag in SKIP_TAGS:
            self.skip += 1
        elif tag == "br":
            self.parts.append("\n")
        elif tag in BLOCK_TAGS:
            self._newline()
        elif tag == "img":
            alt = dict(attrs).get("alt")
            if alt:
                self.parts.append(alt)

    def handle_endtag(self, tag):
        if tag in SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
        elif tag in BLOCK_TAGS:
            self._newline()

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def html_to_text(content):
    if not content:
        return ""
    parser = _TextExtractor()
    try:
        parser.feed(str(content))
        parser.close()
    except Exception:
        return str(content)
    text = SPACES_RE.sub(" ", "".join(parser.parts).replace("\xa0", " "))
    text = "\n".join(line.strip() for line in text.split("\n"))
    return BLANK_LINES_RE.sub("\n\n", text).strip()


def _image_text(match):
    alt = ALT_RE.search(match.group(0))
    return alt.group(1) if alt and alt.group(1) else "[image]"


def safe_html(content, images=None):
    return IMG_RE.sub(lambda match: (images(match.group(0)) if images else None) or _image_text(match), SCRIPT_RE.sub("", content or ""))


def xml_value(content, tag):
    match = re.search(rf"<{tag}\b[^>]*>(.*?)</{tag}>", content or "", re.S | re.I)
    return html_to_text(match.group(1)) if match else ""


def xml_values(content, tag):
    return [
        html_to_text(item)
        for item in re.findall(rf"<{tag}\b[^>]*>(.*?)</{tag}>", content or "", re.S | re.I)
    ]


def xml_attr(content, tag, attr):
    match = re.search(rf"<{tag}\b[^>]*\b{attr}=\"([^\"]*)\"", content or "", re.I)
    return match.group(1) if match else ""


def json_default(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        if len(value) > INLINE_BYTES_LIMIT:
            return f"<{len(value)} bytes sha256={hashlib.sha256(value).hexdigest()}>"
        return f"base64:{base64.b64encode(bytes(value)).decode('ascii')}"
    if isinstance(value, (set, frozenset)):
        return sorted(value, key=str)
    return str(value)


def dumps(value, indent=2):
    return json.dumps(value, indent=indent, ensure_ascii=False, default=json_default)


def loads_loose(text):
    if not isinstance(text, str) or text.strip()[:1] not in ("{", "["):
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None
