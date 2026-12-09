"""Writes the report of the tagged items as a web page or an HTML document, with the source files and their hashes."""

from __future__ import annotations

import base64
import os
from collections import Counter, OrderedDict
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import QBuffer, QByteArray, QIODevice
from PyQt6.QtGui import QColor

from teamsleuth import __appname__, cache, log, missing, origins, sources, zone
from teamsleuth.aliases import Cancel, Progress, Row
from teamsleuth.columns import SOURCE_TITLE
from teamsleuth.gui import webpage
from teamsleuth.gui.results import source_detail
from teamsleuth.gui.tagging import text_on
from teamsleuth.idb import IdbRecord, check_cancel, shown_state
from teamsleuth.render import DEFAULT_COLORS, esc, note_html
from teamsleuth.util import human_size, path_of

if TYPE_CHECKING:
    from teamsleuth.gui.tagging import TagStore
    from teamsleuth.teamsbase import TeamsCase

Sections = list[tuple[str, str, str]]

NEUTRAL_TAG = "#6b7280"
NOT_AVAILABLE = "not available (the file could not be read)"
LIST_LIMIT = 12
PATH_SCOPES = ("raw", "blobs", "inventory", "log_files", "missing_threads", "downloads", "app_visits", "log_events")
TITLE = "Tagged items report"
ORIGINS_NOTE = (
    "Source locations are shown as the original locations entered for this report, not as the folders the data was processed from. They were typed in, not read from the data. "
    "SHA-256 values are of the files as they were examined, not of files at those original locations. A path shown as “[source folder]” had no original location entered."
)
NICKNAME_NOTE = "A name in (“…”) after a data source is a nickname added for this report. It was not read from the data."
STYLE = (
    "body{font-family:'Segoe UI',Arial,sans-serif;font-size:10pt;color:#202020;margin:24px;}"
    "h1{font-size:20pt;margin:0 0 4px 0;}h2{font-size:14pt;margin:26px 0 6px 0;}h3{font-size:11pt;margin:18px 0 4px 0;}"
    "table{border-collapse:collapse;}th,td{border:1px solid #c8c8c8;padding:4px 8px;vertical-align:top;text-align:left;}"
    "th{background:#f0f0f0;}.dim{color:#707070;}.hash{font-family:Consolas,monospace;font-size:9pt;}"
    ".detail{border:1px solid #c8c8c8;padding:8px;margin:4px 0 12px 0;}"
)
TABLE_ATTRIBUTES = "border='1' cellspacing='0' cellpadding='4' width='100%'"
TABLE = f"class='data' {TABLE_ATTRIBUTES}"


def source_files(item: Row) -> list[str]:
    """List the source files a tagged item was read from."""
    scope, row = item["scope"], item["row"]
    record = row if isinstance(row, IdbRecord) else row.get("rec") if isinstance(row, dict) else None
    paths: list[str] = []
    if record is not None:
        paths += [str(path_of(record.source) / name) for name in record.files]
        paths += [blob["path"] for blob in record.blobs if not blob.get("inside")]
    if scope == "missing_threads":
        paths += [str(path_of(folder) / name) for folder, name in missing.trace_files([row])]
    if scope in ("downloads", "app_visits"):
        paths += row["history_files"]
    if scope == "cache_entries":
        body = row.get("body") or {}
        if body.get("type") == "file":
            paths.append(body["path"])
        elif body.get("folder"):
            stored = cache.BlockCache(body["folder"]).where(body["address"])
            if stored:
                paths.append(str(path_of(body["folder"]) / stored.split()[0]))
    if scope in ("blobs", "inventory", "log_files", "log_events", "timeline", "whiteboards") and row.get("path"):
        paths.append(row["path"])
    return list(dict.fromkeys(paths))


