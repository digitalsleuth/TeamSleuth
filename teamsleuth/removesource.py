"""Removes whole data sources from a case, keeping everything that belongs to the others, and saves the result as a new case file after checking it."""

from __future__ import annotations

import glob
import json
import os
import re
from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, Any

from teamsleuth import __appname__, addfolder, audit, cache, casefile, checked, credentials, downloads, firefox, idbsqlite, linked, links, log, logevents, logs, missing, origins,profiles, sources, verify, visits, whiteboard
from teamsleuth.aliases import Cancel, Progress, Row
from teamsleuth.derive import BLOBS, INVENTORY, RAW, collections
from teamsleuth.idb import DECODER_KEY, UNVERIFIED, check_cancel
from teamsleuth.profiles import PROFILE
from teamsleuth.schema import SCOPE_KEY, SCOPE_LIMIT, SCOPE_UNCHECKED, SEARCH_KEY, SELECTION_KEY, STANDARD_ONLY, UNOPENED_USERS
from teamsleuth.teams import CLIENTS_KEY, build_directory, client_info, teams_records, title_map
from teamsleuth.reading import PathLike, sha256_file
from teamsleuth.util import norm_path

if TYPE_CHECKING:
    from teamsleuth.teamsbase import TeamsCase

REMOVED_KEY = "Data removed from this case"
REMOVED_ENTRY = "{stamp} UTC: {count} data source(s) removed with {program}. The audit trail records the removal."
READ_TOGETHER = (
    " The data left in the case had been read together with what was removed, so Missing threads can lack rows for threads that only the removed data held. "
    "Parse the remaining folders again for the full list."
)
LEFT_OUT = "(Other notes that also covered removed data were left out; the case this one was made from holds them.)"
SAFE_NOTES = {
    SCOPE_KEY: ((SCOPE_LIMIT, SCOPE_LIMIT), (SCOPE_UNCHECKED, f"Some IndexedDB folders that were left out {SCOPE_UNCHECKED}.")),
    SEARCH_KEY: ((UNOPENED_USERS, f"Some folders could not be opened, {UNOPENED_USERS}, who are not named here."),),
    SELECTION_KEY: ((STANDARD_ONLY, "Some folders were searched only in the standard places for Teams, so Teams data elsewhere in them would be missed."),),
    downloads.INFO_KEY: ((downloads.NOT_COLLECTED, downloads.NOT_COLLECTED), (downloads.NOT_FOUND, downloads.NOT_FOUND), ("COULD NOT BE READ", "Some History files COULD NOT BE READ.")),
    visits.INFO_KEY: ((visits.NOT_COLLECTED, visits.NOT_COLLECTED), (visits.NOT_FOUND, visits.NOT_FOUND), ("COULD NOT BE READ", "Some History files COULD NOT BE READ.")),
    logevents.INFO_KEY: ((logevents.NOT_COLLECTED, logevents.NOT_COLLECTED), (logevents.NOT_FOUND, logevents.NOT_FOUND), ("COULD NOT BE READ", "Some log files COULD NOT BE READ.")),
    whiteboard.INFO_KEY: ((whiteboard.NOT_COLLECTED, whiteboard.NOT_COLLECTED), (whiteboard.NOT_FOUND, whiteboard.NOT_FOUND), ("COULD NOT BE READ", "Some whiteboard files COULD NOT BE READ.")),
    checked.CHECKSUM_KEY: ((checked.NOT_CHECKED, checked.NOT_CHECKED), (checked.CHECKED, checked.CHECKED)),
    casefile.MISSING_NOT_COLLECTED_KEY: ((casefile.MISSING_NOT_COLLECTED, casefile.MISSING_NOT_COLLECTED),),
}
LABEL_LIST = r"((?:“[^”]*”(?:, )?)+)"
ADDED_SEGMENT = re.compile(r" ?" + re.escape(addfolder.ADDED_NOTE.split("{}")[0]) + LABEL_LIST + r"\] ")
ADDED_ENTRY = re.compile(r"^(?P<stamp>.*? UTC): .* as " + LABEL_LIST + r"(?P<rest>, read by .*)$")
HELD_SENTENCE = re.compile("(.*?)".join(map(re.escape, addfolder.HELD_ELSEWHERE.split("{}"))))
STAGING_SUFFIX = ".removing"
SUGGESTED_NAME = "{stem} (data source removed){suffix}"
MERGED_PROBLEM = "An earlier version of this program may have merged several sources into one in this case, so they cannot be told apart. Parse the source folders again instead."
LEFTOVERS = "The new case still named the removed data in: {}. It was not saved."
TAGS_REMOVED = "Tagged and noted items removed with the data source (positions before the removal)"
USER_TYPED = ("case_name", "case_number", "case_examiner", "case_notes", "case_author", "case_organization", "case_origins")
AFTER_PATH = r"""(?=$|"|'|\\|/|;|: |, |\]| —)"""


