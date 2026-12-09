"""Adds another folder's data to an open case as a new data source."""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from teamsleuth import __appname__, audit, casefile, checked, credentials, downloads, firefox, idbsqlite, linked, log, logevents, logs, missing, origins, profiles, safari, verify, visits, whiteboard
from teamsleuth.aliases import Cancel, Progress, Row, Rows
from teamsleuth.idb import DECODER_KEY, UNVERIFIED, IdbDump, check_cancel
from teamsleuth.profiles import PROFILE
from teamsleuth.schema import DECODER_RE, SCOPE_KEY, SEARCH_KEY, SELECTION_KEY
from teamsleuth.teams import CLIENTS_KEY, MESSAGE_STORES, PROFILE_INFO, TABLE_ORDER, TENANT_SOURCE_KEY,build_directory, other_client, store_key, teams_records, title_map, with_folded
from teamsleuth.reading import sha256_file
from teamsleuth.util import norm_path

if TYPE_CHECKING:
    from teamsleuth.discover import Artifact
    from teamsleuth.teamsbase import TeamsCase
    from teamsleuth.teamsmessages import Directory

TABLE_SORT: dict[str, tuple[Callable[[Row], Any], bool]] = {
    **TABLE_ORDER,
    "cache_entries": (lambda row: row["_time"], True),
    "log_files": (lambda entry: (entry["first"], entry["rel"]), True),
}
ACCOUNT_INFO = (*PROFILE_INFO, TENANT_SOURCE_KEY, "Job title / department","Region / country / locale", "Licence categories", "Cache locales", "Browser storage hints", "Client log files", "Launch / install settings")
PARSE_NOTES = (SCOPE_KEY, SEARCH_KEY, SELECTION_KEY, downloads.INFO_KEY, visits.INFO_KEY, logevents.INFO_KEY, whiteboard.INFO_KEY)
SOURCES_KEY = "Data sources in this case"
SOURCE_KEY = "Source “{}”"
ADDED_KEY = "Folders added to this case"
ADDED_NOTE = "[added data source(s) {}] {}"
EARLIER_NOTE = "[{}] {}"
NO_DETAILS = "no account details found"
SOURCE_BREAK_RE = re.compile(rf"; (?=(?:{'|'.join(map(re.escape, ACCOUNT_INFO))}): |{re.escape(NO_DETAILS)}$)")
HELD_ELSEWHERE = "a record or message for this thread is held by the data source {}, so with it the case is not without this thread"
STAGING_SUFFIX = ".adding"
BACKUP_NAME = "{stem} (before folder added {stamp}){suffix}"
MOVED_ACTION = "Tagged and noted items moved to new rows"
NO_TEAMS_DATA = "No Teams data was found there, so nothing was added to the case."
SAME_FOLDER = "{} is already part of this case."
OVERLAP = "{} overlaps {}, which is already part of this case, so the same files would be read twice."
SAME_FILES = "These source files are already part of this case:\n{}"


@dataclass
class Merged:
    case: TeamsCase
    moved: dict[str, str]
    folders: list[str]
    labels: list[str]
    artifacts: list[Artifact]
    counts: dict[str, int]

    def describe(self) -> str:
        """Say what was added."""
        return (
            f"{'; '.join(self.folders)} added as the data source(s) {', '.join(f'“{label}”' for label in self.labels)}: "
            f"{self.counts['messages']:,} messages, {self.counts['conversations']:,} conversation records, {self.counts['raw']:,} raw records, {len(self.artifacts):,} artifacts"
        )


def source_lines(text: str) -> list[str]:
    """Split a source's account details into their parts."""
    return SOURCE_BREAK_RE.split(text)


def overlap(case: TeamsCase, folders: Iterable[str | Path]) -> str:
    """Say why a folder cannot be added when it is, or contains, a folder already in the case."""
    for new in map(Path, folders):
        for known in map(Path, origins.searched_folders(case)):
            if new == known:
                return SAME_FOLDER.format(norm_path(new))
            if new.is_relative_to(known) or known.is_relative_to(new):
                return OVERLAP.format(norm_path(new), norm_path(known))
    return ""


def artifact_labels(case: TeamsCase, folders: list[str]) -> list[str]:
    """Label the new folders' artifacts."""
    known = origins.source_roots(case)
    return profiles.root_labels([*known, *folders])[len(known) :]


