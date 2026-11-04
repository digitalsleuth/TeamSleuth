import sqlite3

from teamsleuth import discover, ldb, sources
from teamsleuth.files import SqliteSnapshot, read_text, smart_value
from teamsleuth.gui.views import raw_search_text
from teamsleuth.idb import check_cancel
from teamsleuth.render import cell
from teamsleuth.util import human_size

BINARY_LIMIT = 64 * 1024 * 1024
BLOB_TEXT_LIMIT = 64 * 1024
CHECK_EVERY = 2000
EXCERPTS = 10
OFFSETS_SHOWN = 20
VALUE_LIMIT = 2000
ITEM_VALUES = 4
SNIPPET_BEFORE = 40
SNIPPET_AFTER = 90


def snippet(text, matcher, start=None):
    if start is None:
        start = matcher.first(text)[0]
    begin, end = max(0, start - SNIPPET_BEFORE), min(len(text), start + SNIPPET_AFTER)
    return ("…" if begin else "") + " ".join(text[begin:end].split()) + ("…" if end < len(text) else "")


def value_text(column, value):
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace") if len(value) <= BLOB_TEXT_LIMIT else ""
    return cell(smart_value(column, value))


def hit_of(number, kind, item, context, match, **extra):
    return {"key": None, "scope": "other", "index": number, "type": kind, "time": "", "who": "", "item": item, "context": context, "match": match, "state": "", **extra}


def sqlite_hits(number, artifact, matcher, add, cancel):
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


def text_hit(number, artifact, matcher, add):
    text = read_text(artifact.path)
    if not matcher.matches(text):
        return True
    starts = [start for start, _ in matcher.spans(text, EXCERPTS)]
    count = matcher.count(text)
    if not starts:
        return True
    return add(hit_of(number, artifact.label, artifact.rel, human_size(artifact.size), f"{count:,} {'match' if count == 1 else 'matches'}: {snippet(text, matcher, starts[0])}", excerpts=[snippet(text, matcher, start) for start in starts]))


def leveldb_hits(number, artifact, matcher, add, cancel):
    dump = ldb.load_leveldb(sources.resolve_folder(artifact.path), ldb.KIND_GENERIC, cancel=cancel)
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


def binary_hit(number, artifact, matcher, add):
    if artifact.size > BINARY_LIMIT:
        return True
    with open(sources.resolve(artifact.path), "rb") as handle:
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


def search_artifacts(artifacts, matcher, add, progress, cancel):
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
                more = leveldb_hits(number, item, matcher, add, cancel)
            else:
                more = binary_hit(number, item, matcher, add)
        except (OSError, sqlite3.Error, ValueError):
            continue
        if not more:
            return False
    return True
