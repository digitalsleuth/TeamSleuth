"""Decodes what Firefox stores in IndexedDB: its key encoding, and values written in the structured clone format (Snappy framing included)."""

from __future__ import annotations

import json
import struct
from datetime import datetime, timedelta, timezone
from typing import Any

import snappy
from dfindexeddb.indexeddb import types as idb_types

from teamsleuth import browserobjects, checked, idb
from teamsleuth.aliases import Row

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
DEPTH_LIMIT = 64
EXPANDED_LIMIT = 5_000_000
CIRCULAR = "[circular reference]"

KEY_FLOAT, KEY_DATE, KEY_TEXT, KEY_BINARY, KEY_ARRAY = 0x10, 0x20, 0x30, 0x40, 0x50
KEY_ARRAY_LEVELS = 3
KEY_TWO_BYTE_OFFSET = 0x7F
KEY_THREE_BYTE_SHIFT = 6
SIGN_BIT = 1 << 63
WORD = 8
WORD_MASK = (1 << 64) - 1

FLOAT_MAX = 0xFFF00000
HEADER = 0xFFF10000
NULL = 0xFFFF0000
UNDEFINED = 0xFFFF0001
BOOLEAN = 0xFFFF0002
INT32 = 0xFFFF0003
STRING = 0xFFFF0004
DATE = 0xFFFF0005
REGEXP = 0xFFFF0006
ARRAY = 0xFFFF0007
OBJECT = 0xFFFF0008
ARRAY_BUFFER_V2 = 0xFFFF0009
BOOLEAN_OBJECT = 0xFFFF000A
STRING_OBJECT = 0xFFFF000B
NUMBER_OBJECT = 0xFFFF000C
BACK_REFERENCE = 0xFFFF000D
TYPED_ARRAY_V2 = 0xFFFF0010
MAP = 0xFFFF0011
SET = 0xFFFF0012
END_OF_KEYS = 0xFFFF0013
DATA_VIEW_V2 = 0xFFFF0015
BIGINT = 0xFFFF001D
BIGINT_OBJECT = 0xFFFF001E
ARRAY_BUFFER = 0xFFFF001F
TYPED_ARRAY = 0xFFFF0020
DATA_VIEW = 0xFFFF0021
SAVED_FRAME = 0xFFFF0016
FRAME_WITH_PRINCIPAL = 0xFFFF0017
FRAMES_WITHOUT_PRINCIPAL = (0xFFFF0018, 0xFFFF0019, 0xFFFF001A)
ERROR = 0xFFFF0022
RESIZABLE_ARRAY_BUFFER = 0xFFFF0023
IMMUTABLE_ARRAY_BUFFER = 0xFFFF0025
TYPED_ARRAY_V1 = 0xFFFF0100
TRANSFER_MAP = 0xFFFF0200
DOM_BLOB = 0xFFFF8001
DOM_FILE_UNDATED = 0xFFFF8002
DOM_FILE_LIST = 0xFFFF8003
DOM_MUTABLE_FILE = 0xFFFF8004
DOM_FILE = 0xFFFF8005
DOM_IMAGE_DATA = 0xFFFF8007
DOM_POINT, DOM_POINT_READ_ONLY = 0xFFFF8008, 0xFFFF8009
DOM_CRYPTO_KEY = 0xFFFF800A
PRINCIPAL_NULL, PRINCIPAL_SYSTEM, PRINCIPAL_CONTENT, PRINCIPAL_EXPANDED = 0xFFFF800B, 0xFFFF800C, 0xFFFF800D, 0xFFFF8012
DOM_QUAD = 0xFFFF800E
DOM_CERTIFICATE = 0xFFFF800F
DOM_RECT, DOM_RECT_READ_ONLY = 0xFFFF8010, 0xFFFF8011
DOM_MATRIX, DOM_MATRIX_READ_ONLY = 0xFFFF8013, 0xFFFF8015
DOM_EXCEPTION = 0xFFFF8016
DOM_FILE_HANDLE, DOM_DIRECTORY_HANDLE = 0xFFFF801A, 0xFFFF801B
GEOMETRY = {
    DOM_POINT: ("DOMPoint", ("x", "y", "z", "w")),
    DOM_POINT_READ_ONLY: ("DOMPointReadOnly", ("x", "y", "z", "w")),
    DOM_RECT: ("DOMRect", ("x", "y", "width", "height")),
    DOM_RECT_READ_ONLY: ("DOMRectReadOnly", ("x", "y", "width", "height")),
}
HANDLE_ID_BYTES = 32
BROWSER_OBJECTS = (*GEOMETRY, DOM_QUAD, DOM_MATRIX, DOM_MATRIX_READ_ONLY, DOM_FILE_HANDLE, DOM_DIRECTORY_HANDLE, DOM_CRYPTO_KEY, DOM_IMAGE_DATA, DOM_CERTIFICATE, DOM_EXCEPTION)
COLOR_SPACE_LIMIT = 0x100

