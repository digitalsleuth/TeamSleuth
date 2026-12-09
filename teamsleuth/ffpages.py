"""Finds Firefox IndexedDB rows in the pages of SQLite databases, including rows in freed space."""

import re
from collections.abc import Callable, Iterator, Sequence
from typing import Any, NamedTuple

from teamsleuth import checked
from teamsleuth.idbsqlite import SERIAL_BLOB, SERIAL_INTEGERS, SERIAL_ONE, SERIAL_ZERO, sqlite_varint

Lookup = Callable[[int], tuple[bytes | None, bool]]

INDEX_INTERIOR, INDEX_LEAF = 0x02, 0x0A
TABLE_INTERIOR, TABLE_LEAF = 0x05, 0x0D
TREE_PAGES = (INDEX_INTERIOR, INDEX_LEAF, TABLE_INTERIOR, TABLE_LEAF)
INTERIOR_PAGES = (INDEX_INTERIOR, TABLE_INTERIOR)
LEAF_HEADER_BYTES, INTERIOR_HEADER_BYTES = 8, 12
CHILD_BYTES = 4
FREEBLOCK_HEADER_BYTES = 4
POINTER_BYTES = 4
COLUMNS = 5
HEADER_START = re.compile(rb"(?=[\x06-\x14][\x01-\x06\x08\x09][" + re.escape(bytes(range(SERIAL_BLOB, 128, 2))) + rb"\x80-\xff])")
WHOLE_NUMBERS = (*SERIAL_INTEGERS, SERIAL_ZERO, SERIAL_ONE)
STORE_TYPES = (SERIAL_ONE, 1)
SHORT_KEY = (127 - SERIAL_BLOB) // 2
FRAGMENT_BYTES = 3


class Row(NamedTuple):
    store: int
    key: bytes
    data: object
    file_ids: str | None
    spilled: bool
    here: int
    proven: bool
    start: int
    end: int
    overlapped: bool = False


def _blob(kind: int) -> bool:
    """Tell whether a serial type is a blob."""
    return kind >= SERIAL_BLOB and not kind % 2


def _text(kind: int) -> bool:
    """Tell whether a serial type is text."""
    return kind > SERIAL_BLOB and bool(kind % 2)


def _width(kind: int) -> int:
    """Give the number of bytes a value of a serial type takes."""
    if kind in SERIAL_INTEGERS:
        return SERIAL_INTEGERS[kind]
    return (kind - SERIAL_BLOB) // 2 if kind >= SERIAL_BLOB else 0


def _written_varint(value: int) -> bytes:
    """Write a number as a SQLite varint."""
    found = [value & 0x7F]
    while value := value >> 7:
        found.append(0x80 | value & 0x7F)
    return bytes(reversed(found))


def _kept(total: int, usable: int) -> int:
    """Give how many bytes of a cell's payload stay on its page."""
    most = (usable - 12) * 64 // 255 - 23
    if total <= most:
        return total
    least = (usable - 12) * 32 // 255 - 23
    kept = least + (total - least) % (usable - POINTER_BYTES)
    return kept if kept <= most else least


def _fits(kinds: Sequence[int]) -> bool:
    """Tell whether five serial types fit the layout of a Firefox object data row."""
    store, key, index, files, data = kinds
    return store in WHOLE_NUMBERS and _blob(key) and (index == 0 or _blob(index)) and (files == 0 or _text(files)) and (data in WHOLE_NUMBERS or _blob(data))


def _header(page: bytes, start: int) -> tuple[list[int], int] | None:
    """Read a record header at a place; give its serial types and its end."""
    end = start + page[start]
    kinds: list[int] = []
    position = start + 1
    while position < end and len(kinds) <= COLUMNS:
        kind, position = sqlite_varint(page, position)
        kinds.append(kind)
    if len(kinds) != COLUMNS or position != end:
        return None
    return (kinds, end) if _fits(kinds) else None


def _shape(page: bytes, start: int) -> tuple[list[int], int, int] | None:
    """Check that a record header at a place is a whole, plausible row; give its types, body start and size."""
    try:
        found = _header(page, start)
    except IndexError:
        return None
    if found is None:
        return None
    kinds, body = found
    total = body - start + sum(map(_width, kinds))
    length = _written_varint(total)
    if total > checked.UNPACKED_LIMIT or start < len(length) or page[start - len(length) : start] != length:
        return None
    return kinds, body, total


def _holds_start(page: bytes, first: int, end: int) -> bool:
    """Tell whether another row seems to start between two places."""
    for match in HEADER_START.finditer(page, first):
        if match.start() >= end:
            break
        if _shape(page, match.start()):
            return True
    return False


def row_at(page: bytes, start: int, usable: int, lookup: Lookup) -> Row | None:
    """Read the row that starts at a place, if there is one."""
    found = _shape(page, start)
    return None if found is None else _read(page, start, *found, usable, lookup)


