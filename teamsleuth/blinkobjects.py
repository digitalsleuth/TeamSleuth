"""Teaches the IndexedDB decoder to read Blink objects such as stored keys, images and errors."""

import os
from collections.abc import Callable
from typing import Any

from dfindexeddb.indexeddb.chromium import blink, definitions, v8

from teamsleuth import browserobjects
from teamsleuth.aliases import Row

ALGORITHMS = {
    1: "AES-CBC", 2: "HMAC", 3: "RSASSA-PKCS1-v1_5", 5: "SHA-1", 6: "SHA-256", 7: "SHA-384", 8: "SHA-512", 9: "AES-GCM", 10: "RSA-OAEP",
    11: "AES-CTR", 12: "AES-KW", 13: "RSA-PSS", 14: "ECDSA", 15: "ECDH", 16: "HKDF", 17: "PBKDF2", 18: "Ed25519", 19: "X25519",
    20: "ChaCha20-Poly1305", 21: "ML-DSA-44", 22: "ML-DSA-65", 23: "ML-DSA-87", 24: "ML-KEM-768", 25: "ML-KEM-1024", 26: "ML-KEM-768-X25519",
}
AES_KEY, HMAC_KEY, RSA_KEY, EC_KEY, NO_PARAMS_KEY, ED25519_KEY, X25519_KEY, NO_PARAMS_TYPED_KEY = 1, 2, 4, 5, 6, 7, 8, 9
KEY_TYPES = {1: "public", 2: "private", 3: "secret"}
CURVES = {1: "P-256", 2: "P-384", 3: "P-521"}
USAGES = ("encrypt", "decrypt", "sign", "verify", "deriveKey", "wrapKey", "unwrapKey", "deriveBits", "encapsulateKey", "encapsulateBits", "decapsulateKey", "decapsulateBits")
IMAGE_END, IMAGE_PARAMETRIC_COLOR, IMAGE_ORIGIN_CLEAN, IMAGE_PREMULTIPLIED = 0, 7, 4, 5
IMAGE_SETTINGS = {1: "color_space", 2: "pixel_format", 3: "storage_format", 4: "origin_clean", 5: "premultiplied", 6: "opacity_mode", 8: "orientation"}
IMAGE_TAGS_SINCE = 18
PARAMETRIC_COLOR_NUMBERS = 16
ERROR_NAMES = {
    definitions.V8ErrorTag.EVAL_ERROR_PROTOTYPE: "EvalError",
    definitions.V8ErrorTag.RANGE_ERROR_PROTOTYPE: "RangeError",
    definitions.V8ErrorTag.REFERENCE_ERROR_PROTOTYPE: "ReferenceError",
    definitions.V8ErrorTag.SYNTAX_ERROR_PROTOTYPE: "SyntaxError",
    definitions.V8ErrorTag.TYPE_ERROR_PROTOTYPE: "TypeError",
    definitions.V8ErrorTag.URI_ERROR_PROTOTYPE: "URIError",
}


def _number(reader: Any) -> int:
    """Read a variable-length number."""
    return reader.deserializer.decoder.DecodeUint32Varint()[1]


def _bytes(reader: Any, count: int) -> bytes:
    """Read a number of bytes."""
    return bytes(reader.deserializer.decoder.ReadBytes(count=count)[1]) if count else b""


def _named(names: dict[int, str], number: int, what: str) -> str:
    """Look a number up in a table of names; refuse an unknown one."""
    if number not in names:
        raise ValueError(f"unknown {what} {number}")
    return names[number]


def _algorithm(reader: Any) -> str:
    """Read the name of a key algorithm."""
    number = _number(reader)
    return ALGORITHMS.get(number, f"unknown algorithm {number}")


def _key_type(reader: Any) -> str:
    """Read whether a key is public, private or secret."""
    return _named(KEY_TYPES, _number(reader), "key type")


def read_crypto_key(reader: Any) -> Row:
    """Read a stored CryptoKey."""
    layout = reader.deserializer.decoder.DecodeUint8()[1]
    kind = "secret"
    details: Row = {}
    if layout == AES_KEY:
        algorithm = _algorithm(reader)
        details["length_bits"] = _number(reader) * 8
    elif layout == HMAC_KEY:
        algorithm = "HMAC"
        details["length_bits"] = _number(reader) * 8
        details["hash"] = _algorithm(reader)
    elif layout == RSA_KEY:
        algorithm, kind = _algorithm(reader), _key_type(reader)
        details["modulus_length_bits"] = _number(reader)
        details["public_exponent"] = _bytes(reader, _number(reader)).hex()
        details["hash"] = _algorithm(reader)
    elif layout == EC_KEY:
        algorithm, kind = _algorithm(reader), _key_type(reader)
        details["named_curve"] = _named(CURVES, _number(reader), "curve")
    elif layout == NO_PARAMS_KEY:
        algorithm = _algorithm(reader)
    elif layout in (ED25519_KEY, X25519_KEY, NO_PARAMS_TYPED_KEY):
        algorithm, kind = _algorithm(reader), _key_type(reader)
    else:
        raise ValueError(f"a stored key of an unknown layout ({layout})")
    bits = _number(reader)
    if bits >> (len(USAGES) + 1):
        raise ValueError(f"a stored key has unknown usage bits ({bits})")
    key_data = _bytes(reader, _number(reader))
    return browserobjects.crypto_key(algorithm, kind, bool(bits & 1), browserobjects.used(bits, USAGES, 1), key_data, details)


