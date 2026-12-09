"""Searches source folders for Teams data and sorts what it finds into artifacts: databases, caches, logs and other files."""

import os
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from teamsleuth import detect, firefox, idbsqlite, ldb, log, logs, reading, safari
from teamsleuth.aliases import Cancel, Progress
from teamsleuth.downloads import HISTORY_NAME
from teamsleuth.files import SIDECAR_SUFFIXES, is_sqlite
from teamsleuth.idb import APPLE_DOUBLE, check_cancel
from teamsleuth.profiles import is_link, root_labels, windows_user
from teamsleuth.schema import SCOPE_LIMIT, SCOPE_UNCHECKED, UNOPENED_USERS
from teamsleuth.util import full_folder, human_size, long_path, norm_path, tail_path, walk

SYSTEM_STORE = ("windows", "winsxs")
UNREADABLE_USER = "unreadable_user"
PROGRESS_EVERY = 100
PROGRESS_PARTS = 3
SCOPE_COUNTS = ("teams_indexeddb", "other_indexeddb", "other_databases", "cache_folders", "other_files")
KIND_INDEXEDDB = "indexeddb"
KIND_SQLITE = "sqlite"
KIND_JSON = "json"
KIND_LOG = "log"
KIND_TEXT = "text"
KIND_CACHE = "cache"
KIND_OTHER = "other"
KIND_LABELS = {
    KIND_INDEXEDDB: "IndexedDB",
    ldb.KIND_LOCAL: "Local Storage",
    ldb.KIND_SESSION: "Session Storage",
    ldb.KIND_SERVICE_WORKER: "Service Worker DB",
    ldb.KIND_GENERIC: "Other LevelDB",
    KIND_SQLITE: "SQLite database",
    KIND_JSON: "JSON / settings",
    KIND_LOG: "Log files",
    KIND_TEXT: "Text / config",
    KIND_CACHE: "Cache (HTTP / Cache Storage)",
    KIND_OTHER: "Other files",
}
AUTO_KINDS = (KIND_INDEXEDDB, ldb.KIND_LOCAL, ldb.KIND_SESSION, ldb.KIND_SERVICE_WORKER)
CACHE_DIRS = frozenset(
    {
        "Cache",
        "Code Cache",
        "GPUCache",
        "CacheStorage",
        "GrShaderCache",
        "ShaderCache",
        "DawnGraphiteCache",
        "GraphiteDawnCache",
        "blob_storage",
        "ScriptCache",
        "Cache_Data",
    }
)
JSON_NAMES = frozenset(
    {
        "Preferences",
        "Secure Preferences",
        "Local State",
        "Network Persistent State",
        "TransportSecurity",
    }
)
TEXT_SUFFIXES = frozenset({".conf", ".txt", ".ini"})
LOG_SUFFIXES = frozenset({".log", ".old"})
SKIP_SUFFIXES = frozenset({".etl", ".dat", ".time", ".bin", ".ico", ".png", ".jpg", ".jpeg", ".pma"})
JSON_LIMIT = 8 * 1024 * 1024
LONE_JOURNAL = "a database’s journal file, without the database"
WHITEBOARD_SUFFIX = ".whiteboard"
WHITEBOARD_NOTE = "Microsoft Whiteboard file"
Tally = Counter[Any]


@dataclass
class Artifact:
    kind: str
    path: str
    rel: str
    size: int
    note: str = ""

    @property
    def label(self) -> str:
        """Give the kind in words."""
        return KIND_LABELS.get(self.kind, self.kind)

    @property
    def auto(self) -> bool:
        """Tell whether this kind of artifact is parsed automatically."""
        return self.kind in AUTO_KINDS


def _is_leveldb(names: Iterable[str]) -> bool:
    """Tell whether file names are those of a LevelDB folder."""
    return "CURRENT" in names and any(name.startswith("MANIFEST-") for name in names)


