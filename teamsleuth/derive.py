"""Makes a smaller case from chosen items, with its tags and notes moved to the new positions."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from teamsleuth import credentials, log
from teamsleuth.aliases import Row
from teamsleuth.casefile import ROW_TABLES
from teamsleuth.columns import TABLES
from teamsleuth.idb import IdbDump, IdbRecord
from teamsleuth.teams import build_directory, teams_records

if TYPE_CHECKING:
    from teamsleuth.teamsbase import TeamsCase
    from teamsleuth.teamsmessages import Directory

RAW, BLOBS, INVENTORY = "raw", "blobs", "inventory"
SCOPES = (*ROW_TABLES, RAW, BLOBS, INVENTORY)
TITLES = {attribute: title for attribute, title, _ in TABLES} | {RAW: "Raw records", BLOBS: "Blobs", INVENTORY: "Inventory", "log_files": "Log files"}
TAG_FORMAT = 1


def parse_key(key: str) -> tuple[str, int]:
    """Split a table:position key."""
    scope, _, index = key.rpartition(":")
    return scope, int(index)


def matching_keys(items: Mapping[str, Iterable[str]], names: Iterable[str], match_all: bool) -> set[str]:
    """Find the items that carry any, or all, of the named tags."""
    names = set(names)
    if not names:
        return set()
    return {key for key, tags in items.items() if (names <= set(tags) if match_all else not names.isdisjoint(tags))}


def collections(case: TeamsCase) -> dict[str, list[Any]]:
    """Give every table of the case, plus raw records, blobs and the inventory, by scope."""
    lists = {scope: getattr(case, scope) for scope in ROW_TABLES}
    lists[RAW] = [record for dump in case.dumps for record in dump.records]
    lists[BLOBS] = [blob for dump in case.dumps for blob in dump.blob_files]
    lists[INVENTORY] = case.artifacts
    return lists


def rec_of(row: Any) -> IdbRecord | None:
    """Give the raw record a row was built from."""
    return row.get("rec") if isinstance(row, dict) else None


def scrub(value: Any, dead: Collection[int]) -> Any:
    """Replace references to removed records with None, copying only what has to change."""
    if isinstance(value, IdbRecord):
        return None if id(value) in dead else value
    items: Any
    if isinstance(value, dict):
        items = {key: scrub(item, dead) for key, item in value.items()}
        return value if all(items[key] is value[key] for key in items) else items
    if isinstance(value, (list, tuple)):
        items = [scrub(item, dead) for item in value]
        if all(new is old for new, old in zip(items, value)):
            return value
        return items if isinstance(value, list) else tuple(items)
    return value


def references(value: Any, dead: Collection[int]) -> int:
    """Count the references to removed records inside a value."""
    if isinstance(value, IdbRecord):
        return int(id(value) in dead)
    if isinstance(value, dict):
        return sum(references(item, dead) for item in value.values())
    if isinstance(value, (list, tuple)):
        return sum(references(item, dead) for item in value)
    return 0


@dataclass
class Plan:
    chosen: dict[str, set[int]]
    drop: dict[str, set[int]]
    dead: set[int]

    def total(self) -> int:
        """Count the chosen items."""
        return sum(len(indices) for indices in self.chosen.values())

    def lines(self, size_of: dict[str, int]) -> list[tuple[str, int, int]]:
        """List each table with how many items are chosen and how many others are kept."""
        result: list[tuple[str, int, int]] = []
        for scope in SCOPES:
            picked = len(self.chosen[scope])
            kept = size_of[scope] - len(self.drop[scope])
            if picked or kept - picked:
                result.append((TITLES[scope], picked, kept - picked))
        return result


def plan(case: TeamsCase, keys: Iterable[str], include_messages: bool = False, include_records: bool = False) -> Plan:
    """Plan which items stay in a smaller case, given the chosen keys."""
    lists = collections(case)
    chosen: dict[str, set[int]] = {scope: set() for scope in SCOPES}
    for key in keys:
        scope, index = parse_key(key)
        if scope in chosen and index < len(lists[scope]):
            chosen[scope].add(index)
    records = lists[RAW]
    keep = {scope: set(indices) for scope, indices in chosen.items()}
    if include_messages:
        ids = {(lists["conversations"][index].get("profile"), lists["conversations"][index].get("id")) for index in keep["conversations"]}
        keep["messages"].update(index for index, row in enumerate(lists["messages"]) if (row.get("profile"), row.get("conversation_id")) in ids)
    if include_records:
        wanted = {id(rec_of(lists[scope][index])) for scope in ROW_TABLES for index in keep[scope] if rec_of(lists[scope][index]) is not None}
        keep[RAW].update(index for index, record in enumerate(records) if id(record) in wanted)
    drop = {scope: set(range(len(lists[scope]))) - keep[scope] for scope in SCOPES}
    return Plan(chosen, drop, {id(records[index]) for index in drop[RAW]})


def sizes(case: TeamsCase) -> dict[str, int]:
    """Count the items in every scope."""
    return {scope: len(items) for scope, items in collections(case).items()}


def describe(chosen_plan: Plan, size_of: dict[str, int]) -> str:
    """Summarise a plan in words."""
    return "; ".join(f"{picked + extra:,} {title.lower()}" for title, picked, extra in chosen_plan.lines(size_of))


def remap_tags(data: dict[str, Any] | None, keymap: dict[tuple[str, int], int]) -> dict[str, Any]:
    """Move tags and notes to the new positions of the items that stay."""
    items: dict[str, list[str]] = {}
    for key, tags in (data or {}).get("items", {}).items():
        scope, index = parse_key(key)
        new = keymap.get((scope, index))
        kept = [name for name in tags if name in (data or {}).get("tags", [])]
        if new is not None and kept:
            items[f"{scope}:{new}"] = kept
    used = {name for tags in items.values() for name in tags}
    names = [name for name in (data or {}).get("tags", []) if name in used]
    colors = {name: color for name, color in (data or {}).get("colors", {}).items() if name in names}
    notes: dict[str, str] = {}
    for key, text in (data or {}).get("notes", {}).items():
        scope, index = parse_key(key)
        if (scope, index) in keymap:
            notes[f"{scope}:{keymap[(scope, index)]}"] = text
    if not names and not notes:
        return {}
    return {"format": TAG_FORMAT, "tags": names, "items": items, **({"colors": colors} if colors else {}), **({"notes": notes} if notes else {})}


def keeps_credentials(case: TeamsCase, chosen_plan: Plan) -> list[str]:
    """List the kinds of credentials that what stays in the smaller case may hold."""
    lists = collections(case)
    records = [record for position, record in enumerate(lists[RAW]) if position not in chosen_plan.drop[RAW]]
    cached = [row for position, row in enumerate(case.cache_entries) if position not in chosen_plan.drop["cache_entries"]]
    return credentials.in_case(replace(case, dumps=[IdbDump(path="", origin="", records=records)], cache_entries=cached, log_files=[]))


def apply(case: TeamsCase, chosen_plan: Plan, tag_data: dict[str, Any] | None) -> tuple[TeamsCase, dict[str, Any]]:
    """Build the smaller case from a plan; give it and its tags and notes."""
    lists = collections(case)
    drop, dead = chosen_plan.drop, chosen_plan.dead
    keymap: dict[tuple[str, int], int] = {}
    rows: dict[str, Any] = {}
    for scope in ROW_TABLES:
        rows[scope] = []
        for index, row in enumerate(lists[scope]):
            if index not in drop[scope]:
                keymap[(scope, index)] = len(rows[scope])
                rows[scope].append(scrub(row, dead))
    artifacts: list[Any] = []
    for index, item in enumerate(case.artifacts):
        if index not in drop[INVENTORY]:
            keymap[(INVENTORY, index)] = len(artifacts)
            artifacts.append(item)
    dumps: list[IdbDump] = []
    raw_position = blob_position = 0
    raw_count = blob_count = 0
    for dump in case.dumps:
        records: list[IdbRecord] = []
        blobs: list[Row] = []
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
        if not records and not blobs:
            continue
        raw_count += len(records)
        blob_count += len(blobs)
        dumps.append(replace(dump, records=records, blob_files=blobs))
    try:
        directory: Directory | None = build_directory(teams_records(dumps), case.directory.me if case.directory else "")
    except Exception:
        log.exception("The people directory could not be rebuilt for the new case; the original directory is kept")
        directory = case.directory
    paths = {dump.path for dump in dumps}
    used = {row.get("profile") for scope in ROW_TABLES for row in rows[scope]}
    accounts = {
        name: {**account, "dumps": [path for path in account["dumps"] if path in paths]}
        for name, account in (case.accounts or {}).items()
        if name in used or paths.intersection(account["dumps"])
    }
    held = [Path(item.path) for item in (*artifacts, *dumps)]
    problems = [item for item in case.file_problems if any(Path(item["path"]).is_relative_to(folder) for folder in held)]
    derived = replace(case, artifacts=artifacts, dumps=dumps, directory=directory, accounts=accounts, meta={}, tags={}, searches=[], file_problems=problems, **rows)
    derived.info = {**derived.info, **credentials.notes(replace(derived, log_files=[]))}
    leftover = sum(references(row, dead) for scope in ROW_TABLES for row in getattr(derived, scope)) + sum(
        id(record) in dead for dump in dumps for record in dump.records
    )
    if leftover:
        raise RuntimeError(f"{leftover} references to records left out remain; the new case was not written")
    return derived, remap_tags(tag_data, keymap)
