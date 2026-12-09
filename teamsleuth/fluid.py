"""Reads the text of Loop and Fluid documents cached in IndexedDB, replaying the stored edits, and finds the chats that link to them."""

import base64
import hashlib
import html
import json
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from teamsleuth import log
from teamsleuth.idb import TOMBSTONE, IdbRecord
from teamsleuth.util import fmt_ts, from_units, loads_loose, ts_key, utf16_units

DATABASE = "fluidDriverCache"
SNAPSHOT_TYPE = "snapshot"
TEXT_CHANNEL = "/mergeTree"
ATTRIBUTES = "/.attributes"
METADATA = ".app/.metadata"
CATCH_UP = "/catchupOps"
INSERT, REMOVE, ANNOTATE, GROUP, OBLITERATE = range(5)
EDIT_MESSAGE = "op"
TILE = 1
URI_SAFE = "-_.!~*'()"
LINK_PARTS = ("nav=", "encodedShareLink=")
LINK_RE = re.compile(r"https://[^\s\"'<>\\]+?[?&](?:nav|encodedShareLink)=[A-Za-z0-9%_\-=+/]+")
BY_REFERENCE = "a chat’s file reference"
BY_TAB = "a tab’s link"
BY_MESSAGE = "a link in a message"
RUN_BREAK = " ⋯ "
UNREAD = "This document’s text could not be read ({error}); see the record in Raw records."
NOT_REPLAYED = "Catch-up edit {number} of {total} could not be replayed ({error}), so the text is shown as it stood before it."
LATER = "{count:,} later edit message(s) are stored with this document and are NOT applied: the text may have changed after what is shown."
LATER_TEXT = " Text they insert: {text}"
LATER_PACKED = " {count:,} of them are compressed and were not read."


class Unreadable(ValueError):
    pass


@dataclass(frozen=True)
class Piece:
    text: str
    marker: Any
    props: dict[str, Any]
    inserted: int = 0
    client: Any = None
    removals: tuple[Any, ...] = ()

    @property
    def length(self) -> int:
        """Give how much room the piece takes in the text: one for a marker, otherwise its characters."""
        return 1 if self.marker is not None else len(self.text)

    def visible(self, reference: int, sender: Any) -> bool:
        """Tell whether the piece shows to a sender who has seen edits up to the reference."""
        if self.inserted > reference and self.client != sender:
            return False
        return not any(number <= reference or who == sender for number, who in self.removals)


def _piece(spec: Any, inserted: int = 0, client: Any = None) -> Piece:
    """Make a piece from a stored text or marker."""
    if isinstance(spec, str):
        return Piece(utf16_units(spec), None, {}, inserted, client)
    if isinstance(spec, dict):
        props: Any = spec.get("props") if isinstance(spec.get("props"), dict) else {}
        if isinstance(spec.get("text"), str):
            return Piece(utf16_units(spec["text"]), None, props, inserted, client)
        if isinstance(spec.get("marker"), dict):
            return Piece("", spec["marker"], props, inserted, client)
    raise Unreadable("a part of a kind that is not read")


def _stored_piece(spec: Any) -> Piece:
    """Make a piece from a stored segment, with the removals it records."""
    if not (isinstance(spec, dict) and "json" in spec):
        return _piece(spec)
    removals: list[tuple[Any, Any]] = []
    for number, several, single in (("removedSeq", "removedClientIds", "removedClient"), ("movedSeq", "movedClientIds", None)):
        if number in spec:
            removals += [(spec[number], who) for who in spec.get(several) or [spec.get(single) if single else None]]
    return replace(_piece(spec["json"], spec.get("seq", 0), spec.get("client")), removals=tuple(removals))


def _boundary(pieces: list[Piece], position: Any, reference: int, sender: Any) -> int:
    """Give the index of the piece boundary at a text position, splitting a piece if needed."""
    if not isinstance(position, int) or position < 0:
        raise Unreadable("an edit without a plain position")
    seen = 0
    for index, piece in enumerate(pieces):
        if seen == position:
            return index
        if piece.visible(reference, sender):
            if position < seen + piece.length:
                cut = position - seen
                pieces[index : index + 1] = [replace(piece, text=piece.text[:cut]), replace(piece, text=piece.text[cut:])]
                return index + 1
            seen += piece.length
    if seen == position:
        return len(pieces)
    raise Unreadable("a position past the end of the text")