def problem_with(case: TeamsCase, part: TeamsCase) -> str:
    """Say why the parsed folder cannot be added; empty when it can."""
    if not part.dumps:
        return NO_TEAMS_DATA
    present = {os.path.normcase(dump.path) for dump in case.dumps}
    repeated = [norm_path(dump.path) for dump in part.dumps if os.path.normcase(dump.path) in present]
    return SAME_FILES.format("\n".join(repeated)) if repeated else ""


def _unused(taken: set[str], *names: str) -> str:
    """Pick the first name that is not taken, adding a number when all are."""
    name = next((item for item in names if item.casefold() not in taken), None)
    number = 1
    while name is None:
        number += 1
        if f"{names[0]} ({number})".casefold() not in taken:
            name = f"{names[0]} ({number})"
    taken.add(name.casefold())
    return name


def _name_sources(case: TeamsCase, part: TeamsCase, folders: list[str]) -> tuple[dict[str | None, str], dict[str | None, str], Any]:
    """Name the case's existing and new data sources."""
    known = origins.source_roots(case)
    owner = profiles.source_function([dump.path for dump in (*case.dumps, *part.dumps)], [*known, *folders])
    spare = profiles.root_labels([*known, *folders])

    def found(dumps: list[IdbDump], otherwise: str) -> str:
        """Name a source from its first dump, or give the other name."""
        name = owner(dumps[0].path) if owner and dumps else ""
        return name if name and name != profiles.OTHER_FOLDERS else otherwise

    taken = {name.casefold() for name in (*(case.accounts or ()), profiles.OTHER_FOLDERS)}
    old: dict[str | None, str] = {name: name for name in case.accounts} if case.accounts else {None: _unused(taken, found(case.dumps, spare[0]), spare[0])}
    new: dict[str | None, str]
    if part.accounts:
        new = {name: _unused(taken, found([dump for dump in part.dumps if dump.path in account["dumps"]], name), name) for name, account in part.accounts.items()}
    else:
        new = {None: _unused(taken, found(part.dumps, spare[len(known)]), spare[len(known)])}
    return old, new, owner


def _accounts(case: TeamsCase, part: TeamsCase, folders: list[str], old: dict[str | None, str], new: dict[str | None, str], owner: Any) -> dict[str, Row]:
    """Build the accounts of the combined case."""

    def folder_of(name: str | None, otherwise: str) -> str:
        """Give the folder a source was read from."""
        return owner.folders.get(name, otherwise) if owner else otherwise

    if case.accounts:
        accounts = dict(case.accounts)
    else:
        if profiles.merged_sources(case):
            folder = ""
        elif all(Path(item.path).is_relative_to(case.root) for item in case.artifacts):
            folder = case.root
        else:
            folder = folder_of(old[None], case.root)
        accounts = {old[None]: {"me": case.directory.me if case.directory else "", "dumps": [dump.path for dump in case.dumps], "folder": folder}}
    if part.accounts:
        accounts.update({new[name]: account for name, account in part.accounts.items()})
    else:
        folder = folders[0] if len(folders) == 1 else folder_of(new[None], folders[0])
        accounts[new[None]] = {"me": part.directory.me if part.directory else "", "dumps": [dump.path for dump in part.dumps], "folder": folder}
    return accounts


def _relabelled(row: Row, names: dict[str | None, str]) -> Row:
    """Copy a row with its data source renamed."""
    copy = {**row, PROFILE: names.get(row.get(PROFILE), row.get(PROFILE))}
    if "folded" in row:
        copy["folded"] = [_relabelled(item, names) for item in row["folded"]]
    return copy


def _held_threads(tables: dict[str, Rows], dumps: list[IdbDump], account: Row, label: str) -> Any:
    """Find the missing threads that a data source does hold records for."""
    mine = {name: [row for row in with_folded(tables[name]) if row[PROFILE] == label] for name in ("messages", "notifications")}
    return missing.threads_with_data([dump for dump in dumps if dump.path in account["dumps"]], mine["messages"], mine["notifications"])


def _note_missing(rows: Rows, held: dict[str, Any]) -> None:
    """Note on each missing thread which other data source holds it."""
    for row in rows:
        names = [f"“{label}”" for label, threads in held.items() if (row["conversation_id"], row["thread_id"]) in threads]
        if names:
            row["details"] = "; ".join(filter(None, [row["details"], HELD_ELSEWHERE.format(", ".join(names))]))


