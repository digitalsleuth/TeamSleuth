from dataclasses import dataclass, replace

from teamsleuth import log
from teamsleuth.casefile import ROW_TABLES
from teamsleuth.columns import TABLES
from teamsleuth.idb import IdbRecord
from teamsleuth.teams import build_directory, teams_records

DELETE, EXPORT = "delete", "export"
RAW, BLOBS, INVENTORY = "raw", "blobs", "inventory"
SCOPES = (*ROW_TABLES, RAW, BLOBS, INVENTORY)
TITLES = {attribute: title for attribute, title, _ in TABLES} | {RAW: "Raw records", BLOBS: "Blobs", INVENTORY: "Inventory", "log_files": "Log files"}
TAG_FORMAT = 1


def parse_key(key):
    scope, _, index = key.rpartition(":")
    return scope, int(index)


def matching_keys(items, names, match_all):
    names = set(names)
    if not names:
        return set()
    return {key for key, tags in items.items() if (names <= set(tags) if match_all else not names.isdisjoint(tags))}


def collections(case):
    lists = {scope: getattr(case, scope) for scope in ROW_TABLES}
    lists[RAW] = [record for dump in case.dumps for record in dump.records]
    lists[BLOBS] = [blob for dump in case.dumps for blob in dump.blob_files]
    lists[INVENTORY] = case.artifacts
    return lists


def rec_of(row):
    return row.get("rec") if isinstance(row, dict) else None


def scrub(value, dead):
    if isinstance(value, IdbRecord):
        return None if id(value) in dead else value
    if isinstance(value, dict):
        items = {key: scrub(item, dead) for key, item in value.items()}
        return value if all(items[key] is value[key] for key in items) else items
    if isinstance(value, (list, tuple)):
        items = [scrub(item, dead) for item in value]
        if all(new is old for new, old in zip(items, value)):
            return value
        return items if isinstance(value, list) else tuple(items)
    return value


def references(value, dead):
    if isinstance(value, IdbRecord):
        return int(id(value) in dead)
    if isinstance(value, dict):
        return sum(references(item, dead) for item in value.values())
    if isinstance(value, (list, tuple)):
        return sum(references(item, dead) for item in value)
    return 0


@dataclass
class Plan:
    mode: str
    chosen: dict
    drop: dict
    dead: set
    names: tuple = ()
    match_all: bool = False

    def total(self):
        return sum(len(indices) for indices in self.chosen.values())

    def lines(self, size_of):
        result = []
        for scope in SCOPES:
            picked = len(self.chosen[scope])
            affected = len(self.drop[scope]) if self.mode == DELETE else size_of[scope] - len(self.drop[scope])
            if picked or affected - picked:
                result.append((TITLES[scope], picked, affected - picked))
        return result


def plan(case, keys, mode, names=(), match_all=False, include_messages=False, include_records=False):
    lists = collections(case)
    chosen = {scope: set() for scope in SCOPES}
    for key in keys:
        scope, index = parse_key(key)
        if scope in chosen and index < len(lists[scope]):
            chosen[scope].add(index)
    records = lists[RAW]
    if mode == DELETE:
        drop = {scope: set(indices) for scope, indices in chosen.items()}
        gone = {lists[INVENTORY][index].path for index in drop[INVENTORY]}
        for scope, attribute in ((RAW, "records"), (BLOBS, "blob_files")):
            position = 0
            for dump in case.dumps:
                if dump.path in gone:
                    drop[scope].update(range(position, position + len(getattr(dump, attribute))))
                position += len(getattr(dump, attribute))
        drop["log_files"].update(index for index, row in enumerate(lists["log_files"]) if isinstance(row, dict) and row.get("path") in gone)
        ids = {lists["conversations"][index].get("id") for index in drop["conversations"]}
        drop["conversations"].update(index for index, row in enumerate(lists["conversations"]) if row.get("id") in ids)
        drop["messages"].update(index for index, row in enumerate(lists["messages"]) if row.get("conversation_id") in ids)
        dead = {id(records[index]) for index in drop[RAW]}
        dead.update(id(rec_of(lists[scope][index])) for scope in ROW_TABLES for index in drop[scope] if rec_of(lists[scope][index]) is not None)
        for scope in ROW_TABLES:
            drop[scope].update(index for index, row in enumerate(lists[scope]) if rec_of(row) is not None and id(rec_of(row)) in dead)
        drop[RAW].update(index for index, record in enumerate(records) if id(record) in dead)
        return Plan(mode, chosen, drop, dead, tuple(names), match_all)
    keep = {scope: set(indices) for scope, indices in chosen.items()}
    if include_messages:
        ids = {lists["conversations"][index].get("id") for index in keep["conversations"]}
        keep["messages"].update(index for index, row in enumerate(lists["messages"]) if row.get("conversation_id") in ids)
    if include_records:
        wanted = {id(rec_of(lists[scope][index])) for scope in ROW_TABLES for index in keep[scope] if rec_of(lists[scope][index]) is not None}
        keep[RAW].update(index for index, record in enumerate(records) if id(record) in wanted)
    drop = {scope: set(range(len(lists[scope]))) - keep[scope] for scope in SCOPES}
    dead = {id(records[index]) for index in drop[RAW]}
    return Plan(mode, chosen, drop, dead, tuple(names), match_all)


