"""Finds cached documents that Teams data refers to in other storage areas of a browser profile."""

from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

from teamsleuth import detect, firefox, fluid, idb, idbsqlite, log, schema, teams
from teamsleuth.aliases import Cancel, Progress
from teamsleuth.idb import IdbDump, IdbRecord
from teamsleuth.profiles import is_link
from teamsleuth import reading
from teamsleuth.reading import sha256_file
from teamsleuth.util import norm_path

FLAG = "linked-document"
BUCKETS = "WebStorage"
INDEXEDDB = "IndexedDB"
FIREFOX_CACHE_FILE = f"1510573831felhuciadCDrreiv{idb.FIREFOX_SUFFIX}"
INFO_KEY = "Cached documents Teams data refers to"
INFO_NOTE = (
    "Some storage of a browser profile holds no database named for Teams, but Teams data of that profile refers to a document cached in it: the drive and item IDs in the reference hash to the cached "
    "document’s ID. Only the cache records of such documents are in this case. Nothing else of that storage is, whatever the Scope entry counts as left out. Its database files are NOT embedded in a saved "
    "case, because they can hold other documents, so views of those files need the original folder; their SHA-256 values are those of the files when parsed. {details}"
)
DETAIL = "{folder}: {records:,} record(s) for {documents:,} document(s), referred to by {ways}{chats}. Files: {files}."
LEFT_OUT = " {count:,} cached copy(ies) of such documents that may be stitched together were left out, as they could hold part of another document."
UNCHECKED = "{count:,} other storage area(s) of a Teams browser profile could not be checked for cached documents that Teams data refers to (the log lists them)."


def _profile_of(path: str | Path, in_firefox: bool) -> Path | None:
    """Find the browser profile folder that a storage folder lies in."""
    parts = Path(path).parts
    if in_firefox:
        found = firefox.profile_of(parts)
        return Path(*found[0]) if found else None
    for marker in (BUCKETS, INDEXEDDB):
        places = [number for number, part in enumerate(parts) if part.lower() == marker.lower()]
        if places:
            return Path(*parts[: places[-1]])
    return None


def _reachable(folder: Path, profile: Path, roots: list[Path]) -> bool:
    """Tell whether a folder is inside a searched root and not behind a link."""
    if not any(folder.is_relative_to(root) for root in roots):
        return False
    return not any(is_link(above) for above in [folder, *folder.parents] if above != profile and above.is_relative_to(profile))


def _patterns(in_firefox: bool) -> tuple[str, ...]:
    """Give the patterns of the storage folders to look in."""
    if in_firefox:
        sites = f"*/{firefox.IDB_FOLDER}"
        return (sites, *(f"{firefox.STORAGE_FOLDER}/{kind}/{sites}" for kind in firefox.STORAGE_KINDS))
    return (f"{BUCKETS}/*/{INDEXEDDB}", f"{BUCKETS}/*/{INDEXEDDB}/*", f"{INDEXEDDB}/*")


def _folders(profile: Path, in_firefox: bool) -> list[Path]:
    """List the storage folders of a profile."""
    found: list[Path] = []
    for pattern in _patterns(in_firefox):
        try:
            found += sorted(item for item in profile.glob(pattern) if item.is_dir() and not item.name.endswith(".blob"))
        except OSError as failure:
            log.skipped("Folder could not be opened while searching", f"{profile}: {failure}")
    return [item for item in found if firefox.origin_parts(item.parent.name)[0]] if in_firefox else found


def _load(folder: Path, cancel: Cancel | None, in_firefox: bool) -> tuple[Any, bool]:
    """Read the document cache database of a folder; say whether the check was complete."""
    if in_firefox:
        if not (folder / FIREFOX_CACHE_FILE).is_file():
            return None, True
        return firefox.load(folder, cancel=cancel, only=FIREFOX_CACHE_FILE), True
    if idbsqlite.is_database_folder(folder):
        name = idbsqlite.file_name(fluid.DATABASE)
        if not (folder / name).is_file():
            return None, True
        return idbsqlite.load(folder, cancel=cancel, only=name), True
    if not (folder / "CURRENT").is_file() or not detect.is_indexeddb(folder):
        return None, True
    found, complete = detect.holds_database(folder, fluid.DATABASE, cancel)
    return (idb.load_indexeddb(folder, cancel=cancel) if found else None), complete


