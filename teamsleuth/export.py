import csv
import json
from pathlib import Path

from teamsleuth import sources, zone
from teamsleuth.columns import TABLES
from teamsleuth.idb import record_summary
from teamsleuth.render import cell
from teamsleuth.util import dumps, json_default

RECORD_FIELDS = ("source", "origin", "database", "store", "key_text", "state", "seq", "versions", "files", "flags", "error")


def write_csv(path, headers, rows):
    with open(path, "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(headers)
        for row in rows:
            writer.writerow([cell(value) for value in row])


def write_records(path, dumps_list):
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        for dump in dumps_list:
            for record in dump.records:
                entry = {name: getattr(record, name) for name in RECORD_FIELDS}
                entry.update(record_summary(record))
                handle.write(json.dumps(entry, ensure_ascii=False, default=json_default) + "\n")


def export_case(case, folder, hash_sources=False, progress=None):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    written = []
    steps = len(TABLES) + 3
    for number, (attribute, title, columns) in enumerate(TABLES, 1):
        if progress:
            progress(f"Writing {title}", number, steps)
        path = folder / f"{attribute}.csv"
        write_csv(path, [zone.title(item[0]) for item in columns], [[zone.convert(cell(row.get(item[1]))) for item in columns] for row in getattr(case, attribute)])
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