def _leveldb_kind(path: Path) -> str:
    """Give the kind of a LevelDB folder from where it is."""
    if detect.is_indexeddb(path):
        return KIND_INDEXEDDB
    if path.parent.name == "Local Storage":
        return ldb.KIND_LOCAL
    if path.name == "Session Storage":
        return ldb.KIND_SESSION
    if path.name == "Database" and path.parent.name == "Service Worker":
        return ldb.KIND_SERVICE_WORKER
    return ldb.KIND_GENERIC


def _size(path: str | Path) -> int:
    """Give the size of a file, however long its path is."""
    return os.path.getsize(long_path(path))


def _is_linked(current: str, name: str) -> bool:
    """Tell whether a folder met while walking is a link."""
    return is_link(long_path(os.path.join(current, name)))


def _tree_size(path: str | Path) -> tuple[int, int]:
    """Give the total size and the number of the files under a folder."""
    total = count = 0
    for current, _, files in walk(path):
        for name in files:
            try:
                total += _size(os.path.join(current, name))
                count += 1
            except OSError:
                pass
    return total, count


def _classify_file(path: Path) -> str | None:
    """Give the kind of a file; None for files that are only side files of others."""
    suffix = path.suffix.lower()
    name = path.name
    if name.endswith(SIDECAR_SUFFIXES) or name in ("LOCK", "LOG", "LOG.old", "CURRENT"):
        return None
    if suffix in SKIP_SUFFIXES:
        return KIND_OTHER
    if is_sqlite(path):
        return KIND_SQLITE
    if suffix == ".json" or name in JSON_NAMES:
        return KIND_JSON if _size(path) <= JSON_LIMIT else KIND_OTHER
    if suffix in LOG_SUFFIXES or ".log" in name:
        return KIND_LOG
    if suffix in TEXT_SUFFIXES:
        return KIND_TEXT
    return KIND_OTHER


def _rel(path: Path, root: Path) -> str:
    """Give a path relative to the root."""
    return norm_path(path.relative_to(root))


def _blob_store(path: Path, rel: str, note: str = "IndexedDB blob store") -> Artifact:
    """Make an artifact for an IndexedDB blob store."""
    size, count = _tree_size(path)
    return Artifact(KIND_OTHER, norm_path(path), rel, size, f"{note}, {count} files")


def _private_artifacts(folder: Path, root: Path) -> list[Artifact]:
    """Make artifacts for a Firefox private file system folder: its database and its files."""
    database = folder / firefox.PRIVATE_DATABASE
    found = [Artifact(KIND_SQLITE, norm_path(database), _rel(database, root), _size(database), f"{firefox.LABEL} private file system: the names of its files")]
    for path, name in firefox.private_files(folder):
        try:
            size = _size(path)
            kind = KIND_LOG if size and logs.is_web_log(path) else KIND_OTHER
        except OSError:
            log.skipped("File could not be read while searching", str(path))
            continue
        said = f"Teams web client log, {firefox.LABEL}" if kind == KIND_LOG else f"{firefox.LABEL} private file"
        found.append(Artifact(kind, norm_path(path), _rel(path, root), size, f"{said}; the site named it {name}" if name else f"{said}; no name is recorded for it"))
    return found


def _safari_artifacts(folder: Path, root: Path, tally: Tally) -> list[Artifact]:
    """Make artifacts for the files in a Safari private file system folder."""
    found: list[Artifact] = []
    for current, dirs, files in walk(folder, lambda error: _unreadable(error, root, tally)):
        dirs[:] = [name for name in dirs if not _is_linked(current, name)]
        for name in files:
            if name.startswith(APPLE_DOUBLE):
                continue
            path = Path(current) / name
            try:
                size = _size(path)
            except OSError:
                log.skipped("File could not be read while searching", str(path))
                continue
            kind = KIND_LOG if size and logs.is_web_log(path) else KIND_OTHER
            said = f"Teams web client log, {safari.LABEL}" if kind == KIND_LOG else f"{safari.LABEL} private file"
            found.append(Artifact(kind, norm_path(path), _rel(path, root), size, said))
    return found


