"""Small shared helpers: paths, times, HTML to text, JSON and temporary folders."""

import base64
import hashlib
import json
import ntpath
import os
import posixpath
import re
import shutil
import tempfile
import time
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from typing import Any, Callable, Iterator

MIN_EPOCH_MS = 631152000000
MAX_EPOCH_MS = 4102444800000
WINDOWS_EPOCH_US = 11644473600 * 1000000
TS_FORMAT = "%Y-%m-%d %H:%M:%S"
LONG_PATH = 248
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
FORWARD_OPEN = "[Forwarded message from {}]"
FORWARD_CLOSE = "[End of forwarded message]"
QUOTE_OPEN = "[Quoted message]"
QUOTE_CLOSE = "[End of quote]"
FORWARD_BLOCK_RE = re.compile(r"<blockquote\b[^>]*\bitemtype\s*=\s*[\"'][^\"'>]*/Forward[\"'][^>]*>", re.I)
NUMBER_RE = re.compile(r"^\d+(\.\d+)?$")
DRIVE_RE = re.compile(r"^[A-Za-z]:$")
WINDOWS_PATH_RE = re.compile(r"^(?:[A-Za-z]:(?:[\\/]|$)|\\\\)")
ON_WINDOWS = os.name == "nt"
SCRIPT_RE = re.compile(r"<(script|style)\b.*?</\1>", re.S | re.I)
IMG_RE = re.compile(r"<img\b[^>]*>", re.I)
ALT_RE = re.compile(r"\balt=\"([^\"]*)\"", re.I)
FRACTION_RE = re.compile(r"(\.\d+)")
BLANK_LINES_RE = re.compile(r"\n{3,}")
SPACES_RE = re.compile(r"[ \t\r\f\v]+")
SIZE_UNITS = ("B", "KB", "MB", "GB", "TB")
PLAIN_QUOTES = (("‘", "'"), ("’", "'"), ("ʼ", "'"), ("“", '"'), ("”", '"'))
NO_TIME = ("0", "0.0", "-1", "-1.0")
TEMP_PREFIX = "teamsleuth_"
TEMP_OWNER_FILE = ".owner"
STALE_TEMP_SECONDS = 3600
PROCESS_QUERY_LIMITED = 0x1000
STILL_ACTIVE = 259
ACCESS_DENIED = 5


def norm_path(value: str | PurePath) -> str:
    """Return the path normalised by the rules of the kind of path it is: a Windows path with backslashes, any other as written."""
    text = str(value)
    return ntpath.normpath(text) if is_windows_path(text) else posixpath.normpath(text)


def long_path(value: str | Path) -> str:
    """Return the path in the form that Windows accepts when it is very long."""
    text = str(value)
    if os.name != "nt" or len(text) < LONG_PATH or text.startswith("\\\\?\\"):
        return text
    return _extended(text)


def _extended(text: str) -> str:
    """Give a Windows path in the form that has no length limit."""
    if text.startswith("\\\\?\\"):
        return text
    text = os.path.abspath(text)
    return f"\\\\?\\UNC\\{text[2:]}" if text.startswith("\\\\") else f"\\\\?\\{text}"


def walk(folder: str | Path, onerror: Callable[[OSError], None] | None = None) -> Iterator[tuple[str, list[str], list[str]]]:
    """Walk a folder as os.walk does, also reaching what lies past the Windows path length limit."""
    start = str(folder)
    if os.name != "nt":
        yield from os.walk(start, onerror=onerror)
        return
    full = _extended(start)

    def report(error: OSError) -> None:
        """Pass an error on with the path in its usual form."""
        error.filename = start + error.filename[len(full):]
        if onerror:
            onerror(error)

    for current, dirs, files in os.walk(full, onerror=report):
        yield start + current[len(full):], dirs, files


def full_folder(value: str | Path) -> str:
    """Return a folder path, giving a bare drive letter its backslash."""
    text = str(value)
    return norm_path(f"{text}{os.sep}" if DRIVE_RE.match(text) else text)


def is_windows_path(value: str | PurePath) -> bool:
    """Tell whether a path is read as a Windows path: when it starts with a drive letter or a \\\\server share, and on Windows also when it does not start with a single slash, as a Linux or Mac path does."""
    text = str(value)
    return bool(WINDOWS_PATH_RE.match(text)) or (ON_WINDOWS and (not text.startswith("/") or text.startswith("//")))


def path_of(value: str | PurePath) -> PurePath:
    """Give a path to take apart, read as the kind of path it is written as, so a case made on another system still splits into its parts."""
    return PureWindowsPath(str(value)) if is_windows_path(value) else PurePosixPath(str(value))