KEY_VERSION = 1
KEY_EXTRACTABLE, KEY_TYPE_MASK, KEY_TYPE_SHIFT, KEY_USAGE_SHIFT = 0x1, 0xFF00, 8, 16
KEY_TYPES = {1: "secret", 2: "public", 3: "private"}
KEY_USAGES = ("encrypt", "decrypt", "sign", "verify", "deriveKey", "deriveBits", "wrapKey", "unwrapKey", "encapsulateKey", "encapsulateBits", "decapsulateKey", "decapsulateBits")
KEY_KNOWN_BITS = KEY_EXTRACTABLE | KEY_TYPE_MASK | ((1 << len(KEY_USAGES)) - 1) << KEY_USAGE_SHIFT
ALGORITHM_AES, ALGORITHM_HMAC, ALGORITHM_RSA, ALGORITHM_EC = 0, 1, 2, 3
ALGORITHMS_NAMED_ONLY = (4, 5, 6)
ERROR_NAMES = {0: "Error", 2: "AggregateError", 3: "EvalError", 4: "RangeError", 5: "ReferenceError", 7: "SyntaxError", 8: "TypeError", 9: "URIError"}

ARRAY_BUFFERS = (ARRAY_BUFFER, ARRAY_BUFFER_V2, RESIZABLE_ARRAY_BUFFER, IMMUTABLE_ARRAY_BUFFER)
ELEMENT_SIZES = (1, 1, 2, 2, 4, 4, 4, 8, 1, 8, 8, 2)
V1_TYPES = 9
AUTO_LENGTH = WORD_MASK
STRING_LATIN1 = 1 << 31
STRING_IN_MEMORY = 1 << 30
STRING_LENGTH = STRING_IN_MEMORY - 1
BIGINT_NEGATIVE = 1 << 31

FRAME_START = b"\xff\x06\x00\x00sNaPpY"
FRAME_HEADER = 4
FRAME_CHECKSUM = 4
FRAME_COMPRESSED, FRAME_PLAIN = 0x00, 0x01
FRAME_SKIPPABLE = 0x80
FRAME_BLOCK = 65536


def _date(milliseconds: float) -> datetime | str:
    """Give a time stored in milliseconds, or a note if it cannot be shown."""
    try:
        return EPOCH + timedelta(milliseconds=milliseconds)
    except (OverflowError, ValueError):
        return f"Invalid date ({milliseconds})"


def _text(units: bytes) -> str:
    """Read UTF-16 text."""
    return units.decode("utf-16-le", "replace")