def hash_files(paths: Sequence[str], progress: Progress | None = None, cancel: Cancel | None = None) -> OrderedDict[str, dict[str, Any]]:
    """Give the size and SHA-256 of each file."""
    found: OrderedDict[str, dict[str, Any]] = OrderedDict()
    for number, path in enumerate(paths, 1):
        check_cancel(cancel)
        if progress:
            progress(f"Hashing {path_of(path).name}", number, len(paths))
        readable = sources.is_file(path)
        found[path] = {"size": sources.size(path), "sha256": sources.sha256(path) if readable else ""}
    return found


def badge(name: str, store: TagStore) -> str:
    """Write a tag as a coloured label."""
    color = store.color(name) or NEUTRAL_TAG
    return f"<span class='tag' style='background-color:{color};color:{text_on(QColor(color)).name()};padding:1px 8px'>&nbsp;{esc(name)}&nbsp;</span>"


def embed_images(html: str, resources: Mapping[str, Any]) -> str:
    """Put the images a page of HTML refers to into it as data."""
    for name, image in resources.items():
        data, buffer = QByteArray(), QBuffer()
        buffer.setBuffer(data)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, "PNG")
        html = html.replace(f"'{name}'", f"'data:image/png;base64,{base64.b64encode(bytes(data)).decode()}'").replace(f'"{name}"', f'"data:image/png;base64,{base64.b64encode(bytes(data)).decode()}"')  # type: ignore[call-overload]
    return html


def recorded_paths(item: Row) -> list[str]:
    """List the paths that a tagged item records, for showing under their original locations."""
    row = item["row"] if isinstance(item["row"], dict) else {}
    return [*item.get("sources", ()), *(str(path_of(path).parent) for path in item.get("sources", ())), *(row.get(name) for name in ("path", "source", "folder") if isinstance(row.get(name), str))]


def item_detail(item: Row, shown: origins.Origins, web: bool = False) -> str:
    """Write the details of a tagged item, with its note."""
    try:
        result = source_detail(item["page"], item["row"], DEFAULT_COLORS)
    except Exception as failure:
        log.warning("The details of a tagged item could not be built for the report: %s", failure)
        return f"<p class='dim'>The details of this item could not be read: {esc(shown.text(str(failure)))}</p>"
    html, resources = result if isinstance(result, tuple) else (result, {})
    if web:
        html = webpage.folded(html)
    return note_html(item["note"], DEFAULT_COLORS) + embed_images(shown.nicknamed_details(shown.html(html, recorded_paths(item)), item.get("profile")), resources)  # type: ignore[arg-type]


def case_pairs(case: TeamsCase, case_path: str, case_hash: str) -> list[tuple[str, Any]]:
    """List the details of the case as labels and values."""
    meta = case.meta or {}
    shown = origins.for_case(case)
    return [
        ("Case", meta.get("name") or path_of(case.root).name or case.root),
        ("Case number", meta.get("number")),
        ("Examiner", meta.get("examiner")),
        ("Report author", meta.get("author")),
        ("Organization", meta.get("organization")),
        ("Data source nicknames", "; ".join(shown.named(source, title) for source, title in origins.source_titles(case, shown).items() if source in shown.nicknames)),
        ("Notes", meta.get("notes")),
        ("Source folder", "" if shown.stands_in(case.root) else shown.path(case.root)),
        ("Case file", Path(case_path).name if shown and case_path else case_path),
        ("Case file SHA-256", case_hash),
    ]


def entered_notes(case: TeamsCase) -> str:
    """Write the notes that say what was typed in for the report."""
    shown = origins.for_case(case)
    return "".join(f"<p class='dim'>{note}</p>" for note, wanted in ((ORIGINS_NOTE, shown), (NICKNAME_NOTE, shown.nicknames)) if wanted)


def prepared_by(case: TeamsCase) -> str:
    """Give the author and organization of the report."""
    return ", ".join(filter(None, ((case.meta or {}).get(name) for name in ("author", "organization"))))


