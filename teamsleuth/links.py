"""Makes the show: links that point at a group of records, and tells which table rows come from which records and files."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, unquote

from teamsleuth.idb import IdbRecord
from teamsleuth.teams import MESSAGE_STORES, db_parts, store_key
from teamsleuth.util import tail_path

Test = Callable[[Any], bool]
Chosen = tuple[str, Test]

PREFIX = "show:"
FILE_SCOPE = "file"
SOURCES_SCOPE = "sources"
TOKENS_SCOPE = "tokens"
FILE_SEPARATOR = "|"
FOLDER_PARTS = 3
CONVERSATION_STORE = ("conversation-manager", "conversations")
TESTED_V8 = 16
V8_FLAG_RE = re.compile(r"^v8-format-(\d+)$")


@dataclass(frozen=True)
class Link:
    text: str
    scope: str
    kind: str
    value: str = ""

    @property
    def url(self) -> str:
        """Give the address that stands for the link."""
        return f"{PREFIX}{self.scope}/{self.kind}/{quote(self.value, safe='')}"


def v8_formats(record: IdbRecord) -> list[int]:
    """List the V8 format versions that a record's flags name."""
    return [int(found.group(1)) for flag in record.flags if (found := V8_FLAG_RE.match(flag))]


def from_file(source: str, name: str) -> Chosen:
    """Give a description and a test for the records read from one file."""
    return f"the records read from {name} in {tail_path(source, FOLDER_PARTS)}", lambda record: record.source == source and name in record.files


def row_records(row: Any) -> list[Any]:
    """List the raw records that a row was made from."""
    if not isinstance(row, dict):
        return [row]
    found = [row.get("rec"), *(item.get("rec") for item in row.get("folded", ())), *row.get("more_recs", ())]
    return [record for record in found if record is not None]


def file_filter(records: Iterable[IdbRecord], source: str, name: str) -> Test:
    """Give a test for the rows that come from one file or from the blob files that its records use."""
    accepts = from_file(source, name)[1]
    blobs = {blob["path"] for record in records if accepts(record) for blob in record.blobs}
    return lambda row: any(accepts(record) for record in row_records(row)) or (isinstance(row, dict) and "rec" not in row and row.get("path") in blobs)


def row_files(row: Any) -> list[tuple[str, str]]:
    """List the files, with their sources, that a row's records were read from."""
    return sorted({(record.source, name) for record in row_records(row) for name in getattr(record, "files", ())})


FILTERS: dict[tuple[str, str], Callable[[str], Chosen]] = {
    ("raw", "manager"): lambda value: (f"the records of the data store {value}", lambda record: db_parts(record.database)[0] == value),
    ("raw", "database"): lambda value: (f"the records of the database {value}", lambda record: record.database == value),
    ("raw", "conversations"): lambda value: ("the conversation records", lambda record: store_key(record) == CONVERSATION_STORE),
    ("raw", "messages"): lambda value: ("the message records", lambda record: store_key(record) in MESSAGE_STORES),
    ("raw", "errors"): lambda value: ("the records that could not be decoded (the error is in the Value column)", lambda record: bool(record.error)),
    ("raw", "flag"): lambda value: (f"the records flagged “{value}”", lambda record: value in record.flags),
    ("raw", "blob_decoded"): lambda value: ("the values decoded from external blob files", lambda record: "blob-wrapped" in record.flags and not record.error),
    ("raw", "blob_failed"): lambda value: (
        "the records whose blob file is present but could not be decoded (the error is in the Value column)",
        lambda record: "blob-wrapped" in record.flags and "blob-missing" not in record.flags and bool(record.error),
    ),
    ("raw", "state"): lambda value: (f"the {value} records", lambda record: record.state == value),
    ("raw", "file"): lambda value: from_file(*value.split(FILE_SEPARATOR, 1)),
    ("raw", "newer_v8"): lambda value: (f"the records in a V8 format newer than {TESTED_V8}", lambda record: any(number > TESTED_V8 for number in v8_formats(record))),
    ("messages", "untimed"): lambda value: ("the messages without a time stamp", lambda row: not row["time"]),
    ("missing_threads", "all"): lambda value: ("all missing threads", lambda row: True),
}


def parts(url: str) -> tuple[str, str, str]:
    """Split a show: address into its scope, kind and value."""
    scope, kind, value = url.removeprefix(PREFIX).split("/", 2)
    return scope, kind, unquote(value)


def selection(url: str) -> tuple[str, str, Test]:
    """Give the scope, description and test for the records a show: address stands for."""
    scope, kind, value = parts(url)
    return (scope, *FILTERS[(scope, kind)](value))
