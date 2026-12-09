"""Encodes case contents as JSON for the case file, and decodes them again."""

from __future__ import annotations

import base64
import json
import math
import zlib
from collections.abc import Iterator
from dataclasses import fields, is_dataclass
from typing import TYPE_CHECKING, Any

from teamsleuth.aliases import Row, Rows
from teamsleuth.discover import Artifact
from teamsleuth.idb import IdbDatabase, IdbDump, IdbRecord, UNDEFINED, Version
from teamsleuth.teams import Directory, build_directory, teams_records

if TYPE_CHECKING:
    from teamsleuth.teamsbase import TeamsCase

FORMAT_VERSION = 1
PACKED_VERSION = 2
READS_UP_TO = PACKED_VERSION
APPLICATION_ID = 0x54454143
EXTENSION = ".tscase"
TAG = "$t"
CLASSES = {item.__name__: item for item in (IdbRecord, IdbDatabase, IdbDump, Version, Artifact, Directory)}
ROW_TABLES = (
    "conversations",
    "messages",
    "notifications",
    "missing_threads",
    "user_profiles",
    "people",
    "calendar",
    "files",
    "links",
    "downloads",
    "app_visits",
    "log_events",
    "sync_history",
    "contacts",
    "team_tags",
    "tabs",
    "loop_texts",
    "whiteboards",
    "activity",
    "calls",
    "meetings",
    "reactions",
    "markers",
    "events",
    "search_history",
    "cards",
    "app_state",
    "tokens",
    "cache_entries",
    "timeline",
    "log_files",
)
UNSAVED_DUMP_FIELDS = ("thread_leftovers",)


def encode(value: Any, refs: dict[int, int]) -> Any:
    """Turn a value into JSON-safe data, tagging what JSON cannot hold."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else {TAG: "f", "v": repr(value)}
    if isinstance(value, (bytes, bytearray)):
        return {TAG: "b", "v": base64.b64encode(bytes(value)).decode("ascii")}
    if value is UNDEFINED:
        return {TAG: "u"}
    if isinstance(value, list):
        return [encode(item, refs) for item in value]
    if isinstance(value, tuple):
        return {TAG: "t", "v": [encode(item, refs) for item in value]}
    if isinstance(value, (set, frozenset)):
        return {TAG: "s", "v": [encode(item, refs) for item in value]}
    if isinstance(value, dict):
        if TAG not in value and all(isinstance(key, str) for key in value):
            return {key: encode(item, refs) for key, item in value.items()}
        return {TAG: "d", "v": [[encode(key, refs), encode(item, refs)] for key, item in value.items()]}
    name = type(value).__name__
    if is_dataclass(value) and CLASSES.get(name) is type(value):
        if id(value) in refs:
            return {TAG: "r", "v": refs[id(value)]}
        return {TAG: "c", "c": name, "v": {item.name: encode(getattr(value, item.name), refs) for item in fields(value)}}
    raise TypeError(f"cannot store {type(value).__name__} in a case file")


def to_json(value: Any, refs: dict[int, int] | None = None) -> str:
    """Write a value as compact JSON text."""
    return json.dumps(encode(value, refs or {}), separators=(",", ":"))


def from_json(text: str, records: Any = None) -> Any:
    """Read JSON text written by to_json, restoring tagged values and shared records."""

    def hook(obj: Row) -> Any:
        """Restore one tagged object."""
        tag = obj.get(TAG)
        if tag is None:
            return obj
        if tag == "b":
            return base64.b64decode(obj["v"])
        if tag == "r":
            return records[obj["v"]]
        if tag == "c":
            return CLASSES[obj["c"]](**obj["v"])
        if tag == "t":
            return tuple(obj["v"])
        if tag == "s":
            return set(obj["v"])
        if tag == "d":
            return {(tuple(key) if isinstance(key, list) else key): item for key, item in obj["v"]}
        if tag == "u":
            return UNDEFINED
        if tag == "f":
            return float(obj["v"])
        raise ValueError(f"unknown case value tag {tag!r}")

    return json.loads(text, object_hook=hook)


def _dump_json(dump: IdbDump, refs: dict[int, int]) -> str:
    """Write a dump as JSON, pointing at its records by number."""
    return json.dumps(
        {
            TAG: "c",
            "c": "IdbDump",
            "v": {
                item.name: [refs[id(record)] for record in dump.records] if item.name == "records" else encode(getattr(dump, item.name), refs)
                for item in fields(dump)
                if item.name not in UNSAVED_DUMP_FIELDS
            },
        },
        separators=(",", ":"),
    )


def unpack(value: bytes | str) -> str:
    """Decompress a stored value when it is packed."""
    return zlib.decompress(value).decode("utf-8") if isinstance(value, bytes) else value


def every_copy(rows: Rows) -> Iterator[Row]:
    """Give each row and, below it, every copy folded into it."""
    for row in rows:
        yield row
        yield from every_copy(row.get("folded", []))


def source_parts(case: TeamsCase) -> list[tuple[str | None, list[IdbRecord], Directory]]:
    """Split a case into its data sources: label, records and directory."""
    if not case.accounts:
        return [(None, teams_records(case.dumps), case.directory or Directory())]
    parts: list[tuple[str | None, list[IdbRecord], Directory]] = []
    for label, account in case.accounts.items():
        records = teams_records([dump for dump in case.dumps if dump.path in account["dumps"]])
        parts.append((label, records, build_directory(records, account["me"])))
    return parts