@dataclass
class Removal:
    case: TeamsCase
    moved: dict[str, str]
    gone: set[str]
    names: list[str]
    counts: dict[str, int]
    kept_artifacts: dict[str, bool]
    markers: list[str]

    def describe(self) -> str:
        """Describe what is removed in words."""
        return (
            f"{len(self.names)} data source(s) removed: {', '.join(f'“{name}”' for name in self.names)}, with "
            f"{self.counts['messages']:,} messages, {self.counts['conversations']:,} conversation records, {self.counts['raw']:,} raw records and {self.counts['artifacts']:,} artifacts"
        )

    def keeps_file(self, path: PathLike) -> bool:
        """Tell whether the case keeps an embedded file."""
        name = os.path.normcase(norm_path(path))
        for suffix in sources.SQLITE_SIDECARS:
            if name.endswith(suffix) and name.removesuffix(suffix) in self.kept_artifacts:
                return self.kept_artifacts[name.removesuffix(suffix)]
        return next((self.kept_artifacts[str(item)] for item in (Path(name), *Path(name).parents) if str(item) in self.kept_artifacts), False)


def summaries(case: TeamsCase) -> list[tuple[str, str, int, int]]:
    """Give each data source of a case with its folder and how many messages and raw records it holds."""
    messages = Counter(row.get(PROFILE) for row in case.messages)
    owners = profiles.dump_owners(case)
    raw: Counter[Any] = Counter()
    for dump in case.dumps:
        raw[owners.get(dump.path)] += len(dump.records)
    return [(name, case.accounts[name].get("folder", ""), messages[name], raw[name]) for name in sorted(case.accounts, key=str.lower)]


def _key(path: PathLike) -> str:
    """Give a path in the form used to compare paths."""
    return os.path.normcase(norm_path(path))


def _inside(path: PathLike, folder: PathLike) -> bool:
    """Tell whether a path is in a folder."""
    return Path(_key(path)).is_relative_to(_key(folder))


class _Split:
    def __init__(self, case: TeamsCase, removed: Collection[str]) -> None:
        """Work out which data sources, folders and files of a case stay and which go."""
        owners = profiles.dump_owners(case)
        unknown = [dump.path for dump in case.dumps if dump.path not in owners]
        if unknown:
            raise ValueError(f"{len(unknown)} source(s) in this case belong to no data source, so what to remove cannot be told")
        self.case = case
        self.roots = [Path(norm_path(root)) for root in origins.source_roots(case)]
        self.dumps = [dump for dump in case.dumps if owners[dump.path] not in removed]
        self.gone_dumps = [dump for dump in case.dumps if owners[dump.path] in removed]
        self.kept_names = {name for name in case.accounts if name not in removed}
        self.kept_paths = {_key(path) for dump in self.dumps for path in (dump.path, dump.blob_dir) if path}
        self.gone_paths = {_key(path) for dump in self.gone_dumps for path in (dump.path, dump.blob_dir) if path} - self.kept_paths
        self.kept_roots = [root for root in self.roots if any(self.root_of(dump.path) == root for dump in self.dumps)]
        self.claims = [(self._folder(dump.path)[0], self.root_of(dump.path), owners[dump.path]) for dump in case.dumps]

    def root_of(self, path: PathLike) -> Path | None:
        """Give the source folder a path is in."""
        path = Path(norm_path(path))
        return max((root for root in self.roots if path.is_relative_to(root)), key=lambda root: len(root.parts), default=None)

    def _folder(self, path: PathLike) -> tuple[PurePath, bool]:
        """Give the folder that holds the data of a path and whether it is an installed client."""
        folder, _, installed = profiles.data_source(path, self.root_of(path) or self.case.root)
        return folder, installed

    def owners(self, path: PathLike) -> set[str]:
        """Give the names of the data sources that a path may belong to."""
        folder, installed = self._folder(path)
        root = self.root_of(path)
        found = {name for claimed, under, name in self.claims if under == root and claimed == folder}
        if found or installed:
            return found
        above = [(len(claimed.parts), name) for claimed, under, name in self.claims if under == root and folder.is_relative_to(claimed)]
        deepest = max((depth for depth, _ in above), default=0)
        return {name for depth, name in above if depth == deepest}

    def keeps(self, path: PathLike) -> bool:
        """Tell whether a path belongs to what stays."""
        if _key(path) in self.kept_paths:
            return True
        if _key(path) in self.gone_paths:
            return False
        found = self.owners(path)
        return bool(found & self.kept_names) if found else self.root_of(path) in self.kept_roots