def _apply(pieces: list[Piece], edit: Any, reference: int, sender: Any, number: int) -> None:
    """Apply one stored edit to the pieces."""
    if not isinstance(edit, dict):
        raise Unreadable("an edit that is not understood")
    kind = edit.get("type")
    if kind == GROUP:
        for item in edit.get("ops") or []:
            _apply(pieces, item, reference, sender, number)
    elif kind == INSERT:
        added = _piece(edit.get("seg"), number, sender)
        pieces.insert(_boundary(pieces, edit.get("pos1"), reference, sender), added)
    elif kind in (REMOVE, OBLITERATE):
        start = _boundary(pieces, edit.get("pos1"), reference, sender)
        end = _boundary(pieces, edit.get("pos2"), reference, sender)
        for index in range(start, end):
            if pieces[index].visible(reference, sender):
                pieces[index] = replace(pieces[index], removals=(*pieces[index].removals, (number, sender)))
    elif kind != ANNOTATE:
        raise Unreadable(f"an edit of a kind that is not read, type {kind}")


def _parsed(value: Any) -> Any:
    """Read stored JSON, given as bytes or text."""
    return json.loads(value.decode("utf-8") if isinstance(value, bytes) else value)


def _files(tree: dict[str, Any], contents: Mapping[str, Any], path: str = "") -> Iterator[tuple[str, Any]]:
    """Give the files of a snapshot tree with their contents."""
    for name, ident in (tree.get("blobs") or {}).items():
        if ident in contents:
            yield f"{path}{name}", contents[ident]
    for name, child in (tree.get("trees") or {}).items():
        yield from _files(child, contents, f"{path}{name}/")


