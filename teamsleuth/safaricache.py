"""Reads Safari's Cache Storage: the responses a site saved with the Cache API, as WebKit writes them to disk."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

from teamsleuth import reading, sources
from teamsleuth.reading import PathLike
from teamsleuth.webkit import Persisted

VERSION_PREFIX = "Version "
RECORDS_FOLDER = "Records"
SALT_FILE = "salt"
LIST_FILE = "cacheslist"
BODY_SUFFIX = "-blob"
HASH_BYTES = 20
HEADER_BYTES = 2 * 8 + 8
TESTED_VERSIONS = (16,)
RECORD_TYPE = "record"
Record = dict[str, Any]


def version_folder(folder: PathLike) -> Path | None:
    """Find the folder of the newest format version inside a CacheStorage folder."""
    try:
        found = sorted((item for item in os.scandir(folder) if item.is_dir() and item.name.startswith(VERSION_PREFIX) and item.name[len(VERSION_PREFIX) :].isdigit()), key=lambda item: int(item.name[len(VERSION_PREFIX) :]))
    except OSError:
        return None
    return Path(found[-1].path) if found else None


def salt_of(version: Path) -> bytes:
    """Read the salt that is mixed into the hashes of a cache's records, or nothing if it is missing."""
    try:
        return reading.read_bytes(sources.resolve(version / SALT_FILE))
    except OSError:
        return b""


def cache_names(folder: PathLike) -> dict[str, str]:
    """Map the identifier of each cache to the name the site gave it."""
    try:
        reader = Persisted(reading.read_bytes(sources.resolve(Path(folder) / LIST_FILE)))
        return {identifier or "": name or "" for name, identifier in ((reader.string(), reader.string()) for _ in range(reader.count()))}
    except (OSError, ValueError):
        return {}


def _digest(salt: bytes, data: bytes) -> bytes:
    """Hash data the way WebKit does for a record: the salt first, then the data."""
    return hashlib.sha1(salt + data).digest()


def _request(reader: Persisted) -> Record:
    """Read the request a record was stored for."""
    found: Record = {"url": reader.string(), "timeout": reader.double(), "first_party": reader.string(), "method": reader.string(), "headers": reader.pairs()}
    reader.strings()
    reader.number(8)
    reader.flag()
    reader.number(8)
    reader.flag()
    reader.number(8)
    found["requester"] = reader.number(8)
    reader.flag()
    return found


def _response(reader: Persisted) -> Record:
    """Read the response of a record as far as its status."""
    found: Record = {"url": reader.string(), "mime": reader.string(), "length": reader.number(8, True), "encoding": reader.string(), "status_text": reader.string(), "version": reader.string(), "headers": reader.pairs()}
    found["status"] = reader.number(2, True)
    return found


def _header(data: bytes) -> Record:
    """Read the header block of a record: what was asked for and what answered."""
    reader = Persisted(data)
    found: Record = {"order": reader.double(), "size": reader.number(8), "request_guard": reader.number(8)}
    found["request"] = _request(reader)
    for _ in range(6):
        reader.number(8)
    reader.string()
    reader.flag()
    found["referrer"] = reader.string()
    found["response_guard"] = reader.number(8)
    if reader.flag():
        raise ValueError("the record holds no response")
    found["response"] = _response(reader)
    return found


def read_record(path: PathLike, salt: bytes) -> Record:
    """Read one record file of a cache, with where its body is and whether its hashes match."""
    data = reading.read_bytes(sources.resolve(path))
    reader = Persisted(data)
    version = reader.number(4)
    found: Record = {"version": version}
    reader.string()
    found["cache"], found["identifier"] = reader.string(), reader.string()
    reader.string()
    reader.take(2 * HASH_BYTES)
    reader.double()
    header_hash = reader.take(HASH_BYTES)
    header_size = reader.number(8)
    body_hash = reader.take(HASH_BYTES)
    found["body_size"] = reader.number(8)
    found["inline"] = reader.flag()
    reader.take(HASH_BYTES)
    start = reader.position
    header = data[start : start + header_size]
    if len(header) != header_size:
        raise ValueError("the record is cut short before the end of its header")
    found["header_sound"] = header_hash == _digest(salt, header)
    found.update(_header(header))
    found["body_start"] = start + header_size if found["inline"] else 0
    found["body_path"] = None if found["inline"] else str(path) + BODY_SUFFIX
    if found["inline"]:
        body = data[start + header_size : start + header_size + found["body_size"]]
        found["body_sound"] = len(body) == found["body_size"] and body_hash == _digest(salt, body)
    else:
        found["body_hash"] = body_hash
    return found


def body_sound(record: Record, salt: bytes) -> bool | None:
    """Check a body kept in a file of its own against the hash its record holds, or give None if the file is not there."""
    path = record["body_path"]
    if not sources.is_file(path):
        return None
    return _digest(salt, reading.read_bytes(sources.resolve(path))) == record["body_hash"]
