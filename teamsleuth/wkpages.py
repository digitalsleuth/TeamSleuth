"""Finds Safari IndexedDB rows in the pages of SQLite databases, including rows in unused space."""

import re
from collections.abc import Iterator
from typing import Any

from teamsleuth import checked
from teamsleuth.ffpages import FREEBLOCK_HEADER_BYTES, TABLE_LEAF, Lookup, _freed_blocks, _written_varint
from teamsleuth.idbsqlite import SERIAL_BLOB, SERIAL_INTEGERS, SERIAL_ONE, SERIAL_ZERO, page_rows, sqlite_varint

COLUMNS = 4
FRAGMENT_BYTES = 3
ROWID_BYTES = 4
STORE_TYPES = (1, SERIAL_ONE)
HEADER_START = re.compile(rb"(?=[\x05-\x0c][\x01-\x06\x08\x09])")
Found = tuple[int, bytes, bytes]


def _width(kind: int) -> int:
    """Give the number of bytes a value of a serial type takes."""
    return SERIAL_INTEGERS.get(kind) or ((kind - SERIAL_BLOB) // 2 if kind >= SERIAL_BLOB else 0)


def read_row(payload: bytes) -> Found | None:
    """Read a row in the layout of Safari's records table, or give None."""
    try:
        header, position = sqlite_varint(payload, 0)
        kinds: list[int] = []
        while position < header and len(kinds) <= COLUMNS:
            kind, position = sqlite_varint(payload, position)
            kinds.append(kind)
    except IndexError:
        return None
    if len(kinds) != COLUMNS or position != header or kinds[3] != 0 or kinds[1] < SERIAL_BLOB or kinds[2] < SERIAL_BLOB:
        return None
    if kinds[0] not in (*SERIAL_INTEGERS, SERIAL_ZERO, SERIAL_ONE) or header + sum(map(_width, kinds)) != len(payload):
        return None
    wide = _width(kinds[0])
    store = int.from_bytes(payload[header : header + wide], "big", signed=True) if wide else kinds[0] - SERIAL_ZERO
    start = header + wide
    return store, payload[start : start + _width(kinds[1])], payload[start + _width(kinds[1]) :]


def _types(page: bytes, position: int, count: int) -> list[int] | None:
    """Read serial types at a place, or give None if the page ends first."""
    found: list[int] = []
    try:
        for _ in range(count):
            kind, position = sqlite_varint(page, position)
            found.append(kind)
    except IndexError:
        return None
    return found


def intact(page: bytes, usable: int) -> Iterator[Found]:
    """Give the rows whose cell is whole in the page, found by their record headers rather than by the page's pointers."""
    for match in HEADER_START.finditer(page):
        start = match.start()
        try:
            header = page[start]
            if (kinds := _types(page, start + 1, COLUMNS)) is None:
                continue
            total = header + sum(map(_width, kinds))
            if total > usable - 35 or total > checked.UNPACKED_LIMIT or start + total > len(page):
                continue
            wanted = _written_varint(total)
            if any(page[start - width - len(wanted) : start - width] == wanted for width in range(1, ROWID_BYTES) if start - width - len(wanted) >= 0) and (row := read_row(page[start : start + total])):
                yield row
        except IndexError:
            continue


def _candidates(page: bytes, block: int, size: int, usable: int) -> Iterator[Found]:
    """Give the rows a freed block can be read as, allowing for the first four bytes its header overwrote."""
    for rowid in range(1, ROWID_BYTES):
        for length in (1, 2):
            for spare in range(FRAGMENT_BYTES + 1):
                total = size - length - rowid - spare
                if total <= 0 or total > usable - 35 or len(_written_varint(total)) != length:
                    continue
                lost = max(0, FREEBLOCK_HEADER_BYTES - length - rowid)
                start = block + max(length + rowid, FREEBLOCK_HEADER_BYTES)
                if lost > 2 or start + total - lost > block + size:
                    continue
                for first in STORE_TYPES if lost == 2 else (None,):
                    payload = _payload(page, start, total, lost, first)
                    if payload is not None and (row := read_row(payload)):
                        yield row


def _payload(page: bytes, start: int, total: int, lost: int, first: int | None) -> bytes | None:
    """Rebuild a record from what follows the bytes of its start that a freed block's header overwrote."""
    if lost == 0:
        return page[start : start + total]
    seen = _types(page, start, COLUMNS - (1 if lost == 2 else 0))
    if seen is None:
        return None
    kinds = [first, *seen] if first is not None else seen
    head = bytes([1 + sum(len(_written_varint(kind)) for kind in kinds if kind is not None)])
    return head + (_written_varint(first) if first is not None else b"") + page[start : start + total - lost]


def freed(page: bytes, usable: int) -> Iterator[list[Found]]:
    """Give the rows readable from the freed blocks of a table page, one list per block."""
    if len(page) < FREEBLOCK_HEADER_BYTES or page[0] != TABLE_LEAF:
        return
    for block, size in _freed_blocks(page):
        found = sorted(set(_candidates(page, block, size, usable)))
        if found:
            yield found


def listed(page: bytes, usable: int, lookup: Lookup) -> Iterator[tuple[Any, ...]]:
    """Give the rows of a page by its cell pointers, as (row id, store, key, value, proven)."""
    yield from page_rows(page, usable, lookup, read_row)