def _row_kept(split: _Split, table: str, row: Row, gone_records: set[int], kept_rels: set[Any]) -> bool:
    """Tell whether a row stays in the case."""
    if any(id(record) in gone_records for record in links.row_records(row)):
        return False
    if row.get(PROFILE) in split.case.accounts:
        return row[PROFILE] in split.kept_names
    if row.get("rec") is not None:
        return True
    if table == "log_files":
        return row.get("rel") in kept_rels
    body = row.get("body")
    path: Any = (body.get("path") if isinstance(body, dict) else None) or row.get("source") or row.get("path")
    return bool(path) and split.keeps(path)


def _strip_missing(row: Row, removed: Collection[str], unverified: Collection[Any]) -> None:
    """Take the removed data sources out of the details of a missing thread."""

    def without(found: re.Match[str]) -> str:
        """Give the sentence naming where a thread is held, without the removed sources."""
        names = [name for name in re.findall("“([^”]*)”", found.group(1)) if name not in removed]
        return addfolder.HELD_ELSEWHERE.format(", ".join(f"“{name}”" for name in names)) if names else ""

    parts = [HELD_SENTENCE.sub(without, part) for part in row["details"].split("; ")]
    if (row["conversation_id"], row["thread_id"]) not in unverified:
        parts = [part for part in parts if part != missing.UNVERIFIED_COPY]
    row["details"] = "; ".join(filter(None, parts))


def _note(key: str, text: str, originals: set[str], removed: set[str], kept: set[str], markers: list[str]) -> str:
    """Give a case note with what covers only removed data left out."""
    pieces = ADDED_SEGMENT.split(text)
    segments = [(None, pieces[0]), *zip(pieces[1::2], pieces[2::2])]
    result: list[str] = []
    for named, said in segments:
        if named is None:
            prefixed = next((name for name in (*removed, *kept) if said.startswith(addfolder.EARLIER_NOTE.format(name, ""))), None)
            covered = {prefixed} if prefixed else originals
        else:
            covered = set(re.findall("“([^”]*)”", named))
        if not said:
            continue
        if not covered & removed and not any(marker.casefold() in said.casefold() for marker in markers):
            result.append(said if named is None else addfolder.ADDED_NOTE.format(named, said))
        elif covered & kept:
            safe = [sentence for trigger, sentence in SAFE_NOTES[key] if trigger in said]
            result += [*safe, *([] if key == checked.CHECKSUM_KEY else [LEFT_OUT])]
    return " ".join(dict.fromkeys(result))


def _added_entries(text: str | None, removed: Collection[str]) -> str:
    """Give the notes of added folders, without the removed data sources."""
    kept: list[str] = []
    for entry in filter(None, (text or "").split(" | ")):
        found = ADDED_ENTRY.match(entry)
        if not found:
            continue
        names = re.findall("“([^”]*)”", found.group(2))
        left = [name for name in names if name not in removed]
        if left == names:
            kept.append(entry)
        elif left:
            kept.append(f"{found['stamp']}: a folder added as {', '.join(f'“{name}”' for name in left)}{found['rest']}")
    return " | ".join(kept)


