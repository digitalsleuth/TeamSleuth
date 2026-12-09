"""Decodes what Safari (WebKit) stores: IndexedDB keys and values, the origin file of each site folder, and Local Storage values."""

from __future__ import annotations

import plistlib
import struct
from typing import Any

from dfindexeddb.indexeddb import types as idb_types

from teamsleuth import idb
from teamsleuth.aliases import Row
from teamsleuth.gecko import CIRCULAR, DEPTH_LIMIT, EXPANDED_LIMIT, _date

KEY_VERSION = 0x00
LEGACY_KEY_START = b"bplist"
KEY_MIN, KEY_NUMBER, KEY_DATE, KEY_STRING, KEY_BINARY, KEY_ARRAY, KEY_MAX = 0x00, 0x20, 0x40, 0x60, 0x80, 0xA0, 0xFF
LEGACY_KEY_TYPES = {-1: "max", 0: "invalid", 1: "array", 2: "binary", 3: "string", 4: "date", 5: "number", 6: "min"}
KEY_PATH_TYPES = {0: "null", 1: "string", 2: "array"}

CURRENT_MAJOR = 16
TERMINATOR = 0xFFFFFFFF
STRING_POOL = 0xFFFFFFFE
NON_INDEX_PROPERTIES = 0xFFFFFFFD
IMAGE_DATA_POOL = 0xFFFFFFFE
STRING_8BIT = 0x80000000
AUTO_LENGTH = (1 << 64) - 1
BYTE_POOL_LIMIT = 0xFF
SHORT_POOL_LIMIT = 0xFFFF

(ARRAY, OBJECT, UNDEFINED, NULL, INT, ZERO, ONE, FALSE, TRUE, DOUBLE, DATE, FILE, FILE_LIST, IMAGE_DATA, BLOB, STRING, EMPTY_STRING, REGEXP, OBJECT_REFERENCE) = range(1, 20)
ARRAY_BUFFER, ARRAY_BUFFER_VIEW = 21, 22
TRUE_OBJECT, FALSE_OBJECT, STRING_OBJECT, EMPTY_STRING_OBJECT, NUMBER_OBJECT, SET_OBJECT, MAP_OBJECT, NON_MAP_PROPERTIES, NON_SET_PROPERTIES, CRYPTO_KEY = range(24, 34)
DOM_POINT_READ_ONLY, DOM_POINT, DOM_RECT_READ_ONLY, DOM_RECT, DOM_MATRIX_READ_ONLY, DOM_MATRIX, DOM_QUAD = range(36, 43)
BIGINT, BIGINT_OBJECT = 47, 48
DOM_EXCEPTION = 51
RESIZABLE_ARRAY_BUFFER = 54
ERROR_INSTANCE = 55
FILE_SYSTEM_HANDLE = 68
QUOTA_EXCEEDED_ERROR = 69
GEOMETRY = {
    DOM_POINT_READ_ONLY: ("DOMPointReadOnly", ("x", "y", "z", "w")),
    DOM_POINT: ("DOMPoint", ("x", "y", "z", "w")),
    DOM_RECT_READ_ONLY: ("DOMRectReadOnly", ("x", "y", "width", "height")),
    DOM_RECT: ("DOMRect", ("x", "y", "width", "height")),
}
POOLED = frozenset({ARRAY, OBJECT, MAP_OBJECT, SET_OBJECT, ARRAY_BUFFER, ARRAY_BUFFER_VIEW, RESIZABLE_ARRAY_BUFFER, TRUE_OBJECT, FALSE_OBJECT, NUMBER_OBJECT, STRING_OBJECT, EMPTY_STRING_OBJECT, BIGINT_OBJECT})
ELEMENT_SIZES = (1, 1, 1, 1, 2, 2, 4, 4, 4, 8, 8, 8, 2)
ERROR_NAMES = ("Error", "EvalError", "RangeError", "ReferenceError", "SyntaxError", "TypeError", "URIError")
COLOR_SPACES = ("srgb", "display-p3", "srgb-linear", "display-p3-linear")
HANDLE_KINDS = ("file", "directory")
UUID_BYTES = 16