def path_key(value: str | PurePath) -> str:
    """Give a path in the one form it is compared by, the same on every system: a Windows path in lower case with backslashes."""
    text = str(value)
    return ntpath.normcase(ntpath.normpath(text)) if is_windows_path(text) else posixpath.normpath(text)


def tail_path(value: str | PurePath, parts: int) -> str:
    """Return the last few parts of a path."""
    path = path_of(value)
    return str(type(path)(*path.parts[-parts:]))


def make_temp_dir(prefix: str) -> str:
    """Make a temporary folder that records which process owns it."""
    folder = tempfile.mkdtemp(prefix=prefix)
    Path(folder, TEMP_OWNER_FILE).write_text(str(os.getpid()), encoding="ascii")
    return folder


def process_running(pid: int) -> bool:
    """Tell whether a process with this ID is still running."""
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


def sweep_temp() -> int:
    """Remove temporary folders left by processes that are gone; return how many."""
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


def parse_time(value: Any) -> datetime | None:
    """Read a time from a date text, an epoch in milliseconds or a datetime; None if it is none of these."""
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


def _parse_iso(text: str) -> datetime | None:
    """Read an ISO 8601 date text as UTC when it names no zone."""
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    text = FRACTION_RE.sub(lambda match: match.group(1)[:7].ljust(7, "0"), text, 1)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def fmt_ts(value: Any) -> str:
    """Format a time as UTC text, or give the value back as text when it is not a time."""
    parsed = parse_time(value)
    if parsed is None:
        return "" if value in (None, "") or (not isinstance(value, bool) and str(value).strip() in NO_TIME) else str(value)
    parsed = parsed.astimezone(timezone.utc)
    text = parsed.strftime(TS_FORMAT)
    return f"{text}{parsed.strftime('.%f')[:4]}" if parsed.microsecond else text


def http_date(value: str | None) -> datetime | None:
    """Read an HTTP date header; None if it cannot be read."""
    try:
        return parsedate_to_datetime(value) if value else None
    except (TypeError, ValueError):
        return None


def utf16_units(text: str) -> str:
    """Split text into its UTF-16 units, one character per unit."""
    return "".join(map(chr, memoryview(text.encode("utf-16-le", "surrogatepass")).cast("H")))


def from_units(text: str) -> str:
    """Join UTF-16 units back into text that can be encoded."""
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "surrogatepass").encode("utf-8", "backslashreplace").decode("utf-8")


def ts_key(value: Any) -> float:
    """Return a time as a sort key in seconds; 0 when it is not a time."""
    parsed = parse_time(value)
    return parsed.timestamp() if parsed else 0.0


def from_chromium_us(value: Any) -> datetime | None:
    """Read a Chromium time (microseconds since 1601) as a datetime."""
    if not isinstance(value, int) or value <= 0:
        return None
    return parse_time((value - WINDOWS_EPOCH_US) / 1000)


def read_varint(buffer: bytes, index: int) -> tuple[int | None, int]:
    """Read a variable-length integer; return it and the next position."""
    shift = result = 0
    while index < len(buffer):
        byte = buffer[index]
        index += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, index
        shift += 7
    return None, index


def parse_protobuf(buffer: bytes) -> dict[int, list[Any]]:
    """Read the fields of a protobuf message without a schema, by field number."""
    fields: dict[int, list[Any]] = {}
    index = 0
    value: Any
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


def human_size(size: float | None) -> str:
    """Format a byte count with a unit."""
    size = float(size or 0)
    for unit in SIZE_UNITS[:-1]:
        if size < 1024:
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} {SIZE_UNITS[-1]}"


def clean_name(name: str | None) -> str:
    """Drop the part of a name after its @."""
    return (name or "").split("@", 1)[0].strip() or (name or "")


def plain_text(text: str) -> str:
    """Replace curly quotes with plain ones and squeeze the spaces."""
    for mark, plain in PLAIN_QUOTES:
        text = text.replace(mark, plain)
    return " ".join(text.split())


def shorten(text: Any, limit: int = 120) -> str:
    """Squeeze the spaces and cut the text to a limit with an ellipsis."""
    text = " ".join(str(text).split())
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