class _Key:
    def __init__(self, raw: bytes) -> None:
        """Set up reading an encoded key."""
        self.raw = raw
        self.position = 0

    def _units(self) -> list[int]:
        """Read the 16-bit units of an encoded text or binary key."""
        found: list[int] = []
        self.position += 1
        while self.position < len(self.raw) and self.raw[self.position]:
            first = self.raw[self.position]
            size = 1 if not first & 0x80 else 2 if not first & 0x40 else 3
            number = int.from_bytes(self.raw[self.position : self.position + size].ljust(size, b"\0"), "big")
            self.position += size
            if size == 1:
                found.append(number - 1)
            elif size == 2:
                found.append((number - 0x8000 + KEY_TWO_BYTE_OFFSET) & 0xFFFF)
            else:
                found.append((number >> KEY_THREE_BYTE_SHIFT) & 0xFFFF)
        self.position += 1
        return found

    def _number(self) -> float:
        """Read an encoded number."""
        stored = int.from_bytes(self.raw[self.position + 1 : self.position + 1 + WORD].ljust(WORD, b"\0"), "big")
        self.position += 1 + WORD
        bits = stored & ~SIGN_BIT if stored & SIGN_BIT else -stored & WORD_MASK
        return struct.unpack(">d", bits.to_bytes(WORD, "big"))[0]

    def value(self, offset: int = 0, depth: int = 0) -> Any:
        """Read one encoded key value."""
        if depth > DEPTH_LIMIT:
            raise ValueError("the key is nested too deeply")
        kind = self.raw[self.position] - offset
        if kind >= KEY_ARRAY:
            offset += KEY_ARRAY
            if offset == KEY_ARRAY * KEY_ARRAY_LEVELS:
                self.position += 1
                offset = 0
            items: list[Any] = []
            while self.position < len(self.raw) and self.raw[self.position] - offset != 0:
                items.append(self.value(offset, depth + 1))
                offset = 0
            self.position += 1
            return items
        if kind == KEY_TEXT:
            return _text(b"".join(struct.pack("<H", unit) for unit in self._units()))
        if kind == KEY_BINARY:
            return bytes(self._units())
        if kind == KEY_FLOAT:
            return self._number()
        if kind == KEY_DATE:
            return _date(self._number())
        raise ValueError(f"unknown key type 0x{self.raw[self.position]:02X}")


def decode_key(raw: bytes) -> Any:
    """Decode an encoded key."""
    if not raw:
        raise ValueError("the key is empty")
    reader = _Key(bytes(raw))
    value = reader.value()
    if any(reader.raw[reader.position :]):
        raise ValueError("bytes are left over after the key")
    return idb.to_plain(value)