def _utf16(data: bytes) -> str:
    """Read UTF-16 text as WebKit writes it (little-endian, no byte order mark)."""
    return data.decode("utf-16-le", "replace")


class _Reader:
    def __init__(self, data: bytes) -> None:
        """Set up reading bytes from the start."""
        self.data = data
        self.position = 0

    def take(self, count: int) -> bytes:
        """Read some bytes."""
        found = self.data[self.position : self.position + count]
        if len(found) < count:
            raise ValueError("the data is cut short")
        self.position += count
        return found

    def number(self, size: int, signed: bool = False) -> int:
        """Read a little-endian whole number."""
        return int.from_bytes(self.take(size), "little", signed=signed)

    def double(self) -> float:
        """Read a little-endian double."""
        return struct.unpack("<d", self.take(8))[0]


class _Key(_Reader):
    def value(self, depth: int = 0) -> Any:
        """Read one key."""
        if depth > DEPTH_LIMIT:
            raise ValueError("the key is nested too deeply")
        kind = self.number(1)
        if kind == KEY_NUMBER:
            return self.double()
        if kind == KEY_DATE:
            return _date(self.double())
        if kind == KEY_STRING:
            return _utf16(self.take(self.number(4) * 2))
        if kind == KEY_BINARY:
            return self.take(self.number(8))
        if kind == KEY_ARRAY:
            count = self.number(8)
            if count > len(self.data) - self.position:
                raise ValueError("a key array claims more items than there are bytes")
            return [self.value(depth + 1) for _ in range(count)]
        if kind in (KEY_MIN, KEY_MAX):
            return {"__class__": "IDBKey", "type": "min" if kind == KEY_MIN else "max"}
        raise ValueError(f"unknown key type 0x{kind:02X}")


def _legacy_key(item: Any, depth: int = 0) -> Any:
    """Read a key from the property list form older Safari versions wrote."""
    if depth > DEPTH_LIMIT or not isinstance(item, dict):
        raise ValueError("a legacy key is not a dictionary")
    if item.get("null"):
        return None
    kind = LEGACY_KEY_TYPES.get(int(item.get("type", 0)), "")
    if kind == "array":
        return [_legacy_key(part, depth + 1) for part in item.get("array", [])]
    if kind == "binary":
        return bytes(item.get("binary", b"")) if item.get("hasBinary") else b""
    if kind == "string":
        return item.get("string", "")
    if kind in ("date", "number"):
        number = float(item.get("number", 0.0))
        return _date(number) if kind == "date" else number
    if kind in ("min", "max"):
        return {"__class__": "IDBKey", "type": kind}
    raise ValueError(f"a legacy key of an unknown type ({item.get('type')})")


def decode_key(raw: bytes) -> Any:
    """Decode a key as stored in a Safari IndexedDB database."""
    raw = bytes(raw)
    if not raw:
        raise ValueError("the key is empty")
    if raw.startswith(LEGACY_KEY_START):
        return idb.to_plain(_legacy_key(plistlib.loads(raw)))
    if raw[0] != KEY_VERSION:
        raise ValueError(f"unknown key version 0x{raw[0]:02X}")
    reader = _Key(raw)
    reader.position = 1
    value = reader.value()
    if reader.position != len(raw):
        raise ValueError("bytes are left over after the key")
    return idb.to_plain(value)


def decode_key_path(raw: bytes) -> Any:
    """Decode an object store's or index's key path (a property list)."""
    found = plistlib.loads(bytes(raw))
    kind = KEY_PATH_TYPES.get(found.get("type"), "")
    if kind == "string":
        return found.get("string", "")
    if kind == "array":
        return [part.get("string", "") for part in found.get("array", [])]
    return None


