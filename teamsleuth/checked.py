"""Reads LevelDB log and table files with their checksums verified, and says what failed."""

import io
import struct
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import cramjam
from dfindexeddb.leveldb import definitions, ldb, log, utils

from teamsleuth import reading

Check = Callable[[], None]
Problems = Counter[str]
Outcome = tuple[list[Any], list[Any], str]

FULL = 0xFFFFFFFF
POLYNOMIAL = 0x82F63B78
MASK_DELTA = 0xA282EAD8
TRAILER = 5
FRAME_LIMIT = 65536
FRAME_CHECKSUM = slice(14, 18)
COMPRESSION_TYPES = (0, 1, 2)
LOG_BLOCK = 32768
LOG_HEADER = struct.Struct("<IHB")
RECORD_FULL, RECORD_FIRST, RECORD_MIDDLE, RECORD_LAST = 1, 2, 3, 4
CHECKSUM_KEY = "Database checksums"
CHECKED = (
    "Checked: each LevelDB log record and table data block was verified as it was read. What could be decoded from data that failed is marked unverified and never changes the state of other records; "
    "the files concerned are listed under “Source files that could not be read”."
)
NOT_CHECKED = "Not checked: this case was parsed by an earlier version, which did not verify database checksums. Parse the source folders again to check them."
UNPACKED_LIMIT = 256 * 1024 * 1024
SHOWN_UNVERIFIED = "record(s) decoded from data that failed are shown as unverified"
BAD_RECORD = "log record(s) failed their checksum"
BAD_LENGTH = "log record(s) gave an impossible length, so the rest of their 32 KB block was left out"
SKIPPED_REST = "time(s) the rest of a 32 KB block was left out because it could not be followed after a failed record"
ZEROED = "zeroed record header(s) had data after them in the same 32 KB block, which was left out"
CUT_SHORT = "unfinished record(s) at the end of the file were left out"
BROKEN = "part(s) of records split over several blocks could not be put together and were left out"
UNKNOWN_TYPE = "log record(s) of an unknown type were left out"
BAD_BATCH = "log record(s) passed their checksum but could not be decoded"
OUT_OF_ORDER = "later record(s) were left out because their sequence numbers do not follow those before the damage"
BAD_BLOCK = "data block(s) failed their checksum"
UNDECODED_BLOCK = "data block(s) passed their checksum but could not be decoded"
NO_END_MARKER = "the end marker of the table file is missing"
NO_FOOTER_INDEX = "the index at the end of the table file cannot be read"
BAD_INDEX = "the index at the end of the table file fails its checksum"
NO_INDEX_REASONS = {False: NO_END_MARKER, True: NO_FOOTER_INDEX}
NOTHING_READ = "no data blocks were read: a block cannot be shown to belong to this file without an index that can be read"
NOTHING_DECODED = "nothing could be decoded from the data that failed"


def unmask(stored: int) -> int:
    """Undo the masking LevelDB applies to a stored checksum."""
    rotated = (stored - MASK_DELTA) & FULL
    return ((rotated >> 17) | (rotated << 15)) & FULL


def _times(matrix: list[int], vector: int) -> int:
    """Multiply a bit vector by a matrix over GF(2)."""
    total, row = 0, 0
    while vector:
        if vector & 1:
            total ^= matrix[row]
        vector >>= 1
        row += 1
    return total


def _squared(matrix: list[int]) -> list[int]:
    """Square a matrix over GF(2)."""
    return [_times(matrix, row) for row in matrix]


def combine(first: int, second: int, length: int) -> int:
    """Combine the CRC-32C of a piece with that of the piece after it, given the second piece's length."""
    one_bit = [POLYNOMIAL, *(1 << bit for bit in range(31))]
    power = _squared(_squared(_squared(one_bit)))
    while length:
        if length & 1:
            first = _times(power, first)
        length >>= 1
        power = _squared(power)
    return first ^ second


def crc32c(data: bytes) -> int:
    """Give the CRC-32C of data, worked out with the Snappy framing checksum."""
    total = 0
    for start in range(0, len(data), FRAME_LIMIT):
        piece = bytes(data[start : start + FRAME_LIMIT])
        found = unmask(int.from_bytes(bytes(cramjam.snappy.compress(piece))[FRAME_CHECKSUM], "little"))
        total = combine(total, found, len(piece)) if start else found
    return total