def _read(page: bytes, start: int, kinds: Sequence[int], body: int, total: int, usable: int, lookup: Lookup) -> Row | None:
    """Read a row's values, following its overflow pages."""
    try:
        kept = _kept(total, usable)
        spilled = kept < total
        end = start + kept + (POINTER_BYTES if spilled else 0)
        if end > usable:
            return None
        payload, proven = bytearray(page[start : start + kept]), True
        if spilled:
            following = int.from_bytes(page[start + kept : end], "big")
            seen: set[int] = set()
            while following and len(payload) < total and following not in seen:
                seen.add(following)
                further, sure = lookup(following)
                if further is None:
                    break
                proven &= sure
                payload += further[POINTER_BYTES : POINTER_BYTES + min(usable - POINTER_BYTES, total - len(payload))]
                following = int.from_bytes(further[:POINTER_BYTES], "big")
        if len(payload) != total:
            return None
        values: list[Any] = []
        position = body - start
        for kind in kinds:
            width = _width(kind)
            content = bytes(payload[position : position + width])
            if kind >= SERIAL_BLOB:
                values.append(content)
            elif kind in SERIAL_INTEGERS:
                values.append(int.from_bytes(content, "big", signed=True))
            else:
                values.append(None if kind == 0 else kind - SERIAL_ZERO)
            position += width
        store, key, _, files, data = values
        here = max(0, kept - (total - _width(kinds[-1]))) if isinstance(data, bytes) else 0
        return Row(store, key, data, None if files is None else files.decode("utf-8"), spilled, here, proven, start, end)
    except (IndexError, TypeError, UnicodeDecodeError):
        return None


def _freed_blocks(page: bytes) -> Iterator[tuple[int, int]]:
    """Give the start and size of each freed block of a page."""
    block = int.from_bytes(page[1:3], "big")
    seen: set[int] = set()
    while block and block not in seen and block + FREEBLOCK_HEADER_BYTES <= len(page):
        seen.add(block)
        yield block, int.from_bytes(page[block + 2 : block + 4], "big")
        block = int.from_bytes(page[block : block + 2], "big")


def _readings(page: bytes, block: int, size: int, usable: int, lookup: Lookup) -> Iterator[Row]:
    """Give the rows that can be read from a freed block, allowing for the bytes the block's header overwrote."""
    for lost in range(1, FREEBLOCK_HEADER_BYTES):
        length_bytes = FREEBLOCK_HEADER_BYTES - lost
        for store in STORE_TYPES if lost > 1 else (None,):
            kinds: list[int] = []
            position = block + FREEBLOCK_HEADER_BYTES
            try:
                for _ in range(COLUMNS + 1 - lost):
                    kind, position = sqlite_varint(page, position)
                    kinds.append(kind)
            except IndexError:
                continue
            if store is not None:
                kinds = [store, *kinds]
            if len(kinds) == COLUMNS:
                choices = [kinds]
            else:
                header = position - block - length_bytes
                rest = header + sum(map(_width, kinds))
                keys = (size - spare - length_bytes - rest for spare in range(FRAGMENT_BYTES + 1))
                choices = [[kinds[0], SERIAL_BLOB + 2 * length, *kinds[1:]] for length in keys if 0 < length <= SHORT_KEY]
            for choice in choices:
                header = 1 + sum(len(_written_varint(kind)) for kind in choice)
                total = header + sum(map(_width, choice))
                if position - header != block + length_bytes or len(_written_varint(total)) != length_bytes or not _fits(choice):
                    continue
                row = _read(page, block + length_bytes, choice, position, total, usable, lookup)
                if row and row.end <= block + size:
                    yield row


def freed(page: bytes, usable: int, lookup: Lookup) -> Iterator[list[Row]]:
    """Give the rows readable from freed blocks of an index page, one list per block."""
    if len(page) < INTERIOR_HEADER_BYTES or page[0] not in (INDEX_INTERIOR, INDEX_LEAF):
        return
    used, _ = _in_use(page)
    for block, size in _freed_blocks(page):
        found = [
            row._replace(overlapped=_holds_start(page, block + FREEBLOCK_HEADER_BYTES, row.end))
            for row in _readings(page, block, size, usable, lookup)
            if not any(used[block + FREEBLOCK_HEADER_BYTES : row.end])
        ]
        if found:
            yield found


def _in_use(page: bytes) -> tuple[bytearray, list[int]]:
    """Mark the bytes of a page that hold its header, pointers and freed block headers; list the cell starts."""
    used = bytearray(len(page))
    cells: list[int] = []
    if len(page) < INTERIOR_HEADER_BYTES or page[0] not in TREE_PAGES:
        return used, cells
    header = INTERIOR_HEADER_BYTES if page[0] in INTERIOR_PAGES else LEAF_HEADER_BYTES
    count = int.from_bytes(page[3:5], "big")
    listed = header + 2 * count
    if listed > len(page):
        return used, cells
    used[:listed] = b"\x01" * listed
    for block, _ in _freed_blocks(page):
        used[block : block + FREEBLOCK_HEADER_BYTES] = b"\x01" * FREEBLOCK_HEADER_BYTES
    if page[0] in (INDEX_INTERIOR, INDEX_LEAF):
        for place in range(count):
            position = int.from_bytes(page[header + 2 * place : header + 2 * place + 2], "big")
            try:
                cells.append(sqlite_varint(page, position + (CHILD_BYTES if page[0] == INDEX_INTERIOR else 0))[1])
            except IndexError:
                continue
    return used, cells


def rows(page: bytes, usable: int, lookup: Lookup) -> Iterator[tuple[Row, bool]]:
    """Give the rows of a page, and whether each was found through the page's cell pointers."""
    used, cells = _in_use(page)
    for start in sorted(set(cells)):
        if start < len(page) and (row := row_at(page, start, usable, lookup)):
            used[row.start : row.end] = b"\x01" * (row.end - row.start)
            yield row, True
    for match in HEADER_START.finditer(page):
        start = match.start()
        if used[start]:
            continue
        row = row_at(page, start, usable, lookup)
        if row and not any(used[row.start : row.end]):
            yield row._replace(overlapped=_holds_start(page, row.start + 1, row.end)), False