class _Clone(_Reader):
    def __init__(self, data: bytes, major: int, array_ends_twice: bool) -> None:
        """Set up reading a value written in a given version of the format."""
        super().__init__(data)
        self.major = major
        self.array_ends_twice = array_ends_twice
        self.strings: list[str] = []
        self.objects: list[Any] = []
        self.images: list[Row] = []
        self.open: list[Any] = []
        self.sizes: dict[int, int] = {}
        self.expanded = 0
        self.blobs: list[str] = []

    def pool_index(self, pool: list[Any]) -> int:
        """Read an index into a pool, as wide as the pool's size needs."""
        return self.number(1 if len(pool) <= BYTE_POOL_LIMIT else 2 if len(pool) <= SHORT_POOL_LIMIT else 4)

    def string(self) -> str | None:
        """Read string data, giving None at a terminator."""
        length = self.number(4)
        if length == TERMINATOR:
            return None
        if length == STRING_POOL:
            index = self.pool_index(self.strings)
            if index >= len(self.strings):
                raise ValueError("a string reference points at no string")
            return self.strings[index]
        size = length & ~STRING_8BIT
        found = self.take(size).decode("latin-1") if length & STRING_8BIT else _utf16(self.take(size * 2))
        self.strings.append(found)
        return found

    def required_string(self) -> str:
        """Read string data that must be there."""
        found = self.string()
        if found is None:
            raise ValueError("text was expected and the end of a list is there")
        return found

    def flag(self) -> bool:
        """Read a true-or-false value, one byte from version 14 and four before."""
        number = self.number(1 if self.major >= 14 else 4, signed=True)
        if number not in (0, 1):
            raise ValueError(f"a true-or-false value is {number}")
        return bool(number)

    def nullable_string(self) -> str | None:
        """Read string data that may be missing."""
        return None if self.flag() else self.required_string()

    def length(self) -> int:
        """Read a buffer length, 64-bit from version 10 and 32-bit before."""
        return self.number(8 if self.major >= 10 else 4)

    def pooled(self, item: Any) -> Any:
        """Remember an object so that later references can point to it."""
        self.objects.append(item)
        return item

    def opened(self, item: Any) -> Any:
        """Remember an object that is still being filled."""
        self.open.append(item)
        return self.pooled(item)

    def big_int(self) -> int:
        """Read a BigInt."""
        negative = self.number(1)
        count = self.number(4)
        if count * 8 > len(self.data) - self.position:
            raise ValueError("a BigInt claims more digits than there are bytes")
        found = int.from_bytes(self.take(count * 8), "little")
        return -found if negative else found

    def referred(self) -> Any:
        """Give the object a back reference points to."""
        index = self.pool_index(self.objects)
        if index >= len(self.objects):
            raise ValueError("a reference points at no object")
        found = self.objects[index]
        if any(item is found for item in self.open):
            return CIRCULAR
        self.expanded += self.sizes.get(id(found), 1)
        if self.expanded > EXPANDED_LIMIT:
            raise ValueError("the value repeats its own parts too often to show")
        return found

    def view(self, depth: int) -> bytes:
        """Read a typed array or data view, giving the bytes it shows."""
        kind = self.number(1)
        if kind >= len(ELEMENT_SIZES):
            raise ValueError(f"unknown typed array type {kind}")
        offset, size = self.length(), self.length()
        buffer = self.value(depth + 1)
        if not isinstance(buffer, bytes):
            raise ValueError("a view of bytes has no bytes behind it")
        end = len(buffer) if size == AUTO_LENGTH else offset + size
        if not offset <= end <= len(buffer) or (size != AUTO_LENGTH and size % ELEMENT_SIZES[kind]):
            raise ValueError("a view of bytes does not fit its buffer")
        return self.pooled(buffer[offset:end])

    def file(self) -> Row:
        """Read a stored file's details (its contents are kept apart)."""
        path, url, kind, name = (self.required_string() for _ in range(4))
        found: Row = {"__class__": "File", "path": path, "url": url, "type": kind, "name": name}
        if self.major > 6:
            modified = self.double()
            if modified >= 0:
                found["lastModified"] = _date(modified)
        self.blobs.append(url)
        return found

    def image(self) -> Row:
        """Read stored image data."""
        width = self.number(4)
        if width == IMAGE_DATA_POOL:
            index = self.pool_index(self.images)
            if index >= len(self.images):
                raise ValueError("an image reference points at no image")
            return self.images[index]
        height, size = self.number(4), self.number(4)
        pixels = self.take(size)
        space = self.number(1) if self.major > 7 else 0
        if size and size != width * height * 4:
            raise ValueError("the pixels of an image do not fill it")
        found: Row = {"__class__": "ImageData", "width": width, "height": height, "color_space": COLOR_SPACES[space] if space < len(COLOR_SPACES) else space, "pixels": pixels}
        self.images.append(found)
        return found

    def exception(self, tag: int) -> Row:
        """Read a stored DOM exception."""
        found: Row = {"__class__": "QuotaExceededError" if tag == QUOTA_EXCEEDED_ERROR else "DOMException", "message": self.required_string(), "name": self.required_string()}
        if self.major >= 16:
            found.update(line=self.number(4), column=self.number(4), source=self.nullable_string(), stack=self.nullable_string())
        if tag == QUOTA_EXCEEDED_ERROR:
            found.update(quota=self.double(), requested=self.double())
        return found

    def error(self) -> Row:
        """Read a stored JavaScript error."""
        number = self.number(1)
        if number >= len(ERROR_NAMES):
            raise ValueError(f"an error of an unknown type ({number})")
        found: Row = {"__class__": "Error", "name": ERROR_NAMES[number], "message": self.nullable_string(), "line": self.number(4), "column": self.number(4)}
        found.update(source=self.nullable_string(), stack=self.nullable_string(), cause=self.nullable_string())
        return found

    def matrix(self, tag: int) -> Row:
        """Read a stored matrix."""
        flat = self.number(1)
        if flat > 1:
            raise ValueError("a matrix says neither two dimensions nor three")
        name = f"DOMMatrix{'ReadOnly' if tag == DOM_MATRIX_READ_ONLY else ''}"
        return {"__class__": name, "is2D": bool(flat), "values": [self.double() for _ in range(6 if flat else 16)]}

    def handle(self) -> Row:
        """Read a stored file system handle."""
        kind = self.number(1)
        if kind >= len(HANDLE_KINDS):
            raise ValueError(f"a file system handle of an unknown kind ({kind})")
        name = self.required_string()
        return {"__class__": "FileSystemHandle", "kind": HANDLE_KINDS[kind], "name": name, "identifier": self.take(UUID_BYTES).hex(), "origin": self.required_string()}

    def terminal(self, tag: int, depth: int) -> Any:
        """Read a value that holds no other values (or a reference to one)."""
        simple = {UNDEFINED: idb_types.Undefined, NULL: lambda: None, ZERO: lambda: 0, ONE: lambda: 1, FALSE: lambda: False, TRUE: lambda: True, EMPTY_STRING: lambda: ""}
        if tag in simple:
            return simple[tag]()
        if tag == INT:
            return self.number(4, signed=True)
        if tag == DOUBLE:
            return self.double()
        if tag == STRING:
            return self.required_string()
        if tag == DATE:
            return _date(self.double())
        if tag == REGEXP:
            return idb_types.RegExp(pattern=self.required_string(), flags=self.required_string())
        if tag == BIGINT:
            return self.big_int()
        if tag in (TRUE_OBJECT, FALSE_OBJECT, EMPTY_STRING_OBJECT):
            return self.pooled(tag == TRUE_OBJECT if tag != EMPTY_STRING_OBJECT else "")
        if tag == NUMBER_OBJECT:
            return self.pooled(self.double())
        if tag == STRING_OBJECT:
            return self.pooled(self.required_string())
        if tag == BIGINT_OBJECT:
            return self.pooled(self.big_int())
        if tag == ARRAY_BUFFER:
            return self.pooled(self.take(self.length()))
        if tag == RESIZABLE_ARRAY_BUFFER:
            size = self.number(8)
            self.number(8)
            return self.pooled(self.take(size))
        if tag == ARRAY_BUFFER_VIEW:
            return self.view(depth)
        if tag == OBJECT_REFERENCE:
            return self.referred()
        if tag == ERROR_INSTANCE:
            return self.error()
        if tag == FILE:
            return self.file()
        if tag == FILE_LIST:
            return [self.file() for _ in range(self.number(4))]
        if tag == BLOB:
            url, kind, size = self.required_string(), self.required_string(), self.number(8)
            found: Row = {"__class__": "Blob", "url": url, "type": kind, "size": size}
            if self.major >= 11:
                found["memory_cost"] = self.number(8)
            self.blobs.append(url)
            return found
        if tag == IMAGE_DATA:
            return self.image()
        if tag in (DOM_EXCEPTION, QUOTA_EXCEEDED_ERROR):
            return self.exception(tag)
        if tag == CRYPTO_KEY:
            return {"__class__": "CryptoKey", "wrapped_key": self.take(self.number(4)), "note": "the key is wrapped with the device's own key and cannot be read here"}
        if tag in GEOMETRY:
            name, parts = GEOMETRY[tag]
            return {"__class__": name, **{part: self.double() for part in parts}}
        if tag in (DOM_MATRIX, DOM_MATRIX_READ_ONLY):
            return self.matrix(tag)
        if tag == DOM_QUAD:
            return {"__class__": "DOMQuad", **{corner: {"__class__": "DOMPoint", **{part: self.double() for part in GEOMETRY[DOM_POINT][1]}} for corner in ("p1", "p2", "p3", "p4")}}
        if tag == FILE_SYSTEM_HANDLE:
            return self.handle()
        raise ValueError(f"unsupported value type {tag}")

    def named(self, item: Any, depth: int) -> None:
        """Read name and value pairs into an object until a terminator."""
        while (name := self.string()) is not None:
            target = item.properties if isinstance(item, idb_types.JSArray) else item
            target[name] = self.value(depth + 1)

    def array(self, depth: int) -> idb_types.JSArray:
        """Read an array: its indexed items, then any named properties."""
        count = self.number(4)
        if count > idb.SPARSE_ARRAY_LIMIT:
            raise ValueError(f"an array claims {count:,} items")
        item = self.opened(idb_types.JSArray(values=[idb_types.Undefined()] * count))
        while True:
            index = self.number(4)
            if index == TERMINATOR:
                if not self.array_ends_twice:
                    return item
                index = self.number(4)
                if index == TERMINATOR:
                    return item
            if index == NON_INDEX_PROPERTIES:
                self.named(item, depth)
                return item
            value = self.value(depth + 1)
            if index < count:
                item.values[index] = value
            else:
                item.properties[str(index)] = value

    def collection(self, tag: int, depth: int) -> Any:
        """Read a Map or a Set, then any named properties."""
        item = self.opened({} if tag == MAP_OBJECT else idb_types.JSSet(values=[]))
        end = NON_MAP_PROPERTIES if tag == MAP_OBJECT else NON_SET_PROPERTIES
        while self.data[self.position : self.position + 1] != bytes((end,)):
            first = self.value(depth + 1)
            if tag == SET_OBJECT:
                item.values.append(first)
                continue
            name = first if isinstance(first, str) else repr(idb.to_plain(first))
            item[name] = self.value(depth + 1)
        self.position += 1
        self.named({} if tag == SET_OBJECT else item, depth)
        return item

    def value(self, depth: int = 0) -> Any:
        """Read one value."""
        if depth > DEPTH_LIMIT:
            raise ValueError("the value is nested too deeply")
        tag = self.number(1)
        if tag not in (ARRAY, OBJECT, MAP_OBJECT, SET_OBJECT):
            return self.terminal(tag, depth)
        start = len(self.objects)
        if tag == ARRAY:
            found = self.array(depth)
        elif tag == OBJECT:
            found = self.opened({})
            self.named(found, depth)
        else:
            found = self.collection(tag, depth)
        self.open.pop()
        self.sizes[id(found)] = 1 + len(self.objects) - start
        return found

    def read(self) -> Any:
        """Read the whole value."""
        found = self.value()
        if self.position != len(self.data):
            raise ValueError("bytes are left over after the value")
        return found