def matches(covered: bytes, stored: int) -> bool:
    """Tell whether data has the checksum that is stored for it."""
    return crc32c(covered) == unmask(stored)


def _record_at(block: bytes, position: int) -> tuple[int, int, int] | None:
    """Read a log record's header; give its stored checksum, type and end, or None if it does not fit."""
    if len(block) - position < LOG_HEADER.size:
        return None
    stored, length, kind = LOG_HEADER.unpack_from(block, position)
    end = position + LOG_HEADER.size + length
    if end > len(block) or not (length or kind):
        return None
    return stored, kind, end


def _passes(block: bytes, position: int) -> bool:
    """Tell whether the log record at a place passes its checksum."""
    found: Any = _record_at(block, position)
    return bool(found) and matches(block[position + LOG_HEADER.size - 1 : found[2]], found[0])


def log_payloads(data: bytes, problems: Problems, check: Check = lambda: None) -> Iterator[tuple[int, bytes, bool]]:
    """Give the payloads of a log file's records, joined across blocks, each with its offset and whether it passed."""
    pending: bytearray | None = None
    offset, sound = 0, True
    for start in range(0, len(data), LOG_BLOCK):
        check()
        block, position = data[start : start + LOG_BLOCK], 0
        last_block = start + LOG_BLOCK >= len(data)
        while len(block) - position >= LOG_HEADER.size:
            stored, length, kind = LOG_HEADER.unpack_from(block, position)
            if not (length or kind):
                if any(block[position:]):
                    problems[ZEROED] += 1
                    pending = None
                break
            end = position + LOG_HEADER.size + length
            if end > len(block):
                problems[CUT_SHORT if last_block and len(block) < LOG_BLOCK else BAD_LENGTH] += 1
                pending = None
                break
            passed = matches(block[position + LOG_HEADER.size - 1 : end], stored)
            body, here = block[position + LOG_HEADER.size : end], start + position + LOG_HEADER.size
            position, lost = end, False
            if not passed:
                problems[BAD_RECORD] += 1
                if not _passes(block, end):
                    position, lost = len(block), any(block[end:])
                    problems[SKIPPED_REST] += lost
            if kind in (RECORD_FULL, RECORD_FIRST):
                if pending is not None:
                    problems[BROKEN] += 1
                pending, offset, sound = bytearray(body), here, passed
            elif kind in (RECORD_MIDDLE, RECORD_LAST):
                if pending is None:
                    problems[BROKEN] += 1
                    continue
                pending.extend(body)
                sound = sound and passed
            else:
                problems[UNKNOWN_TYPE] += 1
                pending = None
                continue
            if kind in (RECORD_FULL, RECORD_LAST):
                yield offset, bytes(pending), sound
                pending = None
            elif lost:
                pending = None
        else:
            if last_block and len(block) < LOG_BLOCK and any(block[position:]):
                problems[CUT_SHORT] += 1
    if pending is not None:
        problems[CUT_SHORT] += 1


def describe(problems: dict[str, int]) -> str:
    """Write the problems found as text."""
    return "; ".join(f"{count:,} {text}" for text, count in problems.items() if count)


def _decodable_entries(payload: bytes, offset: int) -> list[Any]:
    """Decode as many entries as possible from a payload that failed its checksum."""
    decoder, found = utils.LevelDBDecoder(io.BytesIO(payload)), []
    try:
        first = decoder.DecodeUint64()[1]
        for number in range(decoder.DecodeUint32()[1]):
            found.append(log.ParsedInternalKey.FromDecoder(decoder, offset, first + number))
    except Exception:
        pass
    return found


def _outcome(unverified: list[Any]) -> str:
    """Say what was decoded from data that failed."""
    return f"{len(unverified):,} {SHOWN_UNVERIFIED}" if unverified else NOTHING_DECODED