class _TextExtractor(HTMLParser):
    def __init__(self, forwarded: str | None = None) -> None:
        """Start with no text, no skipped section and no open quote."""
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0
        self.forwarded = forwarded
        self.quotes: list[str] = []
        self.quoted_name = False

    def _newline(self) -> None:
        """Start a new line unless one has just started."""
        if self.parts and not self.parts[-1].endswith("\n"):
            self.parts.append("\n")

    def _open_quote(self, kind: str) -> None:
        """Mark the start of a forwarded or quoted message."""
        opening, closing = {"forward": (FORWARD_OPEN.format(self.forwarded), FORWARD_CLOSE), "reply": (QUOTE_OPEN, QUOTE_CLOSE)}.get(kind, ("", ""))
        if opening:
            self.parts.append(f"{opening}\n")
        self.quotes.append(closing)

    def _close_quote(self) -> None:
        """Mark the end of the innermost quote."""
        closing = self.quotes.pop()
        if closing:
            self._newline()
            self.parts.append(f"{closing}\n")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Handle an opening tag."""
        if tag in SKIP_TAGS:
            self.skip += 1
        elif tag == "br":
            self.parts.append("\n")
        elif tag in BLOCK_TAGS:
            self._newline()
            if tag == "blockquote" and self.forwarded is not None:
                self._open_quote((dict(attrs).get("itemtype") or "").rsplit("/", 1)[-1].lower())
        elif tag == "img":
            alt = dict(attrs).get("alt")
            if alt:
                self.parts.append(alt)
        elif tag == "strong" and ("itemprop", "mri") in attrs:
            self.quoted_name = QUOTE_CLOSE in self.quotes

    def handle_endtag(self, tag: str) -> None:
        """Handle a closing tag."""
        if tag in SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
        elif tag in BLOCK_TAGS:
            self._newline()
            if tag == "blockquote" and self.quotes:
                self._close_quote()
        elif tag == "strong" and self.quoted_name:
            self.quoted_name = False
            self.parts.append(":")
            self._newline()

    def handle_data(self, data: str) -> None:
        """Keep text that is not inside a skipped section."""
        if not self.skip:
            self.parts.append(data)


def html_to_text(content: Any, forwarded: str | None = None) -> str:
    """Turn HTML into plain text, marking quoted and forwarded messages."""
    if not content:
        return ""
    parser = _TextExtractor(forwarded)
    try:
        parser.feed(str(content))
        parser.close()
        while parser.quotes:
            parser._close_quote()
    except Exception:
        return str(content)
    text = SPACES_RE.sub(" ", "".join(parser.parts).replace("\xa0", " "))
    text = "\n".join(line.strip() for line in text.split("\n"))
    return BLANK_LINES_RE.sub("\n\n", text).strip()


def _image_text(match: re.Match[str]) -> str:
    """Give the alt text of an image tag, or [image]."""
    alt = ALT_RE.search(match.group(0))
    return alt.group(1) if alt and alt.group(1) else "[image]"


def safe_html(content: str | None, images: Callable[[str], str | None] | None = None) -> str:
    """Remove scripts and styles and replace images with a given text or their alt text."""
    return IMG_RE.sub(lambda match: (images(match.group(0)) if images else None) or _image_text(match), SCRIPT_RE.sub("", content or ""))


def xml_value(content: str | None, tag: str) -> str:
    """Give the text inside the first element with this tag."""
    match = re.search(rf"<{tag}\b[^>]*>(.*?)</{tag}>", content or "", re.S | re.I)
    return html_to_text(match.group(1)) if match else ""


def xml_values(content: str | None, tag: str) -> list[str]:
    """Give the text inside every element with this tag."""
    return [
        html_to_text(item)
        for item in re.findall(rf"<{tag}\b[^>]*>(.*?)</{tag}>", content or "", re.S | re.I)
    ]


def xml_attr(content: str | None, tag: str, attr: str) -> str:
    """Give an attribute of the first element with this tag."""
    match = re.search(rf"<{tag}\b[^>]*\b{attr}=\"([^\"]*)\"", content or "", re.I)
    return match.group(1) if match else ""


def json_default(value: Any) -> Any:
    """Make dates, bytes and sets writable as JSON."""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        if len(value) > INLINE_BYTES_LIMIT:
            return f"<{len(value)} bytes sha256={hashlib.sha256(value).hexdigest()}>"
        return f"base64:{base64.b64encode(bytes(value)).decode('ascii')}"
    if isinstance(value, (set, frozenset)):
        return sorted(value, key=str)
    return str(value)


def dumps(value: Any, indent: int | None = 2) -> str:
    """Write a value as indented JSON."""
    return json.dumps(value, indent=indent, ensure_ascii=False, default=json_default)


def loads_loose(text: Any) -> Any:
    """Read JSON from text that looks like an object or list; None if it is not."""
    if not isinstance(text, str) or text.strip()[:1] not in ("{", "["):
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


MAC_GROUP_SUFFIX = ".com.microsoft.teams"
TEAMS_HOSTS = ("teams.microsoft.com", "teams.live.com", "teams.cloud.microsoft", "teams.microsoft.us", "teams.microsoftonline.cn")


def teams_site(host: str) -> bool:
    """Tell whether a host name is a Teams web address."""
    return any(host == known or host.endswith(f".{known}") for known in TEAMS_HOSTS)