def value_version(data: bytes) -> tuple[int, int]:
    """Give the major and minor format version a stored value says it uses."""
    if len(data) < 4:
        raise ValueError("the value is too short to hold its version")
    version = int.from_bytes(data[:4], "little")
    return version & 0x00FFFFFF, version >> 24


def decode_value(data: bytes) -> tuple[Any, list[str]]:
    """Decode a value as stored in a Safari IndexedDB database, giving it with the blob URLs it refers to."""
    data = bytes(data)
    major, minor = value_version(data)
    if major > CURRENT_MAJOR or (minor and not (major == 12 and minor == 1)):
        raise ValueError(f"an unknown value format version ({major}.{minor})")
    tries = [major >= 15 or (major, minor) == (12, 1)]
    if (major, minor) in ((14, 0), (12, 0)):
        tries.append(True)
    problem = ValueError("the value could not be read")
    for twice in tries:
        reader = _Clone(data[4:], major, twice)
        try:
            return idb.to_plain(reader.read()), reader.blobs
        except (ValueError, IndexError, struct.error) as error:
            problem = error if isinstance(error, ValueError) else ValueError(str(error))
    raise problem


def _origin_part(reader: _Reader) -> str | None:
    """Read one string of an origin file, giving None for a missing one."""
    length = reader.number(4)
    if length == TERMINATOR:
        return None
    return reader.take(length).decode("latin-1") if reader.number(1) else _utf16(reader.take(length * 2))