def _older_decoder(first: str | None, second: str | None) -> str | None:
    """Pick the older of two decoder library notes."""
    versions = [(int(found.group(1)), text) for text in (first, second) if (found := DECODER_RE.match(text or ""))]
    return min(versions, key=lambda item: item[0])[1] if versions else first or second


def _info(case: TeamsCase, part: TeamsCase, folders: list[str], accounts: dict[str, Row], old: dict[str | None, str], new: dict[str | None, str], stamp: str) -> dict[str, Any]:
    """Combine the notes of the case and the added folder."""
    info = dict(case.info)
    added = ", ".join(f"“{label}”" for label in new.values())
    if not case.accounts:
        details = "; ".join(f"{name}: {info.pop(name)}" for name in ACCOUNT_INFO if name in info)
        info[SOURCE_KEY.format(old[None])] = "; ".join(filter(None, [accounts[old[None]]["folder"], details or NO_DETAILS]))
        for key in (*PARSE_NOTES, casefile.MISSING_NOT_COLLECTED_KEY):
            if key in info:
                info[key] = EARLIER_NOTE.format(old[None], info[key])
    for name, label in new.items():
        if name is None:
            details = "; ".join(f"{key}: {part.info[key]}" for key in ACCOUNT_INFO if key in part.info)
            info[SOURCE_KEY.format(label)] = "; ".join([accounts[label]["folder"], details or NO_DETAILS])
        else:
            info[SOURCE_KEY.format(label)] = part.info.get(SOURCE_KEY.format(name), accounts[label]["folder"])
    info[SOURCES_KEY] = f"{len(accounts)}, each read on its own: {', '.join(accounts)}"
    for key in PARSE_NOTES:
        if part.info.get(key):
            info[key] = " ".join(filter(None, [info.get(key), ADDED_NOTE.format(added, part.info[key])]))
    if info.get(checked.CHECKSUM_KEY) != part.info.get(checked.CHECKSUM_KEY):
        info[checked.CHECKSUM_KEY] = " ".join(filter(None, [info.get(checked.CHECKSUM_KEY), ADDED_NOTE.format(added, part.info.get(checked.CHECKSUM_KEY))]))
    unread = CLIENTS_KEY not in case.info and any(
        other_client(record.database) and store_key(record) in MESSAGE_STORES for record in teams_records(case.dumps) if record.state != UNVERIFIED
    )
    clients = sorted({name for found in (case.info, part.info) for name in found.get(CLIENTS_KEY, "").split(", ") if name})
    if clients and not unread:
        info[CLIENTS_KEY] = ", ".join(clients)
    for key in (firefox.INFO_KEY, safari.INFO_KEY, idbsqlite.INFO_KEY):
        if key in part.info:
            info[key] = part.info[key]
    if said := linked.note([*case.dumps, *part.dumps], {**title_map(case.conversations), **title_map(part.conversations)}):
        info[linked.INFO_KEY] = said
    if logs.TIMES_KEY in part.info:
        info.setdefault(logs.TIMES_KEY, part.info[logs.TIMES_KEY])
    info[DECODER_KEY] = _older_decoder(case.info.get(DECODER_KEY), part.info.get(DECODER_KEY))
    info[origins.EXTRA_ROOTS_KEY] = "; ".join([*origins.source_roots(case)[1:], *folders])
    if places := [*origins.standard_searched(case), *origins.standard_searched(part)]:
        info[origins.SEARCHED_KEY] = "; ".join(places)
    entry = f"{stamp} UTC: {', '.join(folders)} as {added}, read by {__appname__} with {part.info.get(DECODER_KEY)}"
    info[ADDED_KEY] = " | ".join(filter(None, [case.info.get(ADDED_KEY), entry]))
    return info


def _directory(case: TeamsCase, dumps: list[IdbDump]) -> Directory | None:
    """Rebuild the people directory for the combined dumps."""
    try:
        return build_directory(teams_records(dumps), case.directory.me if case.directory else "")
    except Exception:
        log.exception("The people directory could not be rebuilt with the added folder; the case's own directory is kept")
        return case.directory


def _meta(case: TeamsCase, old: dict[str | None, str]) -> dict[str, Any]:
    """Carry the case's details over, renaming the nicknames of a single source."""
    meta = dict(case.meta or {})
    nicknames = origins.stored(meta, "nicknames")
    if not case.accounts and "" in nicknames:
        nicknames[old[None]] = nicknames.pop("")
        meta["nicknames"] = origins.nicknames_to_stored(nicknames)
    return meta