def _image_settings(reader: Any) -> Row:
    """Read the settings that come before an image's pixels."""
    settings: Row = {}
    if reader.version < IMAGE_TAGS_SINCE:
        return settings
    while (tag := _number(reader)) != IMAGE_END:
        if tag == IMAGE_PARAMETRIC_COLOR:
            settings["color_space_numbers"] = [reader.deserializer.decoder.DecodeDouble()[1] for _ in range(PARAMETRIC_COLOR_NUMBERS)]
        else:
            settings[_named(IMAGE_SETTINGS, tag, "image setting")] = _number(reader)
    return settings


def _image(reader: Any, kind: str, settings: Row, length: Callable[[Any], int]) -> Row:
    """Read an image's size and pixels."""
    width, height = _number(reader), _number(reader)
    return {"__class__": kind, "width": width, "height": height, "settings_as_stored": settings, "pixels": _bytes(reader, length(reader))}


def read_image_data(reader: Any) -> Row:
    """Read a stored ImageData."""
    return _image(reader, "ImageData", _image_settings(reader), lambda found: found.deserializer.decoder.DecodeUint64Varint()[1])


def read_image_bitmap(reader: Any) -> Row:
    """Read a stored ImageBitmap."""
    if reader.version < IMAGE_TAGS_SINCE:
        settings = {IMAGE_SETTINGS[tag]: _number(reader) for tag in (IMAGE_ORIGIN_CLEAN, IMAGE_PREMULTIPLIED)}
    else:
        settings = _image_settings(reader)
    return _image(reader, "ImageBitmap", settings, _number)


def read_certificate(reader: Any) -> Row:
    """Read a stored RTCCertificate."""
    return {"__class__": "RTCCertificate", "private_key_pem": reader.deserializer.ReadUTF8String(), "certificate_pem": reader.deserializer.ReadUTF8String()}


def _handle(reader: Any, kind: str) -> Row:
    """Read a stored file system handle."""
    return {"__class__": "FileSystemHandle", "kind": kind, "name": reader.deserializer.ReadUTF8String(), "token_index": _number(reader)}


READERS: dict[Any, Callable[[Any], Row]] = {
    definitions.BlinkSerializationTag.CRYPTO_KEY: read_crypto_key,
    definitions.BlinkSerializationTag.IMAGE_DATA: read_image_data,
    definitions.BlinkSerializationTag.IMAGE_BITMAP: read_image_bitmap,
    definitions.BlinkSerializationTag.RTC_CERTIFICATE: read_certificate,
    definitions.BlinkSerializationTag.FILE_SYSTEM_FILE_HANDLE: lambda reader: _handle(reader, "file"),
    definitions.BlinkSerializationTag.FILE_SYSTEM_DIRECTORY_HANDLE: lambda reader: _handle(reader, "directory"),
}


def _host_object(reader: Any, original: Callable[[Any], Any] = blink.V8ScriptValueDecoder.ReadHostObject) -> Any:
    """Read a host object, using the added readers before the library's own."""
    stream = reader.deserializer.decoder.stream
    start = stream.tell()
    tag = reader.deserializer.decoder.DecodeUint8()[1]
    if tag in READERS:
        return READERS[tag](reader)
    stream.seek(start)
    found = original(reader)
    if found is None:
        raise ValueError(f"a browser object that is not read (tag {chr(tag)!r})")
    return found


def _error_tag(deserializer: Any) -> int:
    """Read the next tag of a stored error."""
    return deserializer.decoder.DecodeUint8()[1]


def _error_part(deserializer: Any) -> Any:
    """Read one part of a stored error."""
    tag, found = deserializer._ReadObjectInternal()
    stream = deserializer.decoder.stream
    if stream.read(1) == bytes((definitions.V8SerializationTag.ARRAY_BUFFER_VIEW,)):
        found = deserializer._ReadJSArrayBufferView(found)
        deserializer.objects[deserializer._GetNextId()] = found
    else:
        stream.seek(-1, os.SEEK_CUR)
    return found


def _error_text(deserializer: Any) -> str:
    """Read a text part of a stored error."""
    found = _error_part(deserializer)
    if not isinstance(found, str):
        raise ValueError("an error object holds something other than text where its text should be")
    return found


def _read_error(deserializer: Any) -> None:
    """Read a stored JavaScript error and keep it as the last error."""
    number = deserializer._GetNextId()
    found: Row = {"__class__": "Error", "name": "Error"}
    tag = _error_tag(deserializer)
    if tag in ERROR_NAMES:
        found["name"] = ERROR_NAMES[tag]
        tag = _error_tag(deserializer)
    for expected, field in ((definitions.V8ErrorTag.MESSAGE, "message"), (definitions.V8ErrorTag.STACK, "stack")):
        if tag == expected:
            found[field] = _error_text(deserializer)
            tag = _error_tag(deserializer)
    deserializer.objects[number] = found
    if tag == definitions.V8ErrorTag.CAUSE:
        found["cause"] = _error_part(deserializer)
        tag = _error_tag(deserializer)
    if tag != definitions.V8ErrorTag.END:
        raise ValueError(f"an error object does not end where it should (tag {tag})")
    deserializer.last_error = found


def _object(deserializer: Any, original: Callable[[Any], tuple[Any, Any]] = v8.ValueDeserializer._ReadObjectInternal) -> tuple[Any, Any]:
    """Read an object, giving the last error for an error tag."""
    tag, parsed = original(deserializer)
    if tag == definitions.V8SerializationTag.ERROR:
        return tag, deserializer.last_error
    return tag, parsed


blink.V8ScriptValueDecoder.ReadHostObject = _host_object
v8.ValueDeserializer._ReadJSError = _read_error
v8.ValueDeserializer._ReadObjectInternal = _object