def _trimmed(dump: IdbDump, links: dict[str, Any]) -> IdbDump | None:
    """Keep only the cached records of documents that Teams data refers to."""

    def ident(record: IdbRecord) -> str:
        """Give the document ID of a cached record."""
        return str(record.value.get("fileId") or "") if isinstance(record.value, dict) else ""

    def key(record: IdbRecord) -> tuple[int, int, str]:
        """Give the identity of a cached record."""
        return record.database_id, record.store_id, record.key_text

    cache = [record for record in dump.records if record.database == fluid.DATABASE]
    sound = [record for record in cache if not idb.stitched(record)]
    wanted = {key(record) for record in sound if ident(record) in links}
    kept = [record for record in sound if key(record) in wanted and (not ident(record) or ident(record) in links)]
    left_out = sum(idb.stitched(record) and (key(record) in wanted or ident(record) in links) for record in cache)
    if left_out:
        log.warning("%s: %s cached copy(ies) of documents Teams refers to may be stitched together and were not taken", dump.path, left_out)
    if not kept:
        return None
    for record in kept:
        record.flags.append(FLAG)
    documents = {ident(record) for record in kept} - {""}
    names = {name for record in kept for name in record.files}
    own_file = idb.from_sqlite(names) or idb.from_firefox(names)
    files = dump.files if own_file else [item for item in dump.files if item[0] in names]
    blobs = {item["path"] for record in kept for item in record.blobs}
    counts = Counter(name for record in kept for name in record.files)
    return replace(
        dump,
        databases={number: database for number, database in dump.databases.items() if database.name == fluid.DATABASE},
        records=kept,
        files=files,
        active_files=[name for name in dump.active_files if name in names],
        messages=[note for note in dump.messages if own_file or any(note.startswith(f"{name}:") for name, _ in files)],
        stats={**{name: counts[name] for name, _ in files}, "records": len(kept), "decode_errors": sum(bool(record.error) for record in kept), "unparsed_keys": 0},
        blob_dir=dump.blob_dir if blobs else "",
        blob_files=[item for item in dump.blob_files if item["path"] in blobs],
        thread_leftovers=[],
        linked={
            "documents": len(documents),
            "ways": list(dict.fromkeys(way for document in sorted(documents) for way in links[document][2])),
            "chats": list(dict.fromkeys(chat for document in sorted(documents) for chat in links[document][0])),
            "hashes": {name: sha256_file(Path(dump.path, name)) for name, _ in files},
            "left_out": left_out,
        },
    )


def read(dumps: list[IdbDump], roots: list[Any], progress: Progress | None = None, cancel: Cancel | None = None) -> tuple[list[IdbDump], int]:
    """Find cached documents that the dumps refer to; give them and how many areas could not be checked."""
    profiles: dict[tuple[Path, bool], list[IdbDump]] = {}
    for dump in dumps:
        path = Path(dump.path)
        if dump.kind != "indexeddb" or detect.is_app_folder(path):
            continue
        in_firefox = firefox.in_dumps([dump])
        if profile := _profile_of(path, in_firefox):
            profiles.setdefault((profile, in_firefox), []).append(dump)
    taken = {norm_path(dump.path).lower() for dump in dumps}
    roots = [Path(norm_path(root)) for root in roots]
    found: list[IdbDump] = []
    unchecked = 0
    for (profile, in_firefox), own in sorted(profiles.items()):
        records = [record for dump in own for record in dump.records if record.state != idb.UNVERIFIED]
        links = fluid.document_links(*teams.document_references(records))
        if not links:
            continue
        for folder in _folders(profile, in_firefox):
            idb.check_cancel(cancel)
            if norm_path(folder).lower() in taken or not _reachable(folder, profile, roots):
                continue
            if progress:
                progress(f"Looking for documents Teams refers to — {folder.parent.name}")
            try:
                with reading.unrecorded():
                    dump, complete = _load(folder, cancel, in_firefox)
                unchecked += not complete
                if dump is None:
                    continue
                if kept := _trimmed(dump, links):
                    found.append(kept)
                elif complete and schema.unread_in(dump):
                    unchecked += 1
            except idb.Cancelled:
                raise
            except Exception as failure:
                unchecked += 1
                log.warning("%s could not be checked for cached documents (%s: %s)", folder, type(failure).__name__, failure)
    return found, unchecked


def note(dumps: list[IdbDump], titles: dict[str, str]) -> str:
    """Describe the cached documents that were taken from other storage areas."""
    details = [
        DETAIL.format(
            folder=norm_path(dump.path),
            records=len(dump.records),
            documents=dump.linked["documents"],
            ways=", ".join(dump.linked["ways"]),
            chats=f" in {', '.join(f'“{titles.get(chat) or chat}”' for chat in dump.linked['chats'])}",
            files=", ".join(f"{name} SHA-256 {digest}" for name, digest in dump.linked["hashes"].items()),
        )
        + (LEFT_OUT.format(count=dump.linked["left_out"]) if dump.linked.get("left_out") else "")
        for dump in dumps
        if dump.linked
    ]
    return INFO_NOTE.format(details=" ".join(details)) if details else ""