def merge(case: TeamsCase, part: TeamsCase, folders: list[str]) -> Merged:
    """Combine a case with the case parsed from an added folder."""
    folders = [norm_path(folder) for folder in folders]
    old, new, owner = _name_sources(case, part, folders)
    accounts = _accounts(case, part, folders, old, new, owner)
    dumps = [*case.dumps, *part.dumps]
    kept = {table: [_relabelled(row, old) for row in getattr(case, table)] for table in casefile.ROW_TABLES}
    added = {table: [_relabelled(row, new) for row in getattr(part, table)] for table in casefile.ROW_TABLES}
    tables: dict[str, Any] = {table: [*kept[table], *added[table]] for table in casefile.ROW_TABLES}
    for rows, labels in ((kept["missing_threads"], new.values()), (added["missing_threads"], old.values())):
        _note_missing(rows, {label: _held_threads(tables, dumps, accounts[label], label) for label in labels})
    moved: dict[str, str] = {}
    for table in casefile.ROW_TABLES:
        key, newest_first = TABLE_SORT[table]
        tables[table] = sorted([*kept[table], *added[table]], key=key, reverse=newest_first)
        positions = {id(row): number for number, row in enumerate(tables[table])}
        moved.update({f"{table}:{number}": f"{table}:{positions[id(row)]}" for number, row in enumerate(kept[table]) if positions[id(row)] != number})
    combined = replace(
        case,
        artifacts=[*case.artifacts, *part.artifacts],
        dumps=dumps,
        directory=_directory(case, dumps),
        accounts=accounts,
        info=_info(case, part, folders, accounts, old, new, datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")),
        meta=_meta(case, old),
        searches=list(case.searches),
        tags={},
        file_problems=[*case.file_problems, *part.file_problems],
        **tables,
    )
    credentials.set_note(combined)
    counts = {"messages": len(part.messages), "conversations": len(part.conversations), "raw": sum(len(dump.records) for dump in part.dumps)}
    return Merged(combined, moved, folders, list(new.values()), part.artifacts, counts)


def moved_text(tags: dict[str, Any] | None, moved: dict[str, str]) -> str:
    """List the tagged or noted items that moved to new rows."""
    keys = sorted({*(tags or {}).get("items", {}), *(tags or {}).get("notes", {})} & moved.keys())
    return ", ".join(f"{key} → {moved[key]}" for key in keys)


def backup_path(path: str | Path) -> str:
    """Pick a name for the copy of the case file as it was."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    path = Path(path)
    found, number = path.with_name(BACKUP_NAME.format(stem=path.stem, stamp=stamp, suffix=path.suffix)), 1
    while found.exists():
        number += 1
        found = path.with_name(BACKUP_NAME.format(stem=path.stem, stamp=f"{stamp} {number}", suffix=path.suffix))
    return norm_path(found)


def save(path: str, merged: Merged, kinds: Any, tags: dict[str, Any] | None, progress: Progress | None = None, cancel: Cancel | None = None) -> str:
    """Write the combined case over the case file, keeping a copy of the old one; give the copy's path."""
    staging = path + STAGING_SUFFIX
    backup = backup_path(path)
    case = merged.case
    try:
        casefile.save_case(staging, case, case.meta, kinds, progress, cancel, casefile.move_tags(tags, merged.moved), case.searches, case.compressed, previous=path, embed_from=merged.artifacts)
        shutil.copy2(path, backup)
        moves = moved_text(tags, merged.moved)
        audit.append(
            staging,
            [
                *([audit.entry(MOVED_ACTION, moves)] if moves else []),
                audit.entry(
                    audit.FOLDER_ADDED,
                    f"{merged.describe()}; the case file as it was is kept as {backup} (SHA-256 {sha256_file(backup)}); "
                    f"parsed contents checksum before: {casefile.read_meta(path).get(casefile.DIGEST_KEY, '(none recorded)')}; "
                    f"{audit.CHECKSUM_AFTER}{casefile.read_meta(staging)[casefile.DIGEST_KEY]}",
                ),
            ],
        )
        report = verify.run(staging, progress, cancel)
        if not report.passed:
            raise RuntimeError(f"The new case file did not pass its checks, so the case file was not changed.\n\n{report.text()}")
        check_cancel(cancel)
        os.replace(staging, path)
    except BaseException:
        for leftover in (staging, backup):
            Path(leftover).unlink(missing_ok=True)
        raise
    return backup