def add_matched_blob_stores(artifacts: list[Artifact], dumps: Iterable[Any], roots: Iterable[str | Path] = (), tally: Tally | None = None) -> None:
    """Add the blob stores that were matched to databases by blob numbers and sizes."""
    sources = {item.path: item for item in artifacts}
    for dump in dumps:
        source = sources.get(dump.path)
        if source and dump.blob_dir and dump.blob_dir not in sources:
            blob = Path(dump.blob_dir)
            if tally and any(blob.is_relative_to(norm_path(root)) for root in roots) and not detect.is_app_folder(blob):
                tally["other_files"] -= _tree_size(blob)[1]
            artifacts.append(_blob_store(blob, norm_path(Path(source.rel).parent / blob.name), "IndexedDB blob store matched by blob numbers and sizes"))
            sources[dump.blob_dir] = artifacts[-1]


def scope_note(tally: Tally) -> str:
    """Say what was read and what was left out of the folders searched."""
    if not any(tally[name] for name in SCOPE_COUNTS):
        return ""
    text = (
        f"{SCOPE_LIMIT} Read {tally['teams_indexeddb']:,} IndexedDB folder(s) holding Teams data. Left out {tally['other_indexeddb']:,} IndexedDB folder(s) without it, "
        f"{tally['other_databases']:,} other database folder(s), {tally['cache_folders']:,} cache folder(s) and {tally['other_files']:,} other file(s)."
    )
    return text + (f" {tally['unchecked']:,} of the IndexedDB folder(s) left out {SCOPE_UNCHECKED}." if tally["unchecked"] else "")


def search_note(tally: Tally) -> str:
    """Say what the search could not reach."""
    parts: list[str] = []
    if tally["unreadable"]:
        users = sorted(name[1] for name in tally if isinstance(name, tuple) and name[0] == UNREADABLE_USER)
        parts.append(f"{tally['unreadable']:,} folder(s) could not be opened" + (f", {UNOPENED_USERS} {', '.join(users)}" if users else "") + " (the log lists them).")
    if tally["links"]:
        parts.append(f"{tally['links']:,} folder link(s) (junctions or symbolic links) were not followed.")
    if tally["system_folders"]:
        parts.append(f"{tally['system_folders']:,} Windows component store folder(s) were not searched.")
    if tally["failed_caches"]:
        parts.append(f"{tally['failed_caches']:,} cache folder(s) could not be read (the log lists them).")
    return " ".join(parts)


def _is_component_store(path: Path, name: str) -> bool:
    """Tell whether a folder is the Windows component store."""
    return name.lower() == SYSTEM_STORE[1] and path.name.lower() == SYSTEM_STORE[0] and os.path.isdir(path / "System32")


def _unreadable(error: OSError, root: Path, tally: Tally) -> None:
    """Note a folder that could not be opened."""
    tally["unreadable"] += 1
    user = windows_user(error.filename, root)
    if user:
        tally[(UNREADABLE_USER, user)] += 1
    log.skipped("Folder could not be opened while searching", f"{error.filename}: {error.strerror}")
    path = Path(error.filename)
    if detect.is_app_folder(path) or path.name == reading.INDEXEDDB_FOLDER or any(detect.teams_host(part) for part in path.parts):
        reading.refuse(path, reading.why(error))