def snapshot_files(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """Give the files of a cached document, which keeps their contents under one of two names."""
    return dict(_files(snapshot["snapshotTree"], snapshot["blobContents"] if "blobContents" in snapshot else snapshot["blobs"]))


def text_channels(files: Mapping[str, Any]) -> Iterator[str]:
    """Give the paths of the text channels of a snapshot."""
    for path, value in sorted(files.items()):
        if path.endswith(ATTRIBUTES):
            try:
                kind = str(_parsed(value).get("type", ""))
            except (ValueError, AttributeError):
                continue
            if kind.endswith(TEXT_CHANNEL):
                yield path.removesuffix(ATTRIBUTES)


def read_channel(files: Mapping[str, Any], channel: str) -> tuple[list[Piece], Any, str]:
    """Read a text channel: its pieces with the stored edits replayed, the time of the last edit, and a note of any problem."""
    prefix = f"{channel}/content/" if f"{channel}/content/header" in files else f"{channel}/"
    header = _parsed(files[f"{prefix}header"])
    about = header.get("headerMetadata") or {}
    names = [item["id"] for item in about.get("orderedChunkMetadata") or []] or ["header"]
    pieces: list[Piece] = []
    for name in names:
        chunk = header if name == "header" else _parsed(files[f"{prefix}{name}"])
        pieces += [_stored_piece(spec) for spec in chunk["segments" if "segments" in chunk else "segmentTexts"]]
    others = [name.removeprefix(prefix) for name in files if name.startswith(prefix)]
    others = [name for name in others if name not in names and "/" not in name and not name.startswith(".")]
    if header.get("version") is not None or not others:
        return pieces, None, ""
    if len(others) > 1:
        return pieces, None, f"The stored edits could not be told apart from other files ({', '.join(sorted(others))}), so none was replayed."
    try:
        messages = [item for item in _parsed(files[f"{prefix}{others[0]}"]) if item.get("type") == EDIT_MESSAGE]
    except (ValueError, AttributeError, TypeError) as failure:
        return pieces, None, f"The stored edits could not be read ({type(failure).__name__}), so the text is shown without them."
    latest: Any = None
    for count, message in enumerate(messages, 1):
        trial = list(pieces)
        try:
            edit = message["contents"]
            _apply(trial, _parsed(edit) if isinstance(edit, str) else edit, message["referenceSequenceNumber"], message["clientId"], message["sequenceNumber"])
        except (ValueError, KeyError, TypeError) as failure:
            return pieces, latest, NOT_REPLAYED.format(number=count, total=len(messages), error=failure)
        pieces, latest = trial, message.get("timestamp") or latest
    return pieces, latest, ""


def _joined(pieces: Iterable[Piece]) -> str:
    """Join pieces into text."""
    return from_units("".join(piece.text if piece.marker is None else "\n" if piece.marker.get("refType", 0) & TILE else "" for piece in pieces)).strip("\n")


def _removed(pieces: Iterable[Piece]) -> str:
    """Give the text that was removed, runs apart."""
    runs: list[list[Piece]] = []
    current: list[Piece] = []
    for piece in pieces:
        if piece.removals:
            current.append(piece)
        elif current:
            runs.append(current)
            current = []
    return RUN_BREAK.join(filter(None, (_joined(run) for run in [*runs, current])))


def _inserted_text(value: Any, found: list[str], counts: dict[str, int]) -> None:
    """Collect the text that edits insert, and count the compressed ones."""
    if isinstance(value, str):
        if value[:1] in ("{", "["):
            try:
                _inserted_text(json.loads(value), found, counts)
            except ValueError:
                pass
        return
    if isinstance(value, dict):
        if "packedContents" in value:
            counts["packed"] += 1
        if value.get("type") == INSERT and "seg" in value:
            spec = value["seg"]
            text = spec if isinstance(spec, str) else spec.get("text") if isinstance(spec, dict) else None
            if isinstance(text, str) and text:
                found.append(from_units(utf16_units(text)))
            return
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            _inserted_text(item, found, counts)


def later_note(messages: Any) -> str:
    """Say that later edit messages are stored with a document but were not applied."""
    edits = [item for item in messages or [] if isinstance(item, dict) and item.get("type") == EDIT_MESSAGE]
    if not edits:
        return ""
    found: list[str] = []
    counts = {"packed": 0}
    for item in edits:
        _inserted_text(item.get("contents"), found, counts)
    note = LATER.format(count=len(edits))
    if counts["packed"]:
        note += LATER_PACKED.format(count=counts["packed"])
    return note + (LATER_TEXT.format(text=RUN_BREAK.join(found)) if found else "")


def _authors(pieces: Iterable[Piece]) -> tuple[str, str]:
    """Give the authors the pieces name and the span of times they give."""
    names: dict[str, None] = {}
    times: list[Any] = []
    for piece in pieces:
        about = piece.props.get("attribution")
        if not isinstance(about, dict) or piece.marker is not None:
            continue
        name, email = str(about.get("name") or ""), str(about.get("email") or about.get("id") or "")
        names[f"{name} <{email}>" if name and email else name or email] = None
        if about.get("timestamp"):
            times.append(about["timestamp"])
    span = list(dict.fromkeys(fmt_ts(moment) for moment in (min(times), max(times)))) if times else []
    return "; ".join(filter(None, names)), " to ".join(span)


def _row(channel: str = "", text: str = "", removed: str = "", authors: str = "", author_times: str = "", edited: str = "", note: str = "", newest: str = "") -> dict[str, str]:
    """Make the text fields of a document row."""
    return {"channel": channel, "text": text, "removed": removed, "authors": authors, "author_times": author_times, "edited": edited, "note": note, "newest": newest}


def _newest(files: Mapping[str, Any], snapshot: dict[str, Any]) -> str:
    """Give the latest time any stored message of a document gives."""
    messages = [item for item in snapshot.get("ops") or [] if isinstance(item, dict)]
    for path, content in files.items():
        if path == METADATA or path.endswith(CATCH_UP):
            try:
                value = _parsed(content)
                messages += [value.get("lastMessage") or {}] if path == METADATA else list(value)
            except (ValueError, AttributeError, TypeError):
                continue
    times = [item["timestamp"] for item in messages if isinstance(item, dict) and isinstance(item.get("timestamp"), (int, float))]
    return fmt_ts(max(times)) if times else ""


def document_rows(value: dict[str, Any]) -> list[dict[str, str]]:
    """Read the text channels of a cached document into rows."""
    snapshot = value["cachedObject"]["value"]
    files = snapshot_files(snapshot)
    later = later_note(snapshot.get("ops"))
    newest = _newest(files, snapshot)
    found: list[dict[str, str]] = []
    for channel in text_channels(files):
        try:
            pieces, latest, problem = read_channel(files, channel)
        except (ValueError, KeyError, TypeError, AttributeError) as failure:
            found.append(_row(channel, note=UNREAD.format(error=f"{type(failure).__name__}: {failure}"), newest=newest))
            continue
        text, removed = _joined(piece for piece in pieces if not piece.removals), _removed(pieces)
        if not (text or removed or problem or later):
            continue
        authors, author_times = _authors(pieces)
        found.append(_row(channel, text, removed, authors, author_times, fmt_ts(latest), " ".join(filter(None, [problem, later])), newest))
    return found


def document_id(drive: str, item: str) -> str:
    """Give the ID the document cache uses for a drive and item."""
    return quote(base64.b64encode(hashlib.sha256(f"{drive}_{item}".encode()).digest()).decode(), safe=URI_SAFE)


def _from_base64(text: str) -> str:
    """Decode base64 text that may use the URL-safe or the plain alphabet."""
    text = text.replace(" ", "+").replace("-", "+").replace("_", "/")
    try:
        return base64.b64decode(text + "=" * (-len(text) % 4)).decode("utf-8", "replace")
    except ValueError:
        return ""


def _link_ids(address: str, wrapped: bool = False) -> tuple[str, str] | None:
    """Read the drive and item IDs out of a sharing link."""
    query = parse_qs(urlsplit(address).query)
    if "nav" in query:
        inside = parse_qs(_from_base64(query["nav"][0]))
        return (inside["d"][0], inside["f"][0]) if "d" in inside and "f" in inside else None
    if "encodedShareLink" in query and not wrapped:
        inner = _from_base64(query["encodedShareLink"][0])
        return _link_ids(inner, wrapped=True) if inner.startswith("https://") else None
    return None


def _strings(value: Any) -> Iterator[str]:
    """Give every text inside a value."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _links(value: Any) -> Iterator[tuple[str, str, str]]:
    """Give the sharing links inside a value as drive ID, item ID and address."""
    for text in _strings(value):
        if not any(part in text for part in LINK_PARTS):
            continue
        inner = loads_loose(text)
        if inner is not None:
            yield from _links(inner)
            continue
        for address in LINK_RE.findall(html.unescape(text)):
            if ids := _link_ids(address):
                yield *ids, address


def _references(conversations: Iterable[IdbRecord], tabs: Iterable[IdbRecord], messages: Iterable[IdbRecord]) -> Iterator[tuple[str, str, str, str, str]]:
    """Give each reference to a document as chat, drive ID, item ID, address and how it refers."""
    for record in conversations:
        references = record.value.get("fileReferences")
        for item in references.values() if isinstance(references, dict) else references or []:
            if isinstance(item, dict) and item.get("driveId") and item.get("fileReferenceId"):
                yield str(record.value.get("id") or ""), item["driveId"], item["fileReferenceId"], str(item.get("uri") or ""), BY_REFERENCE
    for record in conversations:
        for found in _links(record.value.get("threadProperties")):
            yield str(record.value.get("id") or ""), *found, BY_TAB
    for record in tabs:
        for found in _links(record.value.get("items")):
            yield str(record.value.get("cacheKey") or ""), *found, BY_TAB
    for record in messages:
        for found in _links(record.value.get("messageMap")):
            yield str(record.value.get("conversationId") or ""), *found, BY_MESSAGE


def document_links(conversations: Iterable[IdbRecord], tabs: Iterable[IdbRecord], messages: Iterable[IdbRecord]) -> dict[str, tuple[dict[str, None], str, dict[str, None]]]:
    """Give each document the records refer to, with the chats that refer to it, its address and the ways it is referred to."""
    found: dict[str, tuple[dict[str, None], str, dict[str, None]]] = {}
    for conversation, drive, item, address, how in _references(conversations, tabs, messages):
        chats, _, ways = found.setdefault(document_id(drive, item), ({}, address, {}))
        chats[conversation] = None
        ways[how] = None
    return found


def snapshots(records: Iterable[IdbRecord]) -> Iterator[IdbRecord]:
    """Give the records that hold a cached document."""
    for record in records:
        if record.database == DATABASE and record.state != TOMBSTONE and isinstance(record.value, dict) and record.value.get("type") == SNAPSHOT_TYPE:
            yield record


def text_fields(records: list[IdbRecord], referring: tuple[Any, ...], titles: dict[str, str]) -> Iterator[tuple[IdbRecord, dict[str, Any]]]:
    """Give the Loop text rows of the cached documents, each with its record."""
    links = document_links(*referring) if any(True for _ in snapshots(records)) else {}
    for record in snapshots(records):
        ident = str(record.value.get("fileId") or "")
        chats, address, _ = links.get(ident, ({}, "", {}))
        try:
            found = document_rows(record.value)
        except (ValueError, KeyError, TypeError, AttributeError) as failure:
            log.skipped("Loop document not read", f"{record.database} / {record.key_text[:60]}: {type(failure).__name__}: {failure}")
            found = [_row(note=UNREAD.format(error=f"{type(failure).__name__}: {failure}"))]
        for row in found:
            cached = record.value.get("createdTimeMs")
            yield record, {
                "time": fmt_ts(cached),
                "_time": ts_key(cached),
                "accessed": fmt_ts(record.value.get("lastAccessTimeMs")),
                "conversation": "; ".join(titles.get(chat) or chat for chat in chats),
                "conversation_id": "; ".join(chats),
                "url": address,
                "document_id": ident,
                **row,
            }