def read_log(path: str | Path, check: Check = lambda: None) -> Outcome:
    """Read a log file; give its verified records, its unverified ones and a note of the problems."""
    problems: Problems = Counter()
    records: list[Any] = []
    unverified: list[Any] = []
    highest = -1
    for offset, payload, sound in log_payloads(reading.read_bytes(path), problems, check):
        if not sound:
            unverified += _decodable_entries(payload, offset)
            continue
        try:
            batch = log.WriteBatch.FromBytes(payload, base_offset=offset)
        except Exception:
            problems[BAD_BATCH] += 1
            continue
        if problems and batch.sequence_number <= highest:
            problems[OUT_OF_ORDER] += batch.count
            continue
        highest = max(highest, batch.sequence_number + batch.count - 1)
        records += batch.records
    if not problems:
        return records, unverified, ""
    outcome = f"; {_outcome(unverified)}" if problems[BAD_RECORD] else ""
    return records, unverified, f"checksum and structure check: {describe(problems)}{outcome}"


def _handle(value: bytes) -> tuple[int, int]:
    """Read a block handle: the block's offset and length."""
    decoder = utils.LevelDBDecoder(io.BytesIO(value))
    return decoder.DecodeUint64Varint()[1], decoder.DecodeUint64Varint()[1]


def _block_passes(data: bytes, start: int, length: int) -> bool:
    """Tell whether a table block passes its checksum."""
    end = start + length + 1
    return start >= 0 and end + 4 <= len(data) and matches(data[start:end], int.from_bytes(data[end : end + 4], "little"))


def listed_blocks(data: bytes) -> tuple[list[tuple[int, int]] | None, bool]:
    """List the data blocks a table's index names, and say whether the index passes its checksum."""
    try:
        if not data.endswith(definitions.TABLE_MAGIC):
            return None, False
        footer = io.BytesIO(data[-definitions.TABLE_FOOTER_SIZE :])
        ldb.BlockHandle.FromStream(footer)
        index = ldb.BlockHandle.FromStream(footer).Load(io.BytesIO(data))
        return [_handle(record.value) for record in index.GetRecords()], _block_passes(data, index.block_offset, index.length)
    except Exception:
        return None, False


def _block_records(data: bytes, start: int, length: int, found: list[Any]) -> None:
    """Add the records of a table block to a list; raise if the block cannot be decoded."""
    kind = data[start + length]
    if kind not in COMPRESSION_TYPES:
        raise ValueError("unknown compression type")
    if kind == definitions.BlockCompressionType.SNAPPY and utils.LevelDBDecoder(io.BytesIO(data[start : start + length])).DecodeUint64Varint()[1] > UNPACKED_LIMIT:
        raise ValueError("the block claims an impossible size")
    for record in ldb.Block(start, start, length, data[start : start + length], data[start + length : start + length + TRAILER]).GetRecords():
        found.append(record)


def read_table(path: str | Path, check: Check = lambda: None) -> Outcome:
    """Read a table file; give its verified records, its unverified ones and a note of the problems."""
    data = reading.read_bytes(path)
    listed, index_passes = listed_blocks(data)
    if listed is None:
        return [], [], f"{NO_INDEX_REASONS[data.endswith(definitions.TABLE_MAGIC)]}; {NOTHING_READ}"
    records: list[Any] = []
    unverified: list[Any] = []
    failed, undecoded = 0, 0
    for start, length in listed:
        check()
        passes = _block_passes(data, start, length)
        found: list[Any] = []
        failed += not passes
        try:
            _block_records(data, start, length, found)
        except Exception:
            undecoded += passes
            if passes:
                continue
        (records if passes and index_passes else unverified).extend(found)
    if index_passes and not (failed or undecoded):
        return records, unverified, ""
    said = [
        "" if index_passes else f"{BAD_INDEX}, so everything from the blocks it lists is unverified",
        describe({BAD_BLOCK: failed, UNDECODED_BLOCK: undecoded}),
        f"{len(listed) - failed - undecoded:,} of {len(listed):,} data blocks passed",
        _outcome(unverified) if failed or not index_passes else "",
    ]
    return records, unverified, f"checksum and structure check: {'; '.join(filter(None, said))}"


def read(path: str | Path, check: Check = lambda: None) -> Outcome:
    """Read a LevelDB log or table file."""
    return (read_log if Path(path).suffix == ".log" else read_table)(path, check)


def manifest_problems(path: str | Path) -> str:
    """Check a manifest file's records and describe the problems found."""
    problems: Problems = Counter()
    for _ in log_payloads(reading.read_bytes(path), problems):
        pass
    return describe(problems)