def discover(root: str | Path, cancel: Cancel | None = None, tally: Tally | None = None, progress: Progress | None = None) -> list[Artifact]:
    """Search a folder for Teams data and list what is found."""
    root = Path(full_folder(root))
    tally = Counter() if tally is None else tally
    artifacts: list[Artifact] = []
    app_folders: dict[Path, bool] = {}

    for number, (current, dirs, files) in enumerate(walk(root, lambda error: _unreadable(error, root, tally))):
        check_cancel(cancel)
        if progress and number % PROGRESS_EVERY == 0:
            progress(f"Searched {number:,} folders — {tail_path(current, PROGRESS_PARTS)}")
        path = Path(current)
        rel = _rel(path, root) if path != root else "."
        for name in list(dirs):
            if _is_component_store(path, name):
                tally["system_folders"] += 1
                dirs.remove(name)
            elif _is_linked(current, name):
                tally["links"] += 1
                dirs.remove(name)
        in_app = app_folders[path] = app_folders.get(path.parent, False) or detect.is_app_folder(path, dirs)
        if safari.CACHE_FOLDER in dirs and safari.is_cache_folder(path / safari.CACHE_FOLDER):
            dirs.remove(safari.CACHE_FOLDER)
            if in_app or detect.teams_site(safari.host_of(path)):
                size, count = _tree_size(path / safari.CACHE_FOLDER)
                artifacts.append(Artifact(KIND_CACHE, norm_path(path / safari.CACHE_FOLDER), _rel(path / safari.CACHE_FOLDER, root), size, f"{count} files, {human_size(size)}, {safari.LABEL}"))
            else:
                tally["cache_folders"] += 1
        if safari.is_database_folder(path, files) or safari.is_storage_folder(path, files):
            dirs[:] = []
            if not in_app and not detect.teams_site(safari.host_of(path.parent)):
                tally["other_indexeddb"] += 1
                continue
            size, count = _tree_size(path)
            kind = KIND_INDEXEDDB if path.name == safari.IDB_FOLDER else ldb.KIND_LOCAL
            artifacts.append(Artifact(kind, norm_path(path), rel, size, f"{count} files, {safari.LABEL}"))
            continue
        if safari.is_private_folder(path):
            dirs[:] = []
            if not in_app and not detect.teams_site(safari.host_of(path.parent)):
                tally["other_databases"] += 1
                continue
            artifacts.extend(_safari_artifacts(path, root, tally))
            continue
        if firefox.is_database_folder(path, files):
            dirs[:] = []
            if not in_app:
                if not detect.teams_site(firefox.origin_parts(path.parent.name)[0]):
                    tally["other_indexeddb"] += 1
                    continue
                tally["teams_indexeddb"] += 1
            size, count = _tree_size(path)
            artifacts.append(Artifact(KIND_INDEXEDDB, norm_path(path), rel, size, f"{count} files, {firefox.LABEL}"))
            continue
        if firefox.is_storage_folder(path, files):
            dirs[:] = []
            if not in_app and not detect.teams_site(firefox.origin_parts(path.parent.name)[0]):
                tally["other_databases"] += 1
                continue
            size, count = _tree_size(path)
            artifacts.append(Artifact(ldb.KIND_LOCAL, norm_path(path), rel, size, f"{count} files, {firefox.LABEL}"))
            continue
        if firefox.is_cache_folder(path, files):
            dirs[:] = []
            if not in_app and not detect.teams_site(firefox.origin_parts(path.parent.name)[0]):
                tally["cache_folders"] += 1
                continue
            size, count = _tree_size(path)
            artifacts.append(Artifact(KIND_CACHE, norm_path(path), rel, size, f"{count} files, {human_size(size)}, {firefox.LABEL}"))
            continue
        if firefox.is_private_folder(path, files):
            dirs[:] = []
            if not in_app and not detect.teams_site(firefox.origin_parts(path.parent.name)[0]):
                tally["other_databases"] += 1
                continue
            artifacts.extend(_private_artifacts(path, root))
            continue
        if idbsqlite.is_database_folder(path, files):
            dirs[:] = []
            if not in_app:
                found, complete = detect.sqlite_holds_teams(path, cancel)
                if not found:
                    tally["other_indexeddb"] += 1
                    tally["unchecked"] += not complete
                    continue
                tally["teams_indexeddb"] += 1
            size, count = _tree_size(path)
            artifacts.append(Artifact(KIND_INDEXEDDB, norm_path(path), rel, size, f"{count} files, {idbsqlite.LABEL}"))
            continue
        host = firefox.origin_parts(path.name)[0]
        described = firefox.SITE_FILE if host and firefox.SITE_FILE in files and (in_app or detect.teams_site(host)) else ""
        if described:
            try:
                artifacts.append(Artifact(KIND_OTHER, norm_path(path / described), _rel(path / described, root), _size(path / described), firefox.site_note(path / described)))
            except OSError:
                log.skipped("File could not be read while searching", str(path / described))
        if _is_leveldb(set(files)):
            kind = _leveldb_kind(path)
            if not in_app:
                dirs[:] = []
                if kind != KIND_INDEXEDDB:
                    tally["other_databases"] += 1
                    continue
                found, complete = detect.holds_teams(path, cancel)
                if not found:
                    tally["other_indexeddb"] += 1
                    tally["unchecked"] += not complete
                    continue
                tally["teams_indexeddb"] += 1
            size, count = _tree_size(path)
            note = "" if kind in AUTO_KINDS else "parsed on demand"
            artifacts.append(Artifact(kind, norm_path(path), rel, size, f"{count} files {note}".strip()))
            if kind == KIND_INDEXEDDB:
                blob = path.with_name(f"{path.name.removesuffix('.leveldb')}.blob")
                if os.path.isdir(blob):
                    artifacts.append(_blob_store(blob, norm_path(blob.relative_to(root)) if blob.is_relative_to(root) else blob.name))
            dirs[:] = []
            continue
        pruned = [name for name in dirs if name in CACHE_DIRS or name.endswith(".blob")]
        for name in pruned:
            if name.endswith(".blob"):
                continue
            if not in_app:
                tally["cache_folders"] += 1
                continue
            size, count = _tree_size(path / name)
            if count:
                artifacts.append(
                    Artifact(KIND_CACHE, norm_path(path / name), _rel(path / name, root), size, f"{count} files, {human_size(size)}")
                )
        dirs[:] = [name for name in dirs if name not in pruned]
        if not in_app:
            boards = [path / name for name in files if name.lower().endswith(WHITEBOARD_SUFFIX)]
            for file in boards:
                try:
                    artifacts.append(Artifact(KIND_OTHER, norm_path(file), _rel(file, root), _size(file), WHITEBOARD_NOTE))
                except OSError:
                    continue
            tally["other_files"] += len(files) - bool(described) - len(boards)
            continue
        for name in files:
            if name == described:
                continue
            file = path / name
            try:
                ending = next((item for item in SIDECAR_SUFFIXES if name.endswith(item)), "")
                if ending and name.removesuffix(ending) not in files:
                    if _size(file):
                        artifacts.append(Artifact(KIND_OTHER, norm_path(file), _rel(file, root), _size(file), LONE_JOURNAL))
                    continue
                file_kind = _classify_file(file)
                if file_kind is None:
                    continue
                size = _size(file)
                beside = [item for item in SIDECAR_SUFFIXES if name + item in files]
                filled = [item for item in beside if _size(path / (name + item))]
                if not size and not filled:
                    continue
                if beside and (not size or reading.was_refused(file)) or name == HISTORY_NAME and reading.was_refused(file):
                    file_kind = KIND_SQLITE
                note = f"with {', '.join(filled)}" if file_kind == KIND_SQLITE and filled else ""
                artifacts.append(Artifact(file_kind, norm_path(file), _rel(file, root), size, note))
            except OSError:
                continue
    artifacts.sort(key=lambda item: (item.kind, item.rel.lower()))
    return artifacts


def discover_all(roots: Sequence[str], cancel: Cancel | None = None, tally: Tally | None = None, progress: Progress | None = None, labels: Sequence[str] | None = None) -> list[Artifact]:
    """Search several folders; each artifact's relative path starts with its folder's label."""
    if len(roots) == 1 and not labels:
        return discover(roots[0], cancel, tally, progress)
    found: list[Artifact] = []
    for root, label in zip(roots, labels or root_labels(roots)):
        found.extend(replace(item, rel=norm_path(Path(label) / item.rel)) for item in discover(root, cancel, tally, progress))
    found.sort(key=lambda item: (item.kind, item.rel.lower()))
    return found
