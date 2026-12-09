"""Searches the source files of a case that are not parsed into tables: SQLite databases, text, LevelDB folders and other files."""

from __future__ import annotations

import sqlite3
import zlib
from collections.abc import Callable, Iterator, Sequence
from typing import Any

import snappy

from teamsleuth import discover, ldb, reading, sources
from teamsleuth.aliases import Cancel, Progress, Row
from teamsleuth.discover import Artifact
from teamsleuth.files import SqliteSnapshot, read_text, smart_value
from teamsleuth.gui.views import raw_search_text
from teamsleuth.idb import SNAPPY_VALUE_HEADER, check_cancel
from teamsleuth.matcher import Matcher
from teamsleuth.render import cell
from teamsleuth.schema import unread_lines
from teamsleuth.util import human_size, read_varint

BINARY_LIMIT = 64 * 1024 * 1024
GZIP_START = b"\x1f\x8b"
NESTING_LIMIT = 100
BLOB_TEXT_LIMIT = 64 * 1024
CHECK_EVERY = 2000
EXCERPTS = 10
OFFSETS_SHOWN = 20
VALUE_LIMIT = 2000
ITEM_VALUES = 4
SNIPPET_BEFORE = 40
SNIPPET_AFTER = 90


Add = Callable[[Row], bool]


def snippet(text: str, matcher: Matcher, start: int | None = None) -> str:
    """Give the part of a text around a match, on one line."""
    if start is None:
        start = matcher.first(text)[0]
    begin, end = max(0, start - SNIPPET_BEFORE), min(len(text), start + SNIPPET_AFTER)
    return ("…" if begin else "") + " ".join(text[begin:end].split()) + ("…" if end < len(text) else "")


def value_text(column: str, value: Any) -> str:
    """Give the text of a database value, or an empty text for a large blob."""
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace") if len(value) <= BLOB_TEXT_LIMIT else ""
    return cell(smart_value(column, value))


def binary_values(value: Any, name: str = "value", depth: int = 0) -> Iterator[tuple[str, bytes]]:
    """Give the name and bytes of each non-empty binary value inside a decoded value."""
    if isinstance(value, (bytes, bytearray)):
        if value:
            yield name, bytes(value)
    elif depth < NESTING_LIMIT:
        if isinstance(value, dict):
            for key, item in value.items():
                yield from binary_values(item, f"{name}.{key}", depth + 1)
        elif isinstance(value, (list, tuple, set, frozenset)):
            for number, item in enumerate(value):
                yield from binary_values(item, f"{name}[{number}]", depth + 1)


def _unpacked(data: bytes) -> tuple[bytes, str] | None:
    """Unpack Snappy or gzip data; give the unpacked bytes and the kind of packing, or None."""
    try:
        if data.startswith(SNAPPY_VALUE_HEADER):
            packed = data[len(SNAPPY_VALUE_HEADER) :]
            return (snappy.decompress(packed), "Snappy") if read_varint(packed, 0)[0] <= BINARY_LIMIT else None  # type: ignore[operator]
        if data.startswith(GZIP_START):
            return zlib.decompressobj(zlib.MAX_WBITS | 16).decompress(data, BINARY_LIMIT), "gzip"
    except Exception:
        return None
    return None


def _around(data: bytes, offset: int, matcher: Matcher) -> str:
    """Give the printable text around a byte offset, read as UTF-16 or UTF-8."""
    wide = data[offset + 1 : offset + 8 : 2].count(0) >= 3
    start = max(0, offset - SNIPPET_BEFORE * (2 if wide else 1))
    if wide:
        start += (offset - start) % 2
    piece = data[start : offset + SNIPPET_AFTER * (2 if wide else 1)]
    text = piece.decode("utf-16-le" if wide else "utf-8", "replace")
    if not wide and not matcher.combined.search(text):
        text = piece.decode("latin-1")
    return " ".join("".join(char if char.isprintable() or char.isspace() else "·" for char in text).split())


def _found(data: bytes, matcher: Matcher) -> tuple[list[int], list[str]] | None:
    """Give the byte offsets of the matches in some data with the text around them, or None."""
    offsets = matcher.byte_offsets(data, OFFSETS_SHOWN)
    if offsets:
        return offsets, [_around(data, offset, matcher) for offset in offsets[:EXCERPTS]]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    starts = [start for start, _ in matcher.spans(text, EXCERPTS)] if matcher.matches(text) else []
    return ([len(text[:start].encode("utf-8")) for start in starts], [snippet(text, matcher, start) for start in starts]) if starts else None


def search_bytes(data: bytes, matcher: Matcher) -> tuple[list[int], list[str], str] | None:
    """Search some bytes, unpacked first if packed; give the offsets, the excerpts and the kind of packing, or None."""
    data = data[:BINARY_LIMIT]
    inner = _unpacked(data)
    if inner and (found := _found(inner[0], matcher)):
        return (*found, inner[1])
    if found := _found(data, matcher):
        return (*found, "")
    return None


def where_found(offsets: Sequence[int], packing: str) -> str:
    """Say where a match was found."""
    return f"at byte {offsets[0]:,}" + (f" of the {packing}-unpacked data" if packing else "")


def hit_of(number: int, kind: str, item: str, context: str, match: str, **extra: Any) -> Row:
    """Build a search hit for a source file."""
    return {"key": None, "scope": "other", "index": number, "type": kind, "time": "", "who": "", "item": item, "context": context, "match": match, "state": "", **extra}