class _Clone:
    def __init__(self, data: bytes) -> None:
        """Set up reading a structured clone value."""
        self.data = data
        self.position = 0
        self.objects: list[Any] = []
        self.open: list[tuple[int, Any, list[Any]]] = []
        self.sizes: dict[int, int] = {}
        self.expanded = 0
        self.claimed = 0
        self.attached: dict[int, Row] = {}

    def _word(self) -> int:
        """Read a 64-bit word."""
        found = self.data[self.position : self.position + WORD]
        if len(found) < WORD:
            raise ValueError("the value is cut short")
        self.position += WORD
        return int.from_bytes(found, "little")

    def _pair(self) -> tuple[int, int]:
        """Read a word as its high and low halves."""
        word = self._word()
        return word >> 32, word & 0xFFFFFFFF

    def _bytes(self, count: int) -> bytes:
        """Read some bytes, padded to a whole word."""
        found = self.data[self.position : self.position + count]
        if len(found) < count:
            raise ValueError("the value is cut short")
        self.position += count + (-count % WORD)
        return found

    def _double(self) -> float:
        """Read a double."""
        return struct.unpack("<d", self._word().to_bytes(WORD, "little"))[0]

    def _string(self, data: int) -> str:
        """Read a string whose length and kind are in a word."""
        if data & STRING_IN_MEMORY:
            raise ValueError("a string points into another program's memory")
        length = data & STRING_LENGTH
        return self._bytes(length).decode("latin-1") if data & STRING_LATIN1 else _text(self._bytes(length * 2))

    def _short_string(self) -> str:
        """Read a UTF-8 string with its own length."""
        length = int.from_bytes(self._bytes(4), "little")
        return self._bytes(length).decode("utf-8", "replace")

    def _record(self, item: Any) -> Any:
        """Remember an object so that later references can point to it."""
        self.objects.append(item)
        return item

    def _reserve(self) -> int:
        """Reserve a place for an object that is not complete yet."""
        self.objects.append(None)
        return len(self.objects) - 1

    def _container(self, kind: int, item: Any) -> Any:
        """Remember an object that is still being filled."""
        if len(self.open) >= DEPTH_LIMIT * WORD:
            raise ValueError("the value is nested too deeply")
        self.open.append((kind, item, []))
        return self._record(item)

    def _referred(self, number: int) -> Any:
        """Give the object a back reference points to."""
        if number >= len(self.objects):
            raise ValueError("a reference points at no object")
        found = self.objects[number]
        if any(item is found for _, item, _ in self.open):
            return CIRCULAR
        self.expanded += self.sizes.get(id(found), 1)
        if self.expanded > EXPANDED_LIMIT:
            raise ValueError("the value repeats its own parts too often to show")
        return found

    def _view(self, count: int, size_of_element: int) -> bytes:
        """Read a view of the bytes of a buffer."""
        buffer = self.start()
        offset = self._word()
        if not isinstance(buffer, bytes):
            raise ValueError("a view of bytes has no bytes behind it")
        end = len(buffer) if count == AUTO_LENGTH else offset + count * size_of_element
        if not offset <= end <= len(buffer):
            raise ValueError("a view of bytes reaches past them")
        return buffer[offset:end]

    def _typed_array(self, kind: int, count: int) -> Any:
        """Read a typed array."""
        if kind >= len(ELEMENT_SIZES):
            raise ValueError(f"unknown typed array type {kind}")
        slot = self._reserve()
        self.objects[slot] = self._view(count, ELEMENT_SIZES[kind])
        return self.objects[slot]

    def _attachment(self, tag: int, index: int) -> Row:
        """Read the details of a file or blob stored apart from the value."""
        found: Row = {"__class__": "Blob" if tag == DOM_BLOB else "File", "index": index}
        if tag == DOM_MUTABLE_FILE:
            found.update(type=self._short_string(), name=self._short_string())
        else:
            found.update(size=self._word(), type=self._short_string())
            if tag == DOM_FILE:
                found["lastModified"] = struct.unpack("<q", self._word().to_bytes(WORD, "little"))[0]
            if tag != DOM_BLOB:
                found["name"] = self._short_string()
        self.attached[index] = found
        return found

    def _file_list(self, count: int) -> list[Row]:
        """Read a list of files."""
        slot = self._reserve()
        found: list[Row] = []
        for _ in range(count):
            tag, index = self._pair()
            if tag != DOM_FILE:
                raise ValueError("a list of files holds something else")
            found.append(self._attachment(tag, index))
        self.objects[slot] = found
        return found

    def _error(self, number: int) -> Any:
        """Read an error object."""
        message, has_cause, source, line, column = (self.start() for _ in range(5))
        name = ERROR_NAMES.get(number, f"unknown error type {number}")
        return self._container(ERROR, {"__class__": "Error", "name": name, "message": message, "has_cause": has_cause, "file_name": source, "line": line, "column": column})

    def _saved_frame(self, identity: int) -> Any:
        """Read a saved stack frame."""
        if identity != FRAME_WITH_PRINCIPAL and identity not in FRAMES_WITHOUT_PRINCIPAL:
            raise ValueError(f"a saved stack frame of an unknown kind (0x{identity:08X})")
        origin = self._principal() if identity == FRAME_WITH_PRINCIPAL else ""
        muted = self.start()
        source = muted if isinstance(muted, str) else self.start()
        line, column, function, cause = (self.start() for _ in range(4))
        return self._container(SAVED_FRAME, {"__class__": "SavedFrame", "source": source, "line": line, "column": column, "function": function, "async_cause": cause, "origin": origin})

    def _counted(self, size: int = 1) -> bytes:
        """Read bytes that are preceded by their count."""
        return self._bytes(self._pair()[0] * size)

    def _wide(self) -> str:
        """Read counted UTF-16 text."""
        return _text(self._counted(2))

    def _principal(self, tag: int | None = None, depth: int = 0) -> str:
        """Read the identity (origin) that a stored object belongs to."""
        if tag is None:
            tag = self._pair()[0]
        if tag == PRINCIPAL_SYSTEM:
            return "[system]"
        if tag == PRINCIPAL_EXPANDED and depth < DEPTH_LIMIT:
            return ", ".join(self._principal(self._pair()[0], depth + 1) for _ in range(self._pair()[0]))
        if tag not in (PRINCIPAL_NULL, PRINCIPAL_CONTENT):
            raise ValueError(f"an unknown kind of identity (0x{tag:08X})")
        suffix_length, address_length = self._pair()
        suffix, address = self._bytes(suffix_length), self._bytes(address_length)
        origin = self._counted()
        no_domain, domain_length = self._pair()
        if not no_domain:
            self._bytes(domain_length)
        return (origin or address).decode("utf-8", "replace") + suffix.decode("utf-8", "replace")

    def _js_string(self) -> str:
        """Read a string that must be there."""
        tag, data = self._pair()
        if tag != STRING:
            raise ValueError("text was expected and something else is there")
        return self._string(data)

    def _crypto_key(self) -> Any:
        """Read a stored crypto key."""
        attributes, version = self._pair()
        if version != KEY_VERSION:
            raise ValueError(f"a stored key of an unknown version ({version})")
        secret, private, public = (self._counted() for _ in range(3))
        name = self._wide()
        layout, version = self._pair()
        if version != KEY_VERSION:
            raise ValueError(f"a stored key whose algorithm has an unknown version ({version})")
        details: Row = {}
        if layout in (ALGORITHM_AES, ALGORITHM_HMAC):
            details["length_bits"] = self._pair()[0]
            if layout == ALGORITHM_HMAC:
                details["hash"] = self._wide()
        elif layout == ALGORITHM_RSA:
            details["modulus_length_bits"] = self._pair()[0]
            details["public_exponent"] = self._counted().hex()
            details["hash"] = self._wide()
        elif layout == ALGORITHM_EC:
            details["named_curve"] = self._wide()
        elif layout not in ALGORITHMS_NAMED_ONLY:
            raise ValueError(f"a stored key with an unknown kind of algorithm ({layout})")
        number = (attributes & KEY_TYPE_MASK) >> KEY_TYPE_SHIFT
        if number not in KEY_TYPES:
            raise ValueError(f"a stored key of an unknown type ({number})")
        kind = KEY_TYPES[number]
        key_data = {"secret": secret, "public": public, "private": private}[kind]
        if not key_data:
            raise ValueError(f"a stored {kind} key holds no bytes of that kind")
        if kind == "private" and public:
            details["public_key_spki"] = public
        if attributes & ~KEY_KNOWN_BITS:
            details["unknown_attribute_bits"] = attributes & ~KEY_KNOWN_BITS
        usages = browserobjects.used(attributes, KEY_USAGES, KEY_USAGE_SHIFT)
        data_format = "ML-KEM seed" if kind == "private" and name.upper().startswith("ML-KEM") else None
        return browserobjects.crypto_key(name, kind, bool(attributes & KEY_EXTRACTABLE), usages, key_data, details, data_format)

    def _image_data(self) -> Row:
        """Read stored image data."""
        width, height = self._pair()
        following = int.from_bytes(self.data[self.position : self.position + WORD], "little")
        color_space = self._pair()[0] if following >> 32 < COLOR_SPACE_LIMIT and not following & 0xFFFFFFFF else None
        pixels = self.start()
        if not isinstance(pixels, bytes) or len(pixels) != width * height * 4:
            raise ValueError("the pixels of an image do not fill it")
        return {"__class__": "ImageData", "width": width, "height": height, "settings_as_stored": {} if color_space is None else {"color_space": color_space}, "pixels": pixels}

    def _certificate(self) -> Row:
        """Read a stored certificate."""
        version, authentication = self._pair()
        if version != KEY_VERSION:
            raise ValueError(f"a stored certificate of an unknown version ({version})")
        expires = _date(self._word() / 1000)
        key = self._wide()
        return {"__class__": "RTCCertificate", "expires": expires, "private_key_jwk": key, "certificate_der": self._counted(), "authentication_type_as_stored": authentication}

    def _exception(self) -> Row:
        """Read a stored DOM exception."""
        self._word()
        result = self._word() & 0xFFFFFFFF
        message, name = self._js_string(), self._js_string()
        return {"__class__": "DOMException", "name": name, "message": message, "code": self._word() & 0xFFFF, "result": f"0x{result:08X}"}

    def _handle(self, tag: int) -> Row:
        """Read a stored file system handle."""
        self._word()
        entry = self._bytes(HANDLE_ID_BYTES)
        name = self._wide()
        return {"__class__": "FileSystemHandle", "kind": "file" if tag == DOM_FILE_HANDLE else "directory", "name": name, "entry_id": entry, "origin": self._principal()}

    def _matrix(self, tag: int) -> Row:
        """Read a stored matrix."""
        flat = self._word() & 0xFF
        if flat > 1:
            raise ValueError("a matrix says neither two dimensions nor three")
        name = f"DOMMatrix{'2D' if flat else ''}{'ReadOnly' if tag == DOM_MATRIX_READ_ONLY else ''}"
        return {"__class__": name, "values": [self._double() for _ in range(6 if flat else 16)]}

    def _browser_object(self, tag: int) -> Any:
        """Read a stored browser object."""
        slot = self._reserve()
        found: Any
        if tag in GEOMETRY:
            name, parts = GEOMETRY[tag]
            found = {"__class__": name, **{part: self._double() for part in parts}}
        elif tag == DOM_QUAD:
            found = {"__class__": "DOMQuad", **{corner: {"__class__": "DOMPoint", **{part: self._double() for part in GEOMETRY[DOM_POINT][1]}} for corner in ("p1", "p2", "p3", "p4")}}
        elif tag in (DOM_MATRIX, DOM_MATRIX_READ_ONLY):
            found = self._matrix(tag)
        elif tag in (DOM_FILE_HANDLE, DOM_DIRECTORY_HANDLE):
            found = self._handle(tag)
        else:
            found = {DOM_CRYPTO_KEY: self._crypto_key, DOM_IMAGE_DATA: self._image_data, DOM_CERTIFICATE: self._certificate, DOM_EXCEPTION: self._exception}[tag]()
        self.objects[slot] = found
        return found

    def start(self) -> Any:
        """Read one value."""
        tag, data = self._pair()
        if tag <= FLOAT_MAX:
            self.position -= WORD
            return self._double()
        if tag == NULL:
            return None
        if tag == UNDEFINED:
            return idb_types.Undefined()
        if tag == BOOLEAN:
            return bool(data)
        if tag == INT32:
            return data - (1 << 32) if data >= 1 << 31 else data
        if tag == STRING:
            return self._string(data)
        if tag == BIGINT or tag == BIGINT_OBJECT:
            size = (data & ~BIGINT_NEGATIVE) * WORD
            number = int.from_bytes(self._bytes(size), "little") * (-1 if data & BIGINT_NEGATIVE else 1)
            return self._record(number) if tag == BIGINT_OBJECT else number
        if tag == OBJECT or tag == MAP:
            return self._container(tag, {})
        if tag == ARRAY:
            self.claimed += data
            if self.claimed > idb.SPARSE_ARRAY_LIMIT:
                raise ValueError(f"the arrays claim {self.claimed:,} items")
            return self._container(tag, idb_types.JSArray(values=[idb_types.Undefined()] * data))
        if tag == SET:
            return self._container(tag, idb_types.JSSet(values=[]))
        if tag == BACK_REFERENCE:
            return self._referred(data)
        if tag == DATE:
            return self._record(_date(self._double()))
        if tag == BOOLEAN_OBJECT:
            return self._record(bool(data))
        if tag == STRING_OBJECT:
            return self._record(self._string(data))
        if tag == NUMBER_OBJECT:
            return self._record(self._double())
        if tag == REGEXP:
            following, length = self._pair()
            if following != STRING:
                raise ValueError("a regular expression has no pattern")
            return self._record(idb_types.RegExp(pattern=self._string(length), flags=str(data)))
        if tag in ARRAY_BUFFERS:
            count = data if tag == ARRAY_BUFFER_V2 else self._word()
            if tag == RESIZABLE_ARRAY_BUFFER:
                self._word()
            return self._record(self._bytes(count))
        if tag == TYPED_ARRAY:
            return self._typed_array(data, self._word())
        if tag == TYPED_ARRAY_V2:
            return self._typed_array(self._word(), data)
        if TYPED_ARRAY_V1 <= tag < TYPED_ARRAY_V1 + V1_TYPES:
            return self._record(self._bytes(data * ELEMENT_SIZES[tag - TYPED_ARRAY_V1]))
        if tag in (DATA_VIEW, DATA_VIEW_V2):
            slot = self._reserve()
            self.objects[slot] = self._view(self._word() if tag == DATA_VIEW else data, 1)
            return self.objects[slot]
        if tag == ERROR:
            return self._error(data)
        if tag in (DOM_BLOB, DOM_FILE, DOM_FILE_UNDATED, DOM_MUTABLE_FILE):
            return self._record(self._attachment(tag, data))
        if tag == DOM_FILE_LIST:
            return self._file_list(data)
        if tag == SAVED_FRAME:
            return self._saved_frame(data)
        if tag in BROWSER_OBJECTS:
            return self._browser_object(tag)
        raise ValueError(f"unsupported value type 0x{tag:08X}")

    def _close(self, kind: int, item: Any, entries: list[Any]) -> None:
        """Finish an object by putting what was read into it."""
        if kind == SET:
            item.values.extend(entries)
        elif kind == ERROR:
            item.update(zip(("cause", "errors", "stack"), entries))
            if not item.pop("has_cause"):
                item.pop("cause", None)
            if item.get("errors") is None:
                item.pop("errors", None)
        elif kind == SAVED_FRAME:
            item["parent"] = entries[0] if entries else None
        elif kind == ARRAY:
            for key, value in entries:
                if isinstance(key, int) and 0 <= key < len(item.values):
                    item.values[key] = value
                else:
                    item.properties[str(key)] = value
        else:
            for key, value in entries:
                name = key if isinstance(key, str) else json.dumps(idb.to_plain(key), ensure_ascii=False, default=str)
                number, unused = 1, name
                while unused in item:
                    number += 1
                    unused = f"{name} ({number})"
                item[unused] = value
        children = [part for entry in entries for part in (entry if isinstance(entry, tuple) else (entry,))]
        self.sizes[id(item)] = 1 + sum(self.sizes.get(id(part), 1) for part in children)

    def read(self) -> Any:
        """Read the whole value."""
        if self._pair()[0] != HEADER:
            self.position = 0
        if int.from_bytes(self.data[self.position + 4 : self.position + WORD], "little") == TRANSFER_MAP:
            raise ValueError("the value holds transferred objects, which stored values cannot")
        root = self.start()
        while self.open:
            kind, item, entries = self.open[-1]
            if int.from_bytes(self.data[self.position + 4 : self.position + WORD], "little") == END_OF_KEYS:
                self.position += WORD
                self._close(*self.open.pop())
                continue
            first = self.start()
            if kind in (SET, ERROR, SAVED_FRAME):
                entries.append(first)
                continue
            if kind != MAP and (isinstance(first, bool) or not isinstance(first, (str, int))):
                raise ValueError("a property name is neither text nor a number")
            entries.append((first, self.start()))
        if self.position != len(self.data):
            raise ValueError("bytes are left over after the value")
        return root


