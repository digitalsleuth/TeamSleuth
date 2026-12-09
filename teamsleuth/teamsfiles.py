"""Builds the Files and Links tables from shared lists, chat attachments and recent-file caches."""

from __future__ import annotations

import base64
from collections import defaultdict
from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING, Any

from teamsleuth import notifications, weblinks
from teamsleuth.aliases import Row, Rows
from teamsleuth.idb import IdbRecord
from teamsleuth.util import fmt_ts, ts_key
from teamsleuth.teamsbase import IN_BOTH, IN_LIST, IN_MESSAGE, SHARED_FILES, SHARED_MEDIA, SHARED_STORE, _live, _row, merge_rows, with_folded

if TYPE_CHECKING:
    from teamsleuth.teamsmessages import Directory


def decode_share_id(identifier: Any) -> str:
    """Decode a OneDrive share ID (u!…) into the address it stands for."""
    if not isinstance(identifier, str) or not identifier.startswith("u!"):
        return ""
    token = identifier[2:]
    try:
        return base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode("utf-8", "replace")
    except ValueError:
        return ""


def _file_row(record: IdbRecord, name: str, url: str, origin: str, time: Any = "", who: str = "", conversation: str = "", size: Any = "", extra: str = "", file_id: Any = "") -> Row:
    """Start a row of the Files table."""
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return _row(record, name=name, ext=ext, url=url, origin=origin, time=fmt_ts(time), who=who, conversation=conversation, size=size, detail=extra, file_id=weblinks.guid(file_id))


def shared_file_fields(item: dict[str, Any], directory: Directory) -> dict[str, Any]:
    """Give the address, sender and file ID of a shared file."""
    sender = item.get("senderDetails") or {}
    return {
        "url": item.get("objectUrl") or item.get("url") or item.get("webUrl") or (item.get("shareInfo") or {}).get("shareUrl") or "",
        "who": sender.get("senderName") or directory.label(sender.get("mri")),
        "file_id": weblinks.guid(item.get("driveItemId")),
    }


def shared_media_rows(records: Iterable[IdbRecord], directory: Directory) -> Rows:
    """Build Files rows from the shared media lists."""
    rows: Rows = []
    for record in _live(records, *SHARED_STORE):
        for entry in record.value.get("mediaData") or []:
            if not isinstance(entry, dict):
                continue
            media = entry.get("mediaData") or {}
            row = _file_row(
                record,
                "(shared media, no file name)",
                media.get("amsReference") or "",
                SHARED_MEDIA,
                entry.get("lastModifiedDateTime"),
                entry.get("sharedByDisplayName") or directory.label(entry.get("sharedByMri")),
                record.value.get("threadId", ""),
                extra=f"message {entry['parentMessageId']}" if entry.get("parentMessageId") else "",
            )
            rows.append({**row, "ext": media.get("type") or ""})
    return rows