def _info(split: _Split, removed: set[str], roots: list[Path], markers: list[str], stamp: str) -> dict[str, Any]:
    """Build the case info of what stays, with the removal noted."""
    old, kept = split.case.info, split.kept_names
    added = {name for entry in (old.get(addfolder.ADDED_KEY) or "").split(" | ") if (found := ADDED_ENTRY.match(entry)) for name in re.findall("“([^”]*)”", found.group(2))}
    originals = set(split.case.accounts) - added
    info: dict[str, Any] = {"Source folder": norm_path(roots[0])}
    if DECODER_KEY in old:
        info[DECODER_KEY] = old[DECODER_KEY]
    info[addfolder.SOURCES_KEY] = f"{len(kept)}, each read on its own: {', '.join(name for name in split.case.accounts if name in kept)}"
    for name in split.case.accounts:
        if name in kept and addfolder.SOURCE_KEY.format(name) in old:
            info[addfolder.SOURCE_KEY.format(name)] = old[addfolder.SOURCE_KEY.format(name)]
    for key in SAFE_NOTES:
        if old.get(key) and (said := _note(key, old[key], originals, removed, kept, markers)):
            info[key] = said
    for reader in (firefox, idbsqlite):
        if reader.INFO_KEY in old and reader.in_dumps(split.dumps):
            info[reader.INFO_KEY] = old[reader.INFO_KEY]
    if said := linked.note(split.dumps, title_map([row for row in split.case.conversations if row.get(PROFILE) in kept])):
        info[linked.INFO_KEY] = said
    if logs.TIMES_KEY in old:
        info[logs.TIMES_KEY] = old[logs.TIMES_KEY]
    if len(roots) > 1:
        info[origins.EXTRA_ROOTS_KEY] = "; ".join(norm_path(root) for root in roots[1:])
    if places := [place for place in origins.standard_searched(split.case) if split.root_of(place) in roots and split.keeps(place)]:
        info[origins.SEARCHED_KEY] = "; ".join(places)
    if entries := _added_entries(old.get(addfolder.ADDED_KEY), removed):
        info[addfolder.ADDED_KEY] = entries
    if CLIENTS_KEY in old:
        info.update(client_info(teams_records(split.dumps)))
    entry = REMOVED_ENTRY.format(stamp=stamp, count=len(removed), program=__appname__) + (READ_TOGETHER if originals & removed and originals & kept else "")
    info[REMOVED_KEY] = " | ".join(filter(None, [old.get(REMOVED_KEY), entry]))
    return info


def _meta(case: TeamsCase, kept: Collection[str], held: list[Any]) -> dict[str, Any]:
    """Build the case details of what stays."""
    meta = dict(case.meta or {})
    if "nicknames" in meta:
        meta["nicknames"] = origins.nicknames_to_stored({name: nickname for name, nickname in origins.stored(meta, "nicknames").items() if name in kept})
    if "origins" in meta:
        meta["origins"] = origins.to_stored({folder: original for folder, original in origins.stored(meta).items() if any(_inside(path, folder) for path in held)})
    return meta


def _markers(split: _Split, artifacts_kept: list[bool], roots: list[Path]) -> tuple[list[str], list[Any]]:
    """Give the paths that mark removed data, and the paths that stay."""
    gone = [
        *split.gone_paths,
        *(item.path for item, kept in zip(split.case.artifacts, artifacts_kept) if not kept),
        *(root for root in split.roots if root not in roots),
        *(account["folder"] for name, account in split.case.accounts.items() if name not in split.kept_names and account.get("folder")),
    ]
    held = [
        *split.kept_paths,
        *roots,
        *(item.path for item, kept in zip(split.case.artifacts, artifacts_kept) if kept),
        *(account["folder"] for name, account in split.case.accounts.items() if name in split.kept_names and account.get("folder")),
    ]
    found = sorted({_key(path) for path in gone if not any(_inside(other, path) for other in held)}, key=len)
    shortest: list[str] = []
    for path in found:
        if not any(_inside(path, other) for other in shortest):
            shortest.append(path)
    spelled = {_key(path): norm_path(path) for path in gone}
    return [spelled[path] for path in shortest], held