def decode_value(data: bytes) -> tuple[Any, dict[int, Row]]:
    """Decode a stored value, giving it with the details of the files it refers to."""
    reader = _Clone(bytes(data))
    return idb.to_plain(reader.read()), reader.attached


def unpack(data: bytes, limit: int = checked.UNPACKED_LIMIT) -> bytes:
    """Decompress Snappy data, refusing data that claims to unpack to more than a limit."""
    declared = shift = 0
    for byte in data[:5]:
        declared |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            break
    if declared > limit:
        raise ValueError(f"the value claims to unpack to {declared:,} bytes")
    return snappy.decompress(bytes(data))


def unframe(data: bytes, limit: int = checked.UNPACKED_LIMIT) -> tuple[bytes, bool]:
    """Unpack Snappy framed data, and tell whether every checksum matched."""
    if not data.startswith(FRAME_START):
        raise ValueError("the file is not in Snappy's framed format")
    position, found, sound = len(FRAME_START), bytearray(), True
    while position < len(data):
        header = data[position : position + FRAME_HEADER]
        length = int.from_bytes(header[1:], "little")
        body = data[position + FRAME_HEADER : position + FRAME_HEADER + length]
        if len(header) < FRAME_HEADER or len(body) < length:
            raise ValueError("the file is cut short")
        position += FRAME_HEADER + length
        if header[0] >= FRAME_SKIPPABLE:
            continue
        if header[0] not in (FRAME_COMPRESSED, FRAME_PLAIN) or length <= FRAME_CHECKSUM:
            raise ValueError(f"unknown part in the file (type {header[0]})")
        piece = body[FRAME_CHECKSUM:]
        if header[0] == FRAME_COMPRESSED:
            piece = unpack(piece, FRAME_BLOCK)
        if len(found) + len(piece) > limit:
            raise ValueError("the file unpacks to more than can be read")
        stored, actual = checked.unmask(int.from_bytes(body[:FRAME_CHECKSUM], "little")), checked.crc32c(piece)
        sound = sound and stored in (actual, actual ^ checked.FULL)
        found += piece
    return bytes(found), sound