def extract_files(records: Iterable[IdbRecord], messages: Rows, directory: Directory) -> Rows:
    """Build the Files table from attachments, recent files, suggestions, shared lists and previews."""
    rows: Rows = []
    for message in with_folded(messages):
        for item in message["files"]:
            info = item.get("fileInfo") or {}
            url = item.get("objectUrl") or info.get("fileUrl") or info.get("shareUrl") or ""
            rows.append(
                {
                    "state": message["state"],
                    "rec": message["rec"],
                    "sources": message["sources"],
                    "name": item.get("fileName") or item.get("title") or "",
                    "ext": item.get("fileType") or "",
                    "url": url,
                    "origin": "Chat attachment",
                    "time": message["time"],
                    "who": message["from_name"],
                    "conversation": message["conversation_id"],
                    "size": "",
                    "detail": item.get("itemid") or item.get("id") or "",
                    "file_id": weblinks.guid(item.get("itemid") or item.get("id")),
                }
            )
    for record in _live(records, "files-mru-manager", "files_mru"):
        for item in record.value.get("files") or []:
            rows.append(_file_row(record, item.get("name") or "", item.get("url") or "", f"Recent files ({item.get('source', '')})", item.get("lastAccessTime"), file_id=item.get("id")))
    for record in _live(records, "substrate-suggestions-manager", "searchfiles"):
        value = record.value
        rows.append(
            _file_row(
                record,
                value.get("FileName") or value.get("Title") or "",
                value.get("AccessUrl") or "",
                f"Suggested files ({value.get('FileSourceType', '')})",
                value.get("DateAccessed") or value.get("DateModified"),
                size=value.get("FileSize") or "",
                extra=f"created {fmt_ts(value.get('DateCreated'))}; modified {fmt_ts(value.get('DateModified'))}",
                file_id=value.get("SpoUniqueId"),
            )
        )
    for record in _live(records, *SHARED_STORE):
        for link in shared_links(record, directory):
            rows.append(_file_row(record, link["title"], link["url"], "Shared in chat (links)", link["modified"], link["who"], record.value.get("threadId", "")))
        for item in record.value.get("files") or []:
            if isinstance(item, dict):
                rows.append(_file_row(record, item.get("name") or item.get("fileName") or item.get("title") or "", origin=SHARED_FILES, time=item.get("lastModifiedTime") or item.get("modifiedTime"), conversation=record.value.get("threadId", ""), **shared_file_fields(item, directory)))
    rows += shared_media_rows(records, directory)
    for record in _live(records, "files-thumbnail-blob-content-manager"):
        url = decode_share_id(record.value.get("id"))
        rows.append(_file_row(record, url.rsplit("/", 1)[-1] if url else record.key_text, url, "File preview cache", record.value.get("timeStamp"), extra=f"accessed {record.value.get('accessCount', '')}×, {record.value.get('fileType', '')}"))
    rows = merge_rows(rows, lambda row: (row["name"], row["url"], row["origin"], row["time"], row["state"], row["conversation"]))
    rows.sort(key=lambda row: row["time"], reverse=True)
    return rows


def shared_links(record: IdbRecord, directory: Directory) -> Iterator[dict[str, Any]]:
    """Give the links listed in a conversation's shared-links record."""
    for edge in ((record.value.get("linksData") or {}).get("edges")) or []:
        node = edge.get("node") or {}
        shared = (node.get("itemProperties") or {}).get("shared") or {}
        link = (node.get("itemProperties") or {}).get("webLink") or {}
        yield {
            "title": (node.get("visualization") or {}).get("title") or shared.get("anchorText") or "",
            "url": link.get("webUrl") or node.get("id") or "",
            "modified": node.get("fileModifiedTime"),
            "who": shared.get("lastSharedWithMailboxOwnerByDisplayName") or directory.label((node.get("userRelationship") or {}).get("lastSharedById")),
            "who_id": (node.get("userRelationship") or {}).get("lastSharedById") or "",
            "message_id": str(shared.get("messageId") or weblinks.posted_time(str(shared.get("internetMessageId") or "")) or ""),
        }


def _link_seen(row: Row, found: str, **fields: Any) -> Row:
    """Start a row of the Links table for a link seen in one place."""
    return {
        "state": row["state"],
        "rec": row["rec"],
        "sources": list(row["sources"]),
        "found": found,
        "message_time": "",
        "list_time": "",
        "list_who": "",
        "message_url": "",
        "download_time": "",
        "download": "",
        **fields,
    }