def plan(case: TeamsCase, names: Iterable[str], cancel: Cancel | None = None) -> Removal:
    """Work out the case that is left when the named data sources are removed."""
    removed = set(names)
    if not removed or removed - set(case.accounts) or not set(case.accounts) - removed:
        raise ValueError("choose at least one of the case's data sources, and leave at least one in the case")
    if profiles.merged_sources(case):
        raise ValueError(MERGED_PROBLEM)
    split = _Split(case, removed)
    artifacts_kept = [split.keeps(item.path) for item in case.artifacts]
    artifacts = [item for item, kept in zip(case.artifacts, artifacts_kept) if kept]
    roots = split.kept_roots or [Path(norm_path(case.root))]
    markers, held = _markers(split, artifacts_kept, roots)
    gone_records = {id(record) for dump in split.gone_dumps for record in dump.records}
    kept_rels = {item.rel for item in artifacts}
    lists = collections(case)
    tables: dict[str, Any]
    moved: dict[str, str]
    gone: set[str]
    tables, moved, gone = {}, {}, set()

    def place(scope: str, number: int, position: int | None) -> None:
        """Note that an item is removed or moves to a new position."""
        if position is None:
            gone.add(f"{scope}:{number}")
        elif position != number:
            moved[f"{scope}:{number}"] = f"{scope}:{position}"

    for table in casefile.ROW_TABLES:
        check_cancel(cancel)
        rows: list[Row] = []
        for number, row in enumerate(lists[table]):
            if not _row_kept(split, table, row, gone_records, kept_rels):
                place(table, number, None)
                continue
            place(table, number, len(rows))
            copy = dict(row)
            if "folded" in row:
                copy["folded"] = [dict(item) for item in row["folded"] if _row_kept(split, table, item, gone_records, kept_rels)]
            rows.append(copy)
        tables[table] = rows
    unverified = missing.keyed_threads(split.dumps, (UNVERIFIED,))
    for row in tables["missing_threads"]:
        _strip_missing(row, removed, unverified)
    cache.drop_script_urls(tables["cache_entries"], split.dumps)
    kept_dumps = {id(dump) for dump in split.dumps}
    for scope, groups in (
        (RAW, [(id(dump) in kept_dumps, dump.records) for dump in case.dumps]),
        (BLOBS, [(id(dump) in kept_dumps, dump.blob_files) for dump in case.dumps]),
        (INVENTORY, [(kept, [item]) for item, kept in zip(case.artifacts, artifacts_kept)]),
    ):
        number = position = 0
        for kept, items in groups:
            for _ in items:
                place(scope, number, position if kept else None)
                number += 1
                position += kept
    accounts = {name: account for name, account in case.accounts.items() if name in split.kept_names}
    me = case.directory.me if case.directory else ""
    if me not in {account.get("me") for account in accounts.values()}:
        me = next(iter(accounts.values())).get("me", "")
    check_cancel(cancel)
    result = replace(
        case,
        root=norm_path(roots[0]),
        artifacts=artifacts,
        dumps=split.dumps,
        directory=build_directory(teams_records(split.dumps), me),
        accounts=accounts,
        info=_info(split, removed, roots, markers, datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")),
        meta=_meta(case, split.kept_names, held),
        searches=list(case.searches),
        tags={},
        file_problems=[item for item in case.file_problems if split.keeps(item["path"])],
        **tables,
    )
    credentials.set_note(result)
    counts = {
        "messages": len(case.messages) - len(result.messages),
        "conversations": len(case.conversations) - len(result.conversations),
        "raw": len(gone_records),
        "artifacts": len(case.artifacts) - len(artifacts),
    }
    return Removal(result, moved, gone, [name for name in case.accounts if name in removed], counts, {_key(item.path): kept for item, kept in zip(case.artifacts, artifacts_kept)}, markers)


def kept_tags(tags: dict[str, Any] | None, removal: Removal) -> Any:
    """Give the tags and notes that stay, at their new positions."""
    if not tags:
        return tags
    stay = {**tags, "items": {key: value for key, value in tags.get("items", {}).items() if key not in removal.gone}}
    if "notes" in tags:
        stay["notes"] = {key: value for key, value in tags["notes"].items() if key not in removal.gone}
    return casefile.move_tags(stay, removal.moved)


def tag_entries(tags: dict[str, Any] | None, removal: Removal) -> list[tuple[str, str]]:
    """Give the audit entries for the tags and notes that are lost or moved."""
    marked = {*(tags or {}).get("items", {}), *(tags or {}).get("notes", {})}
    moves = addfolder.moved_text(tags, removal.moved)
    lost = ", ".join(sorted(marked & removal.gone))
    return [(action, detail) for action, detail in ((TAGS_REMOVED, lost), (addfolder.MOVED_ACTION, moves)) if detail]


def leftovers(path: PathLike, markers: Collection[str]) -> Counter[str]:
    """Count where a saved case file still names removed data, by kind."""
    if not markers:
        return Counter()
    forms = {form for marker in markers for form in (json.dumps(marker)[1:-1], Path(marker).as_posix())}
    pattern = re.compile(f"(?:{'|'.join(map(re.escape, sorted(forms, key=len, reverse=True)))}){AFTER_PATH}", re.I)
    found: Counter[str] = Counter()
    connection = casefile.open_case_file(path)
    try:
        for table, query in (
            ("data sources", "SELECT '', data FROM dumps"),
            ("raw records", "SELECT '', data FROM records"),
            ("", f"SELECT tab, data FROM rows WHERE tab NOT IN ({', '.join(repr(name) for name in casefile.EDITABLE_TABS)})"),
        ):
            for tab, data in connection.execute(query):
                if pattern.search(casefile.unpack(data)):
                    found[table or tab] += 1
        for key, value in connection.execute("SELECT key, value FROM meta"):
            if key not in USER_TYPED and pattern.search(json.dumps(value)):
                found["case details"] += 1
        for (name,) in connection.execute("SELECT path FROM sources"):
            if pattern.search(json.dumps(name)):
                found["embedded files"] += 1
    finally:
        connection.close()
    return found


def suggested_path(previous: PathLike) -> str:
    """Suggest a path for the case file with the data sources removed."""
    path = Path(previous)
    return norm_path(path.with_name(SUGGESTED_NAME.format(stem=path.stem, suffix=path.suffix)))


def in_the_way(path: PathLike) -> str:
    """Give the path of an existing file that a save to a path would run into, or an empty text."""
    return next((norm_path(item) for item in (Path(path), Path(f"{path}{log.SUFFIX}")) if item.exists()), "")


def earlier_files(previous: PathLike) -> list[str]:
    """List the case file, its logs and its copies made before a folder was added, as they exist."""
    path = Path(previous)
    cases = [path, *sorted(path.parent.glob(f"{glob.escape(path.stem)} (before folder added *){glob.escape(path.suffix)}"))]
    found: list[str] = []
    for item in cases:
        logs = [item.with_name(f"{item.name}{log.SUFFIX}{number}") for number in ("", *(f".{count}" for count in range(1, log.BACKUPS + 1)))]
        found += [norm_path(name) for name in (item, *logs, log.fallback(f"{item.name}{log.SUFFIX}")) if name.exists()]
    return found


def save(previous: str | None, path: str, removal: Removal, kinds: Collection[str], tags: dict[str, Any] | None, waiting: Iterable[Row] = (), progress: Progress | None = None, cancel: Cancel | None = None) -> None:
    """Save the case with the data sources removed to a new file, after checking it."""
    if in_the_way(path):
        raise FileExistsError(f"{in_the_way(path)} already exists, so nothing was saved")
    staging = path + STAGING_SUFFIX
    case = removal.case
    try:
        casefile.save_case(
            staging, case, case.meta, kinds, progress, cancel, kept_tags(tags, removal), case.searches, case.compressed,
            previous=previous or None, embed_from=[] if previous else None, carry_wanted=removal.keeps_file,
        )
        origin = "a case that had not been saved"
        checksums = ""
        if previous:
            origin = f"the case file {norm_path(previous)} (SHA-256 {sha256_file(previous)}), which was not changed"
            checksums = (
                f"; parsed contents checksum before: {casefile.read_meta(previous).get(casefile.DIGEST_KEY, '(none recorded)')}; "
                f"{audit.CHECKSUM_AFTER}{casefile.read_meta(staging)[casefile.DIGEST_KEY]}"
            )
        audit.append(
            staging,
            [*waiting, *(audit.entry(action, detail) for action, detail in tag_entries(tags, removal)), audit.entry(audit.SOURCE_REMOVED, f"{removal.describe()}; made from {origin}{checksums}")],
        )
        found = leftovers(staging, removal.markers)
        if found:
            raise RuntimeError(LEFTOVERS.format(", ".join(f"{table} ({count:,})" for table, count in sorted(found.items()))))
        report = verify.run(staging, progress, cancel)
        if not report.passed:
            raise RuntimeError(f"The new case file did not pass its checks, so it was not saved.\n\n{report.text()}")
        check_cancel(cancel)
        os.rename(staging, path)
    except BaseException:
        Path(staging).unlink(missing_ok=True)
        raise