def sqlite_hits(number: int, artifact: Artifact, matcher: Matcher, add: Add, cancel: Cancel) -> bool:
    """Search every table of a SQLite database; give False when the search was stopped."""
    snapshot = SqliteSnapshot(artifact.path)
    try:
        for table, _count in snapshot.tables():
            check_cancel(cancel)
            quoted = table.replace('"', '""')
            try:
                cursor = snapshot.connection.execute(f'SELECT * FROM "{quoted}"')
                columns = [column[0] for column in cursor.description]
                for position, row in enumerate(cursor):
                    if position % CHECK_EVERY == 0:
                        check_cancel(cancel)
                    values = [value_text(column, value) for column, value in zip(columns, row)]
                    if not matcher.matches(" ".join(values)):
                        continue
                    where = next((name for name, value in zip(columns, values) if matcher.combined.search(value)), "")
                    shown = [value[:VALUE_LIMIT] for value in values]
                    hit = hit_of(
                        number,
                        "SQLite row",
                        " | ".join(value for value in shown if value)[:200] if any(shown) else "(empty row)",
                        f"{artifact.rel} › {table}",
                        f"{where}: {snippet(values[columns.index(where)], matcher)}" if where else snippet(" ".join(values), matcher),
                        pairs=list(zip(columns, shown)),
                        target=table,
                    )
                    if not add(hit):
                        return False
            except sqlite3.Error:
                continue
    finally:
        snapshot.close()
    return True


def text_hit(number: int, artifact: Artifact, matcher: Matcher, add: Add) -> bool:
    """Search a JSON or text file; give False when the search was stopped."""
    text = read_text(artifact.path)
    if not matcher.matches(text):
        return True
    starts = [start for start, _ in matcher.spans(text, EXCERPTS)]
    count = matcher.count(text)
    if not starts:
        return True
    return add(hit_of(number, artifact.label, artifact.rel, human_size(artifact.size), f"{count:,} {'match' if count == 1 else 'matches'}: {snippet(text, matcher, starts[0])}", excerpts=[snippet(text, matcher, start) for start in starts]))


def leveldb_hits(number: int, artifact: Artifact, matcher: Matcher, add: Add, cancel: Cancel, partial: list[tuple[str, Any]]) -> bool:
    """Search the records of a LevelDB folder; partial collects the folders that could not be read in full."""
    dump = ldb.load_leveldb(sources.resolve_folder(artifact.path), ldb.KIND_GENERIC, cancel=cancel)
    problems = unread_lines(dump)
    if problems:
        partial.append((artifact.rel, problems))
    for position, record in enumerate(dump.records):
        if position % CHECK_EVERY == 0:
            check_cancel(cancel)
        text = raw_search_text(record)
        if matcher.matches(text):
            hit = hit_of(number, "Other LevelDB record", f"{record.database} / {record.store} / {record.key_text}", artifact.rel, f"Record: {snippet(text, matcher)}", record=record)
            hit["state"] = record.state
            if not add(hit):
                return False
    return True


def binary_hit(number: int, artifact: Artifact, matcher: Matcher, add: Add) -> bool:
    """Search the bytes of any other file; give False when the search was stopped."""
    if artifact.size > BINARY_LIMIT:
        return True
    with reading.whole(sources.resolve(artifact.path)) as handle:
        data = handle.read(BINARY_LIMIT)
    offsets = matcher.byte_offsets(data, OFFSETS_SHOWN)
    if not offsets:
        return True
    return add(
        hit_of(
            number,
            "Other file (bytes)",
            artifact.rel,
            human_size(artifact.size),
            f"first found at offset 0x{offsets[0]:x}" + (f" (and {len(offsets) - 1} more shown in the details)" if len(offsets) > 1 else ""),
            pairs=[("File", artifact.path), ("Size", f"{artifact.size:,} bytes"), ("Offsets (hex)", ", ".join(f"0x{offset:x}" for offset in offsets))],
        )
    )


def search_artifacts(artifacts: Sequence[Artifact], matcher: Matcher, add: Add, progress: Progress, cancel: Cancel, partial: list[tuple[str, Any]] | None = None) -> bool:
    """Search the source files of a case that are not parsed into tables; give False when the search was stopped."""
    partial = [] if partial is None else partial
    chosen = [
        (number, item)
        for number, item in enumerate(artifacts)
        if item.kind in (discover.KIND_SQLITE, discover.KIND_JSON, discover.KIND_TEXT, ldb.KIND_GENERIC) or (item.kind == discover.KIND_OTHER and sources.is_file(item.path))
    ]
    for step, (number, item) in enumerate(chosen):
        check_cancel(cancel)
        progress(f"Searching {item.rel}", step, len(chosen))
        try:
            if item.kind == discover.KIND_SQLITE:
                more = sqlite_hits(number, item, matcher, add, cancel)
            elif item.kind in (discover.KIND_JSON, discover.KIND_TEXT):
                more = text_hit(number, item, matcher, add)
            elif item.kind == ldb.KIND_GENERIC:
                more = leveldb_hits(number, item, matcher, add, cancel, partial)
            else:
                more = binary_hit(number, item, matcher, add)
        except (OSError, sqlite3.Error, ValueError):
            continue
        if not more:
            return False
    return True