def sizes(case):
    return {scope: len(items) for scope, items in collections(case).items()}


def describe(chosen_plan, size_of):
    return "; ".join(f"{picked + extra:,} {title.lower()}" for title, picked, extra in chosen_plan.lines(size_of))


def remap_tags(data, keymap, drop_names, prune):
    names = [name for name in (data or {}).get("tags", []) if name not in drop_names]
    items = {}
    for key, tags in (data or {}).get("items", {}).items():
        scope, index = parse_key(key)
        new = keymap.get((scope, index))
        kept = [name for name in tags if name in names]
        if new is not None and kept:
            items[f"{scope}:{new}"] = kept
    if prune:
        used = {name for tags in items.values() for name in tags}
        names = [name for name in names if name in used]
    colors = {name: color for name, color in (data or {}).get("colors", {}).items() if name in names}
    notes = {}
    for key, text in (data or {}).get("notes", {}).items():
        scope, index = parse_key(key)
        if (scope, index) in keymap:
            notes[f"{scope}:{keymap[(scope, index)]}"] = text
    if not names and not notes:
        return {}
    return {"format": TAG_FORMAT, "tags": names, "items": items, **({"colors": colors} if colors else {}), **({"notes": notes} if notes else {})}


def apply(case, chosen_plan, tag_data):
    lists = collections(case)
    drop, dead = chosen_plan.drop, chosen_plan.dead
    keymap = {}
    rows = {}
    for scope in ROW_TABLES:
        rows[scope] = []
        for index, row in enumerate(lists[scope]):
            if index not in drop[scope]:
                keymap[(scope, index)] = len(rows[scope])
                rows[scope].append(scrub(row, dead))
    artifacts = []
    for index, item in enumerate(case.artifacts):
        if index not in drop[INVENTORY]:
            keymap[(INVENTORY, index)] = len(artifacts)
            artifacts.append(item)
    gone = {lists[INVENTORY][index].path for index in drop[INVENTORY]}
    dumps = []
    raw_position = blob_position = 0
    raw_count = blob_count = 0
    for dump in case.dumps:
        records, blobs = [], []
        for record in dump.records:
            if raw_position not in drop[RAW]:
                keymap[(RAW, raw_position)] = raw_count + len(records)
                records.append(record)
            raw_position += 1
        for blob in dump.blob_files:
            if blob_position not in drop[BLOBS]:
                keymap[(BLOBS, blob_position)] = blob_count + len(blobs)
                blobs.append(blob)
            blob_position += 1
        if (chosen_plan.mode == EXPORT or dump.path in gone) and not records and not blobs:
            continue
        raw_count += len(records)
        blob_count += len(blobs)
        dumps.append(replace(dump, records=records, blob_files=blobs))
    try:
        directory = build_directory(teams_records(dumps), case.directory.me if case.directory else "")
    except Exception:
        log.exception("The people directory could not be rebuilt for the new case; the original directory is kept")
        directory = case.directory
    derived = replace(case, artifacts=artifacts, dumps=dumps, directory=directory, meta={}, tags={}, searches=[], **rows)
    leftover = sum(references(row, dead) for scope in ROW_TABLES for row in getattr(derived, scope)) + sum(
        id(record) in dead for dump in dumps for record in dump.records
    )
    if leftover:
        raise RuntimeError(f"{leftover} references to removed records remain; the new case was not written")
    return derived, remap_tags(tag_data, keymap, chosen_plan.names if chosen_plan.mode == DELETE else (), chosen_plan.mode == EXPORT)
