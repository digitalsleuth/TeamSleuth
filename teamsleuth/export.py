"""Writes a case's tables, raw records and inventory as CSV and JSON files."""

from __future__ import annotations

import csv
import json
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from teamsleuth import sources, zone
from teamsleuth.aliases import Progress
from teamsleuth.columns import SOURCE_COLUMN, TABLES
from teamsleuth.idb import record_summary, shown_state
from teamsleuth.render import cell
from teamsleuth.util import dumps, json_default

if TYPE_CHECKING:
    from teamsleuth.idb import IdbDump
    from teamsleuth.teamsbase import TeamsCase

RECORD_FIELDS = ("source", "origin", "database", "store", "key_text", "state", "seq", "versions", "files", "flags", "error")


def write_csv(path: str | Path, headers: list[str], rows: Iterable[Iterable[Any]]) -> None:
    """Write rows to a CSV file that Excel opens correctly."""
    with open(path, "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(headers)
        for row in rows:
            writer.writerow([cell(value) for value in row])


def write_records(path: str | Path, dumps_list: list[IdbDump]) -> None:
    """Write every raw record as one JSON line."""
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        for dump in dumps_list:
            for record in dump.records:
                entry = {name: getattr(record, name) for name in RECORD_FIELDS}
                entry.update(record_summary(record))
                handle.write(json.dumps(entry, ensure_ascii=False, default=json_default) + "\n")


def export_case(case: TeamsCase, folder: str | Path, hash_sources: bool = False, progress: Progress | None = None) -> list[Path]:
    """Write all tables, raw records, the inventory and case details to a folder; return the files written."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    written = []
    steps = len(TABLES) + 3
    for number, (attribute, title, columns) in enumerate(TABLES, 1):
        columns = [SOURCE_COLUMN, *columns] if case.accounts else columns
        if progress:
            progress(f"Writing {title}", number, steps)
        path = folder / f"{attribute}.csv"
        write_csv(path, [zone.title(item[0]) for item in columns], [[shown_state(row) if item[1] == "state" else zone.convert(cell(row.get(item[1]))) for item in columns] for row in getattr(case, attribute)])
        written.append(path)
    if progress:
        progress("Writing raw records", len(TABLES) + 1, steps)
    path = folder / "raw_records.jsonl"
    write_records(path, case.dumps)
    written.append(path)
    if progress:
        progress("Writing artifact inventory", len(TABLES) + 2, steps)
    path = folder / "artifacts.csv"
    headers = ["Type", "Path", "Size", "Note"] + (["SHA-256"] if hash_sources else [])
    rows = []
    for item in case.artifacts:
        line = [item.label, item.rel, item.size, item.note]
        if hash_sources:
            line.append(sources.sha256(item.path))
        rows.append(line)
    write_csv(path, headers, rows)
    written.append(path)
    path = folder / "case_info.json"
    path.write_text(dumps({"time_zone": zone.name(), "info": case.info, "counts": {name: len(getattr(case, name)) for name, _, _ in TABLES}}), encoding="utf-8", newline="\n")
    written.append(path)
    if progress:
        progress("Done", steps, steps)
    return written
