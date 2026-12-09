"""Works out the warnings a case should show: unreadable files, access problems, unverified or stitched records, credentials, and data this program may not interpret."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from teamsleuth import __appname__, credentials, logs, reading
from teamsleuth.aliases import Row
from teamsleuth.idb import BORROWED_FLAGS, DAMAGED_FLAG, DECODER_KEY, LEVELDB_SUFFIXES, LOST_RECORDS, MANIFEST_NOTE, PARTS_FLAG, STITCHED_STATE, STOPPED_RE, TESTED_DECODER, UNVERIFIED, IdbDump, stitched
from teamsleuth.links import CONVERSATION_STORE, SOURCES_SCOPE, TESTED_V8, TOKENS_SCOPE, Link, v8_formats
from teamsleuth.profiles import EMPTY_KEY, merged_sources
from teamsleuth.teams import CLIENTS_KEY, MESSAGE_STORES, db_parts, other_client, store_key
from teamsleuth.util import norm_path, path_of

if TYPE_CHECKING:
    from teamsleuth.teamsbase import TeamsCase

DECODER_RE = re.compile(r"^dfindexeddb (\d+)")
SIGNED_DATABASE_RE = re.compile(r"^database#-\d+$")
SCOPE_KEY = "Scope"
SEARCH_KEY = "Search"
SELECTION_KEY = "Users chosen"
UNOPENED_USERS = "including folders of the user(s)"
STANDARD_ONLY = "Only the standard places for Teams were searched"
WHOLE_ASKED = "The whole of {} was searched, as asked."
WHOLE_FOLDERS = "The whole of each chosen user folder was searched."
SCOPE_LIMIT = "Teams data only, outside the Teams desktop app's own folders."
SCOPE_UNCHECKED = "had files that could not be read, so Teams data in them cannot be ruled out"
UNREAD_HEADING ="Source files that could not be read"
PROBLEMS_HEADING = "Files with access problems"
PROBLEM_COLUMNS = ("What happened", "File or folder", "Why")
PROBLEM_ORDER = (reading.NOT_READ, reading.NOT_EMBEDDED, reading.IN_USE)
CHAT_DATA_WARNING = "CHAT DATA MAY BE MISSING: {count:,} of the files or folders that could not be read belong to IndexedDB storage, which is where Teams keeps conversations and messages. A table that is empty or short does not show that there was nothing."
NOT_READ_WARNING = "{count:,} FILE(S) OR FOLDER(S) COULD NOT BE READ, and what they hold is not in this case. A folder that could not be opened may hold anything, chat data included. Everything that could be read was parsed. They are listed under “{heading}”.{advice}"
CLOSE_ADVICE = " Where another program holds a file, close it (Teams, or the browser) and parse again, or parse a copy or a disk image of the data."
ADMIN_ADVICE = " Where access was denied, run {program} as administrator, or work from a copy or a disk image that your account can read."
NOT_EMBEDDED_WARNING = "{count:,} SOURCE FILE(S) ARE NOT EMBEDDED in this case file, because they could not be read when it was saved. They cannot be recovered from the case, so keep the originals. They are listed under “{heading}”."
IN_USE_WARNING = "{count:,} file(s) could be read only by sharing them with the program that had them open, so what they held may have been changing as they were read. Other files a running program is using, chat databases among them, can open as usual and are NOT marked. For a settled picture, close that program and parse again, or work from a copy or a disk image. The marked files are listed under “{heading}”."
NOT_IN_FOLDER = "listed in the MANIFEST but not in the folder"
BORROWED_WARNINGS = (
    " passed their own checksum, but their database or store name was found only in data that failed. They are interpreted using that name, and table rows built from them are not marked “unverified”. If the name is wrong, so is that interpretation.",
    " passed their own checksum, but the link to their external value file was found only in data that failed. The value shown may belong to another record.",
)

CLASSIC_PREFIX = "skypexspaces-"
CLASSIC_MIN_RECORDS = 20
EMPTY_SHARE = 0.5
MIN_MESSAGES = 20
KNOWN_MANAGERS = frozenset(
    {
        "PlatformAppsCacheDataManager", "activity-manager", "adaptive-cards-v2-manager", "app-definition-images-manager", "app-definitions-manager",
        "app-policy-manager", "app-suggestions-manager", "apps-rating-tracker-manager", "apps-usage-manager", "artifacts-manager", "bot-dynamic-commands", "buddy-manager",
        "calendar", "call-history-manager", "capiv3-contacts-manager", "channel-info-pane-manager", "chat-info-pane-manager",
        "chat-installed-apps-manager", "consumption-horizon-manager", "conversation-folder-manager", "conversation-manager",
        "discover-surface-manager", "emoji-manager", "esp-state-manager", "files-mru-manager", "files-thumbnail-blob-content-manager",
        "get-all-channels-manager", "mentions-manager", "messaging-slice-manager", "offline-actions-manager", "p2p-shared-manager", "people-targeting-manager",
        "personal-attendant-manager", "platform-store-manager", "policies-manager", "presence-manager", "priority-contacts-manager", "profiles", "recommendedteams",
        "replychain-manager", "replychain-metadata-manager", "search-history-manager", "sensitivitylabel", "settings-tracker-manager",
        "streams-replychain-manager", "substrate-suggestions-manager", "syncstate-manager", "tabs-adaptor-manager", "team-installed-apps-manager",
        "teams-grid-view-manager", "tenant-directory-manager", "tenant-manager", "translation-manager", "user-feature-settings-manager", "user-installed-apps-manager",
        "user-preferences-manager", "usr-app-request-manager",
    }
)


def plain(warning: Iterable[str | Link]) -> str:
    """Give a warning as plain text, with each link as its text."""
    return "".join(part.text if isinstance(part, Link) else part for part in warning)


def _unread(dump: IdbDump, name: str, error: str, count: int | None = None) -> Row:
    """Describe a source file that could not be read in full."""
    for path in (Path(dump.path, name), Path(dump.path)):
        error = error.replace(path.as_posix(), norm_path(path))
    return {
        "name": name,
        "folder": dump.path,
        "path": str(path_of(dump.path) / name) if any(name == item for item, _ in dump.files) else "",
        "records": count,
        "error": error,
        "in_use": name in dump.active_files if dump.active_files else None,
    }


def unread_in(dump: IdbDump) -> list[Row]:
    """List the source files of a dump that could not be read in full."""
    found: list[Row] = []
    for note in dump.messages:
        stopped = STOPPED_RE.match(note)
        if stopped:
            found.append(_unread(dump, stopped["name"], stopped["error"], int(stopped["count"])))
        elif note.startswith(MANIFEST_NOTE):
            found.append(_unread(dump, "MANIFEST", note.removeprefix(MANIFEST_NOTE)))
    present = {item for item, _ in dump.files}
    return found + [_unread(dump, name, NOT_IN_FOLDER) for name in dump.active_files if name.endswith(LEVELDB_SUFFIXES) and name not in present]


def unread_lines(dump: IdbDump) -> list[str]:
    """Describe each source file of a dump that could not be read in full, one line each."""
    return [f"{item['name']}: {item['error']}" + ("" if item["records"] is None else f" ({item['records']:,} records read)") for item in unread_in(dump) if item["name"] != "MANIFEST"]


def unread_files(case: TeamsCase) -> list[Row]:
    """List the source files of a case that could not be read in full."""
    return [item for dump in case.dumps for item in unread_in(dump)]


def ordered_problems(problems: Iterable[Row]) -> list[Row]:
    """Put file access problems in the order they are shown."""
    return sorted(problems, key=lambda item: (PROBLEM_ORDER.index(item["problem"]), item["path"].lower()))


def access_warnings(problems: Sequence[Row]) -> list[list[Any]]:
    """Give the warnings for files that could not be read or embedded, or were read while in use."""
    found = Counter(item["problem"] for item in problems)
    reasons = {item["reason"] for item in problems if item["problem"] == reading.NOT_READ}
    advice = (CLOSE_ADVICE if reasons & {reading.OPEN_ELSEWHERE, reading.PART_LOCKED} else "") + (ADMIN_ADVICE.format(program=__appname__) if reading.DENIED in reasons else "")
    said = ((reading.NOT_READ, NOT_READ_WARNING), (reading.NOT_EMBEDDED, NOT_EMBEDDED_WARNING), (reading.IN_USE, IN_USE_WARNING))
    chats = sum(item["problem"] == reading.NOT_READ and reading.INDEXEDDB_FOLDER in path_of(item["path"]).parts for item in problems)
    return [
        *([[CHAT_DATA_WARNING.format(count=chats)]] if chats else []),
        *([text.format(count=found[problem], heading=PROBLEMS_HEADING, advice=advice)] for problem, text in said if found[problem]),
    ]


def schema_warnings(case: TeamsCase) -> list[list[Any]]:
    """Give the warnings a case should show, each a list of text and links."""
    records = [record for dump in case.dumps if dump.kind == "indexeddb" for record in dump.records if record.state != UNVERIFIED]
    warnings = access_warnings(case.file_problems)
    empty = "; ".join(f"{name} ({account.get('folder')})" for name, account in sorted((case.accounts or {}).items()) if account.get("empty"))
    if empty := (case.info or {}).get(EMPTY_KEY) or empty:
        warnings.append(
            [
                "NO USABLE TEAMS DATA WAS FOUND in: ",
                empty,
                ". Teams may be installed there, but no database or file in it could be used. Nothing from those folders is in this case. ",
                Link("Show the data sources.", SOURCES_SCOPE, "all"),
            ]
        )
    unverified = sum(record.state == UNVERIFIED for dump in case.dumps for record in dump.records)
    if unverified:
        warnings.append(
            [
                Link(f"{unverified:,} record(s)", "raw", "state", UNVERIFIED),
                " were decoded from data that failed its checksum, or that could not be checked or proven whole. They may be altered, wrong, or not belong to that database at all. They are marked “unverified”, here and in any table rows built from them, and do not change the state of other records.",
            ]
        )
    pieced = sum(stitched(record) for dump in case.dumps for record in dump.records)
    if pieced:
        warnings.append(
            [
                Link(f"{pieced:,} of the unverified record(s)", "raw", "flag", PARTS_FLAG),
                f" MAY BE STITCHED TOGETHER FROM UNRELATED DATA: text in them, and in any table row built from them, may never have been stored as shown. The risk can be very high. In tests on made-up data, about 4 in 10 such values were wrong in histories made with Python’s SQLite, and in histories written by Edge, 195 of 205 read from the write-ahead log were wrong. How many are wrong in this case is not known. Those rows and records say “{STITCHED_STATE}”. Do not rely on one without other support.",
            ]
        )
    unnamed = sum(bool(SIGNED_DATABASE_RE.match(str(record.database))) for dump in case.dumps for record in dump.records)
    if unnamed:
        warnings.append(
            [
                f"{unnamed:,} RAW RECORD(S) IN THIS CASE HAVE NO DATABASE NAME, because the early version that saved it read database numbers from 128 upwards wrongly. "
                "Tables built from those databases can be empty or short, such as Calendar, Files, Markers, Tabs or Team tags, with nothing else to say so. Parse the source folder(s) again."
            ]
        )
    lost = sum(dump.stats.get(LOST_RECORDS, 0) for dump in case.dumps)
    if lost:
        warnings.append([f"{lost:,} STORED RECORD(S) ARE NOT IN THIS CASE, because their keys could not be read. Whatever they hold is missing from every table and from searches. The program log (Help → View log…) names the first of them."])
    if logs.NOT_CORRECTED in (case.info or {}).get(logs.TIMES_KEY, ""):
        warnings.append([f"SOME LOG TIMES IN THIS CASE ARE STILL LATE. See “{logs.TIMES_KEY}” below."])
    tokens = len(credentials.flagged(case))
    cached = credentials.cache_count(case)
    logged = credentials.log_count(case)
    if tokens or cached or logged:
        found: list[Any] = [Link(f"{tokens:,} raw record(s)", "raw", "flag", credentials.FLAG)] if tokens else []
        if cached:
            found += [" and " if found else "", f"{cached:,} web cache address or header set(s)"]
        if logged:
            found += [" and " if found else "", f"{logged:,} web client log entry(ies)"]
        warnings.append(
            [
                "THIS CASE HOLDS READABLE SIGN-IN TOKENS, or text shaped like them, in ",
                *found,
                ". They are credentials and some may still work; this program does not test them. Handle the case, its copies, and any export or report that includes them accordingly. Nothing is hidden or removed. "
                f"{credentials.NOT_CHECKED} ",
                Link("Show each token: who it is for, what for, until when and where it is stored.", TOKENS_SCOPE, "all"),
            ]
        )
    keyed = len(credentials.flagged(case, credentials.KEY_FLAG))
    if keyed:
        warnings.append(
            [
                "THIS CASE HOLDS STORED PRIVATE OR SECRET KEYS, in ",
                Link(f"{keyed:,} raw record(s)", "raw", "flag", credentials.KEY_FLAG),
                ". They are encryption or signing keys, or certificates with their private keys, and some may still be in use; the bytes of a PBKDF2 key can be a password. This program does not use or test them. "
                "Handle the case, its copies, and any export or report that includes them accordingly. Nothing is hidden or removed. "
                f"{credentials.KEYS_NOT_CHECKED}",
            ]
        )
    used = DECODER_RE.match((case.info or {}).get(DECODER_KEY, ""))
    if used and int(used.group(1)) < int(TESTED_DECODER):
        warnings.append(
            [
                f"DO NOT RELY ON THESE RESULTS. This data was parsed with {(case.info or {})[DECODER_KEY]}, which is older than dfindexeddb {TESTED_DECODER}, the version this program was tested with. "
                "An older version can miss most conversations, messages and people without reporting an error. Update dfindexeddb for the Python that runs this program, or run it with a Python that has the newer version, then parse the folder again."
            ]
        )
    for flag, what in zip(BORROWED_FLAGS, BORROWED_WARNINGS):
        borrowed = sum(flag in record.flags for dump in case.dumps for record in dump.records)
        if borrowed:
            warnings.append([Link(f"{borrowed:,} record(s)", "raw", "flag", flag), what])
    scope = (case.info or {}).get(SCOPE_KEY, "")
    if scope and not any(dump.kind == "indexeddb" for dump in case.dumps):
        warnings.append(["No Teams data was found. Outside the Teams desktop app's own folders, only IndexedDB folders that contain Teams data are read."])
    if SCOPE_UNCHECKED in scope:
        warnings.append([f"Some IndexedDB folders were left out although parts of them could not be read, so Teams data in them cannot be ruled out. See “{SCOPE_KEY}” below."])
    if UNOPENED_USERS in (case.info or {}).get(SEARCH_KEY, ""):
        warnings.append([f"Some folders belonging to users could not be opened, so their Teams data may be missing. See “{SEARCH_KEY}” below. Run the program as administrator, or work from a copy or image of the drive."])
    if merged_sources(case):
        warnings.append(
            ["DATA FROM SEVERAL SOURCES MAY BE MERGED IN THIS CASE. It was parsed by an earlier version that could combine identical items from different folders into one row showing only one of them, and used one account’s point of view. Parse the source folders again."]
        )
    if CLIENTS_KEY not in (case.info or {}):
        skipped = Counter(other_client(record.database) for record in records if store_key(record) in MESSAGE_STORES and other_client(record.database))
        if skipped:
            warnings.append(
                [
                    f"MESSAGES ARE MISSING FROM THIS CASE. It was saved by an earlier version, which did not read the message databases of other Teams clients ({', '.join(f'{name}: {count:,} records' for name, count in sorted(skipped.items()))}). "
                    "Parse the source folders again."
                ]
            )
    damaged = sum(DAMAGED_FLAG in record.flags for dump in case.dumps for record in dump.records)
    if damaged:
        warnings.append(
            [
                Link(f"{damaged:,} record(s)", "raw", "flag", DAMAGED_FLAG),
                " were read only from database files that could not be read in full. They can be old or deleted data: a state of “current” only means that no newer version was read.",
            ]
        )
    needed = sum(1 for item in unread_files(case) if item["in_use"] is not False)
    if needed:
        warnings.append(
            [f"{needed:,} source file(s) that are, or may be, in use by their database could not be read in full, so current data may be missing or record states may be wrong. They are listed under “{UNREAD_HEADING}” below."]
        )
    for database, count in Counter(record.database for record in records if record.database.startswith(CLASSIC_PREFIX)).items():
        if count >= CLASSIC_MIN_RECORDS:
            warnings.append(
                [
                    f"Classic (Electron) Teams data was found: {count:,} records in the database ",
                    Link(database, "raw", "database", database),
                    ". This program interprets new Teams, so the conversations, messages and people of classic Teams are not extracted. The records are still in Raw records, Search and the Web cache.",
                ]
            )
    stores = Counter(store_key(record) for record in records)
    if stores[CONVERSATION_STORE] and not case.conversations:
        warnings.append(
            [
                Link(f"{stores[CONVERSATION_STORE]:,} conversation records", "raw", "conversations"),
                " were read but no conversation could be built from them. This Teams version probably stores them in a layout this program does not know; use Raw records.",
            ]
        )
    message_records = sum(count for store, count in stores.items() if store in MESSAGE_STORES)
    if message_records and not (case.messages or case.notifications):
        warnings.append(
            [
                Link(f"{message_records:,} message records", "raw", "messages"),
                " were read but no message could be built from them. This Teams version probably stores them in a layout this program does not know; use Raw records.",
            ]
        )
    if len(case.messages) >= MIN_MESSAGES and sum(1 for message in case.messages if not message["time"]) > EMPTY_SHARE * len(case.messages):
        warnings.append(
            [
                Link("Most messages have no time stamp", "messages", "untimed"),
                ", which suggests the message layout of this Teams version differs from the one this program was written for. Check the messages against Raw records.",
            ]
        )
    unknown = Counter(manager for manager in (db_parts(record.database)[0] for record in records) if manager and manager not in KNOWN_MANAGERS)
    if unknown:
        listed: list[Any] = []
        for name, count in unknown.most_common():
            listed += [", " if listed else "", Link(name, "raw", "manager", name), f" ({count:,})"]
        warnings.append(
            [
                f"{len(unknown):,} Teams data store(s) were not seen in the data this program was developed with, so they are shown only as raw records: ",
                *listed,
                ". A newer Teams version may have added data this program does not interpret.",
            ]
        )
    newest = max((number for dump in case.dumps for record in dump.records for number in v8_formats(record)), default=0)
    if newest > TESTED_V8:
        warnings.append(
            [
                Link(f"Some records use V8 serialization format {newest}", "raw", "newer_v8"),
                f"; this program was tested with formats up to {TESTED_V8}. Check decoded values against the original application.",
            ]
        )
    return warnings