def info_table(pairs: Iterable[tuple[str, Any]]) -> str:
    """Write labels and values as a table, leaving out the empty values."""
    rows = "".join(f"<tr><td><b>{esc(key)}</b></td><td>{esc(value)}</td></tr>" for key, value in pairs if value)
    return f"<table class='data facts' {TABLE_ATTRIBUTES}>{rows}</table>"


def document(title: str, intro: str, sections: Sections, web: bool = False, author: str = "") -> str:
    """Write a whole report from a title, an introduction and sections of a label, a heading and content."""
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    subtitle = f"Created by {esc(__appname__)} on {esc(zone.convert(generated))} {esc(zone.suffix())}. {esc(zone.note())} The source data was only read, never modified."
    if author:
        subtitle = f"<b>Prepared by {esc(author)}</b><br>{subtitle}"
    if web:
        return webpage.build(title, subtitle, intro, sections)
    return "".join(
        [
            f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>{esc(title)}</title><style>{STYLE}</style></head><body>",
            f"<h1>{esc(title)}</h1>",
            f"<p class='dim'>{subtitle}</p>",
            intro,
            *(f"<h2>{heading}</h2>{body}" for _, heading, body in sections),
            f"<p class='dim'>{esc(__appname__)}</p></body></html>",
        ]
    )


def used_tags(store: TagStore, rows: Sequence[Row]) -> list[str]:
    """List the tags that some item carries."""
    return [name for name in store.names if any(name in item["tag_names"] for item in rows)]


def source_paths(rows: Sequence[Row]) -> list[str]:
    """List the source files of the items, each once."""
    return list(dict.fromkeys(path for item in rows for path in item["sources"]))


def add_sources(rows: Sequence[Row]) -> list[str]:
    """Add the source files to each item and list them."""
    for item in rows:
        item["sources"] = source_files(item)
    return source_paths(rows)


def item_numbers(rows: Sequence[Row]) -> dict[Any, int]:
    """Number the items by key, in order."""
    numbers: dict[Any, int] = {}
    for item in rows:
        numbers.setdefault(item["key"], len(numbers) + 1)
    return numbers


def item_sections(
    store: TagStore, rows: Sequence[Row], hashes: Mapping[str, dict[str, Any]] | None, include_details: bool, names: Sequence[str], shown: origins.Origins, web: bool = False
) -> tuple[Sections, Sections, Sections]:
    """Build the sections for the tagged items, their details and their source files."""
    numbers = item_numbers(rows)
    paths = source_paths(rows)
    references = {path: number for number, path in enumerate(paths, 1)}
    tagged: Sections = []
    details: Sections = []
    files: Sections = []
    heading = zone.title("Time (UTC)")
    several = any(item.get("profile") for item in rows)
    source_head = f"<th>{SOURCE_TITLE}</th>" if several else ""
    for name in names:
        members = [item for item in rows if name in item["tag_names"]]
        parts = [f"<table {TABLE}><tr><th>#</th><th>Type</th>{source_head}<th>{esc(heading)}</th><th>Who</th><th>Item</th><th>Context</th><th>State</th><th>Note</th><th>Other tags</th><th>Source files</th></tr>"]
        for item in members:
            others = " ".join(badge(other, store) for other in item["tag_names"] if other != name)
            refs = ", ".join(f"[{references[path]}]" for path in item["sources"][:LIST_LIMIT]) + (" …" if len(item["sources"]) > LIST_LIMIT else "")
            source_cell = f"<td>{esc(shown.label(item.get('profile')))}</td>" if several else ""  # type: ignore[arg-type]
            described = [shown.text(item[name]) if item["scope"] in PATH_SCOPES else item[name] for name in ("item", "context")]
            parts.append(
                f"<tr><td>{numbers[item['key']]}</td><td>{esc(item['type'])}</td>{source_cell}<td>{esc(zone.convert(item['time']))}</td><td>{esc(item['who'])}</td>"
                f"<td>{esc(described[0])}</td><td>{esc(described[1])}</td><td><span class='state {esc(item['state'])}'>{esc(shown_state(item))}</span></td><td>{esc(item['note']).replace(chr(10), '<br>')}</td><td>{others}</td><td>{esc(refs)}</td></tr>"
            )
        tagged.append((name, f"{badge(name, store)} &nbsp;{len(members):,} {'item' if len(members) == 1 else 'items'}", "".join(parts) + "</table>"))
    if include_details:
        parts = []
        seen = set()
        for item in rows:
            if item["key"] in seen:
                continue
            seen.add(item["key"])
            parts.append(f"<h3>Item {numbers[item['key']]} — {esc(item['type'])} &nbsp;{' '.join(badge(name, store) for name in item['tag_names'])}</h3>")
            parts.append(f"<div class='detail'>{item_detail(item, shown, web)}</div>")
        details.append(("Item details", "Item details", "".join(parts)))
    if paths:
        parts = [
            "<p class='dim'>Files the tagged items were read from, and the SHA-256 of each as it was when this report was made.</p>",
            f"<table {TABLE}><tr><th>#</th><th>File</th><th>Size</th><th>SHA-256</th><th>Used by items</th></tr>",
        ]
        for path in paths:
            facts = hashes.get(path) if hashes else None
            size = human_size(facts["size"]) if facts and facts["size"] is not None else ""
            digest = (facts["sha256"] or NOT_AVAILABLE) if facts else "not calculated"
            users = [str(numbers[item["key"]]) for item in rows if path in item["sources"]]
            listed = ", ".join(dict.fromkeys(users[:LIST_LIMIT])) + (" …" if len(users) > LIST_LIMIT else "")
            parts.append(f"<tr><td>[{references[path]}]</td><td class='path'>{esc(shown.path(path))}</td><td>{esc(size)}</td><td class='hash'>{esc(digest)}</td><td>{esc(listed)}</td></tr>")
        files.append(("Source files", "Source files", "".join(parts) + "</table>"))
    return tagged, details, files


