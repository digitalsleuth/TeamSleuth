import base64
import os
from collections import Counter, OrderedDict
from datetime import datetime, timezone
from pathlib import Path

from PyQt6.QtCore import QBuffer, QByteArray, QIODevice
from PyQt6.QtGui import QColor

from teamsleuth import __appname__, cache, log, sources, zone
from teamsleuth.gui.results import source_detail
from teamsleuth.gui.tagging import text_on
from teamsleuth.idb import IdbRecord, check_cancel
from teamsleuth.render import DEFAULT_COLORS, esc, note_html
from teamsleuth.util import human_size

NEUTRAL_TAG = "#6b7280"
NOT_AVAILABLE = "not available (the file could not be read)"
LIST_LIMIT = 12
TITLE = "Tagged items report"
STYLE = (
    "body{font-family:'Segoe UI',Arial,sans-serif;font-size:10pt;color:#202020;margin:24px;}"
    "h1{font-size:20pt;margin:0 0 4px 0;}h2{font-size:14pt;margin:26px 0 6px 0;}h3{font-size:11pt;margin:18px 0 4px 0;}"
    "table{border-collapse:collapse;}th,td{border:1px solid #c8c8c8;padding:4px 8px;vertical-align:top;text-align:left;}"
    "th{background:#f0f0f0;}.dim{color:#707070;}.hash{font-family:Consolas,monospace;font-size:9pt;}"
    ".detail{border:1px solid #c8c8c8;padding:8px;margin:4px 0 12px 0;}"
)
TABLE = "border='1' cellspacing='0' cellpadding='4' width='100%'"


def source_files(item):
    scope, row = item["scope"], item["row"]
    record = row if isinstance(row, IdbRecord) else row.get("rec") if isinstance(row, dict) else None
    paths = []
    if record is not None:
        paths += [str(Path(record.source) / name) for name in record.files]
        paths += [blob["path"] for blob in record.blobs]
    if scope == "cache_entries":
        body = row.get("body") or {}
        if body.get("type") == "file":
            paths.append(body["path"])
        elif body.get("folder"):
            paths.append(str(Path(body["folder"]) / cache.BlockCache(body["folder"]).where(body["address"]).split()[0]))
    if scope in ("blobs", "inventory", "log_files") and row.get("path"):
        paths.append(row["path"])
    return list(dict.fromkeys(paths))


def hash_files(paths, progress=None, cancel=None):
    found = OrderedDict()
    for number, path in enumerate(paths, 1):
        check_cancel(cancel)
        if progress:
            progress(f"Hashing {Path(path).name}", number, len(paths))
        readable = sources.is_file(path)
        found[path] = {"size": os.path.getsize(path) if os.path.isfile(path) else None, "sha256": sources.sha256(path) if readable else ""}
    return found


def badge(name, store):
    color = store.color(name) or NEUTRAL_TAG
    return f"<span style='background-color:{color};color:{text_on(QColor(color)).name()};padding:1px 8px'>&nbsp;{esc(name)}&nbsp;</span>"


def embed_images(html, resources):
    for name, image in resources.items():
        data, buffer = QByteArray(), QBuffer()
        buffer.setBuffer(data)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, "PNG")
        html = html.replace(f"'{name}'", f"'data:image/png;base64,{base64.b64encode(bytes(data)).decode()}'").replace(f'"{name}"', f'"data:image/png;base64,{base64.b64encode(bytes(data)).decode()}"')
    return html


def item_detail(item):
    try:
        result = source_detail(item["page"], item["row"], DEFAULT_COLORS)
    except Exception as failure:
        log.warning("The details of a tagged item could not be built for the report: %s", failure)
        return f"<p class='dim'>The details of this item could not be read: {esc(failure)}</p>"
    html, resources = result if isinstance(result, tuple) else (result, {})
    return note_html(item["note"], DEFAULT_COLORS) + embed_images(html, resources)


def case_pairs(case, case_path, case_hash):
    meta = case.meta or {}
    return [
        ("Case", meta.get("name") or Path(case.root).name),
        ("Case number", meta.get("number")),
        ("Examiner", meta.get("examiner")),
        ("Notes", meta.get("notes")),
        ("Source folder", case.root),
        ("Case file", case_path),
        ("Case file SHA-256", case_hash),
    ]


def info_table(pairs):
    rows = "".join(f"<tr><td><b>{esc(key)}</b></td><td>{esc(value)}</td></tr>" for key, value in pairs if value)
    return f"<table {TABLE}>{rows}</table>"


