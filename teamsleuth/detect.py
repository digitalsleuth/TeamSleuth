"""Tells which folders hold Teams data: Teams app folders and IndexedDB folders that name Teams."""

import os
import re
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any

from dfindexeddb.indexeddb.chromium import record as chrome

from teamsleuth import checked, idbsqlite, log, reading
from teamsleuth.aliases import Cancel
from teamsleuth.idb import APPLE_DOUBLE, LEVELDB_SUFFIXES, SQLITE_NAME_RE, Cancelled, check_cancel
from teamsleuth.schema import CLASSIC_PREFIX
from teamsleuth.teams import MANAGER_RE
from teamsleuth.util import MAC_GROUP_SUFFIX, teams_site

INDEXEDDB_SUFFIX = "indexeddb.leveldb"
COMPARATOR = b"idb_cmp1"
NAME_KEY_PREFIX = b"\x00\x00\x00\x00\xc9"
HOST_RE = re.compile(r"^https?_(?P<host>.+?)_\d+(?=$|[@.])")
APP_FOLDERS = frozenset({"msteams_8wekyb3d8bbwe", "microsoftteams_8wekyb3d8bbwe", "com.microsoft.teams2", "wv2profile_tfw", "wv2profile_tfl"})
APP_SEQUENCES = frozenset({("localcache", "microsoft", "msteams"), ("roaming", "microsoft", "teams"), ("application support", "microsoft", "teams")})
APP_LAYOUT = ("LocalCache", "Microsoft", "MSTeams")


def is_app_folder(path: Path, children: Collection[str] | None = None) -> bool:
    """Tell whether a folder is, or lies inside, the Teams app's own data folder."""
    parts = [part.lower() for part in path.parts]
    if not APP_FOLDERS.isdisjoint(parts) or not APP_SEQUENCES.isdisjoint(zip(parts, parts[1:], parts[2:])):
        return True
    if any(before == "group containers" and part.endswith(MAC_GROUP_SUFFIX) for before, part in zip(parts, parts[1:])):
        return True
    has_first = children is None or any(name.lower() == APP_LAYOUT[0].lower() for name in children)
    return has_first and os.path.isdir(path.joinpath(*APP_LAYOUT))


def is_indexeddb(path: Path) -> bool:
    """Tell whether a folder is a Chromium IndexedDB folder."""
    if path.name.endswith(INDEXEDDB_SUFFIX):
        return True
    try:
        with reading.unrecorded():
            return any(COMPARATOR in reading.read_bytes(manifest) for manifest in path.glob("MANIFEST-*"))
    except OSError:
        return False


def teams_host(text: str | None) -> bool:
    """Tell whether an origin name is that of a Teams site."""
    found: Any = HOST_RE.match(text or "")
    return bool(found) and teams_site(found["host"])


def names_teams(raw_key: bytes) -> bool:
    """Tell whether a raw key names a Teams database."""
    try:
        key = chrome.IndexedDbKey.FromBytes(raw_key)
    except Exception:
        return False
    return isinstance(key, chrome.DatabaseNameKey) and (teams_database(key.database_name) or teams_host(key.origin))


def teams_database(name: str) -> bool:
    """Tell whether a database name is one that Teams uses."""
    return bool(MANAGER_RE.match(name) or name.startswith(CLASSIC_PREFIX))


def _holds_key(folder: Path, wanted: Callable[[bytes], bool], cancel: Cancel | None) -> tuple[bool, bool]:
    """Look through a folder's LevelDB files for a database-name key; say whether it was found and the look was complete."""
    complete = True
    for path in sorted(item for item in folder.iterdir() if item.suffix in LEVELDB_SUFFIXES and not item.name.startswith(APPLE_DOUBLE)):
        check_cancel(cancel)
        try:
            with reading.unrecorded():
                records, _, problem = checked.read(path, lambda: check_cancel(cancel))
        except Cancelled:
            raise
        except Exception:
            complete = False
            continue
        if any(record.key.startswith(NAME_KEY_PREFIX) and wanted(record.key) for record in records):
            return True, True
        complete = complete and not problem
    return False, complete


def holds_database(folder: Path, name: str, cancel: Cancel | None = None) -> tuple[bool, bool]:
    """Tell whether a folder holds a database with this name."""
    return _holds_key(folder, lambda key: database_of(key) == name, cancel)


def database_of(raw_key: bytes) -> str | None:
    """Give the database name that a raw key holds, if it is a name key."""
    try:
        key = chrome.IndexedDbKey.FromBytes(raw_key)
    except Exception:
        return None
    return key.database_name if isinstance(key, chrome.DatabaseNameKey) else None


def sqlite_holds_teams(folder: Path, cancel: Cancel | None = None) -> tuple[bool, bool]:
    """Tell whether a folder of Chromium's SQLite storage holds a Teams database."""
    if teams_host(folder.name):
        return True, True
    complete = True
    for path in sorted(item for item in folder.iterdir() if SQLITE_NAME_RE.match(item.name)):
        check_cancel(cancel)
        try:
            with reading.unrecorded():
                name = idbsqlite.database_name(path)
            if teams_database(name):
                return True, True
        except Cancelled:
            raise
        except Exception as failure:
            complete = False
            log.skipped("IndexedDB database name not read", f"{path}: {type(failure).__name__}: {failure}")
    return False, complete


def holds_teams(folder: Path, cancel: Cancel | None = None) -> tuple[bool, bool]:
    """Tell whether a LevelDB IndexedDB folder holds a Teams database."""
    return (True, True) if teams_host(folder.name) else _holds_key(folder, names_teams, cancel)