def build_html(
    case: TeamsCase, store: TagStore, rows: Sequence[Row], hashes: Mapping[str, dict[str, Any]] | None, include_details: bool, case_path: str = "", case_hash: str = "", web: bool = False
) -> str:
    """Build the report of the tagged items."""
    count = len(item_numbers(rows))
    names = used_tags(store, rows)
    per_type = Counter(item["type"] for item in rows)
    summary = (
        "Summary",
        "Summary",
        f"<p>{count:,} tagged {'item' if count == 1 else 'items'} in {len(per_type)} {'table' if len(per_type) == 1 else 'tables'}.</p>"
        f"<table {TABLE}><tr><th>Tag</th><th>Items</th></tr>"
        + "".join(f"<tr><td>{badge(name, store)}</td><td>{sum(name in item['tag_names'] for item in rows):,}</td></tr>" for name in names)
        + "</table><br>"
        f"<table {TABLE}><tr><th>Type</th><th>Items</th></tr>" + "".join(f"<tr><td>{esc(kind)}</td><td>{total:,}</td></tr>" for kind, total in per_type.items()) + "</table>",
    )
    tagged, details, files = item_sections(store, rows, hashes, include_details, names, origins.for_case(case), web)
    return document(TITLE, info_table(case_pairs(case, case_path, case_hash)) + entered_notes(case),[summary, *tagged, *details, *files], web, prepared_by(case))


def prepare(case: TeamsCase, store: TagStore, rows: Sequence[Row], include_details: bool, include_hashes: bool, case_path: str, progress: Progress, cancel: Cancel, web: bool = False) -> str:
    """Hash the source files if asked, then build the report of the tagged items."""
    paths = add_sources(rows)
    hashes, case_hash = None, ""
    if include_hashes:
        hashes = hash_files(paths, progress, cancel)
        if case_path and os.path.isfile(case_path):
            progress("Hashing the case file", len(paths), len(paths) + 1)
            case_hash = sources.sha256(case_path)
    progress("Writing the report", 0, 0)
    return build_html(case, store, rows, hashes, include_details, case_path, case_hash, web)