def _origin(reader: _Reader) -> str:
    """Read one origin (protocol, host and optional port) as text."""
    protocol, host = _origin_part(reader), _origin_part(reader)
    port = reader.number(2) if reader.number(1) else None
    if protocol is None or host is None:
        raise ValueError("the origin file names no site")
    return f"{protocol}://{host}{'' if port is None else f':{port}'}"


def read_origin(data: bytes) -> tuple[str, str]:
    """Read a site folder's origin file, giving the top-level site and the site that stored the data."""
    reader = _Reader(bytes(data))
    found = _origin(reader), _origin(reader)
    if reader.position != len(reader.data):
        raise ValueError("bytes are left over after the origins")
    return found


class Persisted(_Reader):
    def string(self) -> str | None:
        """Read a string in WTF's persistence encoding, giving None for the null string."""
        return _origin_part(self)

    def flag(self) -> bool:
        """Read a true or false value."""
        return bool(self.number(1))

    def strings(self) -> list[str | None]:
        """Read a list of strings."""
        return [self.string() for _ in range(self.count())]

    def count(self) -> int:
        """Read the length of a list, refusing one the rest of the data could not hold."""
        found = self.number(8)
        if found > len(self.data) - self.position:
            raise ValueError("a list is longer than the data")
        return found

    def pairs(self) -> list[tuple[str, str]]:
        """Read a list of name and value pairs, such as the headers of a request."""
        return [(self.string() or "", self.string() or "") for _ in range(self.count())]


def local_storage_value(data: bytes | str) -> str:
    """Read a Local Storage value (UTF-16 without a byte order mark)."""
    return data if isinstance(data, str) else _utf16(bytes(data))