def _linked(row: Row, held: dict[tuple[str, Any], Rows], titles: dict[str, str]) -> Row:
    """Fill in a Links row from everything seen of the same link."""
    seen = [row, *row.get("folded", [])]
    listed = [item for item in seen if item["found"] == IN_LIST]
    posted = [item for item in seen if item["found"] == IN_MESSAGE]
    home = next((item["conversation_id"] for item in seen if item["conversation_id"] not in notifications.COPY_THREADS), row["conversation_id"])
    ident = row["message_id"]
    cached = held.get((home, ident), []) if ident else []

    def first(items: Rows, name: str) -> Any:
        """Give the first non-empty value of a field, looking at this row first."""
        return next((item[name] for item in sorted(items, key=lambda item: item is not row) if item[name]), "")

    url = first(listed, "url") or first(posted, "url")
    if posted:
        when, basis = first(posted, "message_time"), "cached message"
    elif cached and cached[0]["time"]:
        when, basis = cached[0]["time"], "cached message"
    elif weblinks.posted_time(ident):
        when, basis = ident, "message ID"
    else:
        when, basis = first(listed, "list_time"), "shared list"
    if not ident:
        status = ""
    elif cached and not url:
        status = "yes, the entry has no address"
    elif posted or any(url and weblinks.url_key(url) in weblinks.message_links(message) for message in cached):
        status = "yes"
    elif cached:
        status = f"yes, {'marked deleted, ' if any(message['deleted'] for message in cached) else ''}without this address"
    else:
        status = "no"
    who, stored_name = first(posted, "who") or first(listed, "who"), first(listed, "list_who")
    as_posted = first(posted, "url")
    row.update(
        found=IN_BOTH if listed and posted else row["found"],
        conversation_id=home,
        conversation=titles.get(home, home),
        url=url,
        domain=weblinks.domain(url),
        title=first(listed, "title") or first(posted, "title"),
        who=who,
        list_who=stored_name if stored_name != who else "",
        time=fmt_ts(when),
        _time=ts_key(when),
        time_from=basis if when else "",
        cached=status,
        list_time=first(listed, "list_time"),
        message_url=as_posted if as_posted and as_posted != url else "",
        sources=list(dict.fromkeys(source for item in seen for source in item["sources"])),
    )
    return row


def extract_links(records: Iterable[IdbRecord], messages: Rows, directory: Directory, titles: dict[str, str], also_cached: Iterable[Row] = ()) -> Rows:
    """Build the Links table from shared lists and the links in messages."""
    held: defaultdict[tuple[str, Any], Rows] = defaultdict(list)
    for message in with_folded([*messages, *also_cached]):
        held[(message["conversation_id"], message["id"])].append(message)
    seen: Rows = []
    for record in _live(records, *SHARED_STORE):
        for link in shared_links(record, directory):
            seen.append(
                _link_seen(
                    _row(record),
                    IN_LIST,
                    conversation_id=record.value.get("threadId") or "",
                    message_id=link["message_id"],
                    url=link["url"],
                    title=link["title"],
                    who=directory.name(link["who_id"]) or link["who"],
                    list_who=link["who"],
                    list_time=fmt_ts(link["modified"]),
                )
            )
    for message in with_folded(messages):
        for url, title in weblinks.message_links(message).values():
            seen.append(
                _link_seen(
                    message,
                    IN_MESSAGE,
                    conversation_id=message["conversation_id"],
                    message_id=message["id"],
                    url=url,
                    title=title,
                    who=message["from_name"],
                    message_time=message["time"],
                    message_url=url,
                )
            )

    def identity(item: Row) -> tuple[Any, ...]:
        """Give what tells one link from another."""
        return item["message_id"] or item["list_time"], weblinks.url_key(item["url"]) if item["url"] else f"title:{item['title']}"

    originals = {identity(item): item["conversation_id"] for item in seen if item["conversation_id"] not in notifications.COPY_THREADS}

    def key(item: Row) -> tuple[Any, ...]:
        """Give the key under which copies of a link are merged."""
        home = originals.get(identity(item), item["conversation_id"]) if item["conversation_id"] in notifications.COPY_THREADS else item["conversation_id"]
        return home, *identity(item)

    rows = [_linked(row, held, titles) for row in merge_rows(seen, key)]
    rows.sort(key=lambda row: row["_time"], reverse=True)
    return rows