def build_html(case, store, rows, hashes, include_details, case_path="", case_hash=""):
    numbers = {}
    for item in rows:
        numbers.setdefault(item["key"], len(numbers) + 1)
    paths = list(dict.fromkeys(path for item in rows for path in item["sources"]))
    references = {path: number for number, path in enumerate(paths, 1)}
    names = [name for name in store.names if any(name in item["tag_names"] for item in rows)]
    per_type = Counter(item["type"] for item in rows)
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    parts = [
        f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>{esc(TITLE)}</title><style>{STYLE}</style></head><body>",
        f"<h1>{esc(TITLE)}</h1>",
        f"<p class='dim'>Created by {esc(__appname__)} on {esc(zone.convert(generated))} {esc(zone.suffix())}. {esc(zone.note())} The source data was only read, never modified.</p>",
        info_table(case_pairs(case, case_path, case_hash)),
        "<h2>Summary</h2>",
        f"<p>{len(numbers):,} tagged {'item' if len(numbers) == 1 else 'items'} in {len(per_type)} {'table' if len(per_type) == 1 else 'tables'}.</p>",
        f"<table {TABLE}><tr><th>Tag</th><th>Items</th></tr>"
        + "".join(f"<tr><td>{badge(name, store)}</td><td>{sum(name in item['tag_names'] for item in rows):,}</td></tr>" for name in names)
        + "</table><br>",
        f"<table {TABLE}><tr><th>Type</th><th>Items</th></tr>" + "".join(f"<tr><td>{esc(kind)}</td><td>{count:,}</td></tr>" for kind, count in per_type.items()) + "</table>",
    ]
    heading = zone.title("Time (UTC)")
    for name in names:
        members = [item for item in rows if name in item["tag_names"]]
        parts.append(f"<h2>{badge(name, store)} &nbsp;{len(members):,} {'item' if len(members) == 1 else 'items'}</h2>")
        parts.append(f"<table {TABLE}><tr><th>#</th><th>Type</th><th>{esc(heading)}</th><th>Who</th><th>Item</th><th>Context</th><th>State</th><th>Note</th><th>Other tags</th><th>Source files</th></tr>")
        for item in members:
            others = " ".join(badge(other, store) for other in item["tag_names"] if other != name)
            refs = ", ".join(f"[{references[path]}]" for path in item["sources"][:LIST_LIMIT]) + (" …" if len(item["sources"]) > LIST_LIMIT else "")
            parts.append(
                f"<tr><td>{numbers[item['key']]}</td><td>{esc(item['type'])}</td><td>{esc(zone.convert(item['time']))}</td><td>{esc(item['who'])}</td>"
                f"<td>{esc(item['item'])}</td><td>{esc(item['context'])}</td><td>{esc(item['state'])}</td><td>{esc(item['note']).replace(chr(10), '<br>')}</td><td>{others}</td><td>{esc(refs)}</td></tr>"
            )
        parts.append("</table>")
    if include_details:
        parts.append("<h2>Item details</h2>")
        seen = set()
        for item in rows:
            if item["key"] in seen:
                continue
            seen.add(item["key"])
            parts.append(f"<h3>Item {numbers[item['key']]} — {esc(item['type'])} &nbsp;{' '.join(badge(name, store) for name in item['tag_names'])}</h3>")
            parts.append(f"<div class='detail'>{item_detail(item)}</div>")
    if paths:
        parts.append("<h2>Source files</h2>")
        parts.append("<p class='dim'>Files the tagged items were read from, and the SHA-256 of each as it was when this report was made.</p>")
        parts.append(f"<table {TABLE}><tr><th>#</th><th>File</th><th>Size</th><th>SHA-256</th><th>Used by items</th></tr>")
        for path in paths:
            facts = hashes.get(path) if hashes else None
            size = human_size(facts["size"]) if facts and facts["size"] is not None else ""
            digest = (facts["sha256"] or NOT_AVAILABLE) if facts else "not calculated"
            users = [str(numbers[item["key"]]) for item in rows if path in item["sources"]]
            listed = ", ".join(dict.fromkeys(users[:LIST_LIMIT])) + (" …" if len(users) > LIST_LIMIT else "")
            parts.append(f"<tr><td>[{references[path]}]</td><td>{esc(path)}</td><td>{esc(size)}</td><td class='hash'>{esc(digest)}</td><td>{esc(listed)}</td></tr>")
        parts.append("</table>")
    parts.append(f"<p class='dim'>{esc(__appname__)}</p></body></html>")
    return "".join(parts)


def prepare(case, store, rows, include_details, include_hashes, case_path, progress, cancel):
    for item in rows:
        item["sources"] = source_files(item)
    paths = list(dict.fromkeys(path for item in rows for path in item["sources"]))
    hashes, case_hash = None, ""
    if include_hashes:
        hashes = hash_files(paths, progress, cancel)
        if case_path and os.path.isfile(case_path):
            progress("Hashing the case file", len(paths), len(paths) + 1)
            case_hash = sources.sha256(case_path)
    progress("Writing the report", 0, 0)
    return build_html(case, store, rows, hashes, include_details, case_path, case_hash)
