"""The Web cache page: details of a cached entry, its body in a hex view, and saving or searching the bodies."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Collection, Sequence
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QModelIndex, QUrl, Qt
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox, QSplitter

from teamsleuth import audit, cache, columns as cols
from teamsleuth.aliases import Cancel, Progress, Row, Rows
from teamsleuth.gui.hexview import HexView
from teamsleuth.gui.pages import TablePage, image_resource
from teamsleuth.idb import check_cancel
from teamsleuth.render import Colors, esc, kv_table
from teamsleuth.scheme import settings
from teamsleuth.util import dumps, human_size, norm_path, shorten


TEXT_PREVIEW_CHARS = 60000
JSON_PRETTY_LIMIT = 2 * 1024 * 1024
SEARCH_BODY_LIMIT = 16 * 1024 * 1024
NEEDLE_SHOWN = 60
LAST_BODY_DIR_KEY = "cache/last_body_dir"
INVALID_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
MAX_NAME_LENGTH = 150
FAILED_SHOWN = 10
HEX_BYTES = 512
HEX_BODY_LIMIT = 8 * 1024 * 1024
BLOB_INFO_WIDTH = 420
BLOB_HEX_WIDTH = 880
IMAGE_LIMIT = 8 * 1024 * 1024
IMAGE_WIDTH = 480


def cache_body(row: Row, limit: int) -> tuple[bytes, bytes, str]:
    """Read the body of a cache entry; give it as stored, decoded, and a note about the decoding."""
    raw = cache.read_body(row, limit)
    encoding = row["encoding"] or ("gzip" if raw[:2] == b"\x1f\x8b" else "")
    body, note = cache.decode_body(raw, encoding)
    return raw, body, note


def cache_detail(row: Row, colors: Colors, links: Any = None) -> Any:
    """Build the details of a cache entry with a preview of its body; give the text, or the text and its images."""
    pairs =[(title, row.get(key)) for title, key, _ in cols.CACHE] + [("Full cache key", row["key"]), ("Method", row["method"]), ("Request time (UTC)", row["request_time"]), ("Entry created (UTC)", row["created"]), ("Source", row["source"])]
    html = kv_table(pairs, colors)
    if row["headers"]:
        html += f"<h4 style='color:{colors['accent']}'>Response headers</h4>{kv_table(row['headers'], colors)}"
    if links:
        html += links.referenced_by_html(row, colors)
    html += f"<h4 style='color:{colors['accent']}'>Body</h4>"
    if not row["body_size"]:
        return html + "<p>(empty)</p>"
    resources: dict[str, Any] = {}
    try:
        raw, body, note = cache_body(row, IMAGE_LIMIT)
    except OSError as error:
        return html + f"<p>Cannot read the body: {esc(error)}</p>"
    kind = (row["content_type"] if row["content_type"] and not row["content_type"].startswith("application/octet") else cache.sniff_type(body[:32])).lower()
    image = image_resource(body) if kind.startswith("image/") and "svg" not in kind else None
    if note:
        html += f"<p><i>{esc(note)}</i></p>"
    if image is not None:
        name = f"cache://{abs(hash(row['key']))}"
        resources[name] = image
        html += f"<img src='{name}' width='{min(image.width(), IMAGE_WIDTH)}'>"
    elif any(item in kind for item in cache.TEXT_TYPES) or "guessed" in kind:
        text = body.decode("utf-8", "replace")
        try:
            text = dumps(json.loads(text)) if "json" in kind and len(text) < JSON_PRETTY_LIMIT else text
        except ValueError:
            pass
        shown = text[:TEXT_PREVIEW_CHARS]
        html += f"<pre>{esc(shown)}</pre>" + (f"<p><i>… {len(text) - len(shown):,} more characters not shown</i></p>" if len(text) > len(shown) else "")
    else:
        lines = [f"{offset:08x}  {body[offset : offset + 16].hex(' '):<47}" for offset in range(0, min(len(body), HEX_BYTES), 16)]
        html += f"<p>{esc(kind)} — first {min(len(body), HEX_BYTES)} bytes</p><pre>{esc(chr(10).join(lines))}</pre>"
    return html, resources


def cache_file_name(row: Row) -> str:
    """Give a safe file name for the body of a cache entry."""
    name = INVALID_NAME_CHARS.sub("_", Path(row["url"].split("?")[0].rstrip("/")).name)
    return name[:MAX_NAME_LENGTH].strip(" .") or "cache-body"


def save_cache_body(row: Row, decoded: bool) -> None:
    """Ask where to save the body of a cache entry, and write it."""
    target, _ = QFileDialog.getSaveFileName(None, "Save cache body", cache_file_name(row))
    if not target:
        return
    raw, body, _ = cache_body(row, cache.BODY_LIMIT)
    Path(norm_path(target)).write_bytes(body if decoded else raw)
    audit.record("Cache body saved", f"{row['url']} ({'decoded' if decoded else 'as stored'}) to {norm_path(target)}")


def free_path(folder: Path, name: str, taken: set[str]) -> Path:
    """Give a path in a folder for a file name that is not taken, adding a number if needed, and mark it taken."""
    stem, suffix = Path(name).stem, Path(name).suffix
    candidate, number = name, 1
    while candidate.casefold() in taken or (folder / candidate).exists():
        number += 1
        candidate = f"{stem} ({number}){suffix}"
    taken.add(candidate.casefold())
    return folder / candidate


def write_cache_bodies(rows: Rows, decoded: bool, folder: str | Path, progress: Progress, cancel: Cancel) -> tuple[int, list[str]]:
    """Write the bodies of cache entries to a folder; give how many were saved and why the others were not."""
    taken: set[str]
    failed: list[str]
    folder, taken, saved, failed = Path(folder), set(), 0, []
    for number, row in enumerate(rows):
        check_cancel(cancel)
        progress(f"Saving cache bodies ({number + 1:,} of {len(rows):,})", number, len(rows))
        try:
            if not row.get("body"):
                raise OSError("no body stored")
            raw, body, _ = cache_body(row, cache.BODY_LIMIT)
            free_path(folder, cache_file_name(row), taken).write_bytes(body if decoded else raw)
            saved += 1
        except Exception as error:
            failed.append(f"{cache_file_name(row)}: {error}")
    return saved, failed


def cache_bodies_saved(result: tuple[int, Sequence[str]], folder: str) -> None:
    """Report how many cache bodies were saved, with a button to show the folder."""
    saved, failed = result
    audit.record("Cache bodies saved", f"{saved:,} to {folder}" + (f"; {len(failed):,} not saved" if failed else ""))
    text = f"Saved {saved:,} cache {'body' if saved == 1 else 'bodies'} to:\n\n{folder}"
    if failed:
        text += f"\n\nNot saved ({len(failed):,}):\n" + "\n".join(failed[:FAILED_SHOWN]) + (f"\n… and {len(failed) - FAILED_SHOWN:,} more" if len(failed) > FAILED_SHOWN else "")
    box = QMessageBox(QMessageBox.Icon.Warning if failed else QMessageBox.Icon.Information, "Save cache bodies", text, QMessageBox.StandardButton.Ok, QApplication.activeWindow())
    box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    show = box.addButton("Show folder", QMessageBox.ButtonRole.ActionRole)
    box.exec()
    if box.clickedButton() is show:
        QDesktopServices.openUrl(QUrl.fromLocalFile(folder))


def save_cache_bodies(rows: Rows, decoded: bool, start_task: Callable[..., Any]) -> None:
    """Save the bodies of cache entries: one asks for a file, several ask for a folder and run as a task."""
    if len(rows) == 1:
        save_cache_body(rows[0], decoded)
        return
    folder = QFileDialog.getExistingDirectory(QApplication.activeWindow(), f"Save {len(rows):,} cache bodies to", settings().value(LAST_BODY_DIR_KEY, "", type=str))
    if not folder:
        return
    folder = norm_path(folder)
    settings().setValue(LAST_BODY_DIR_KEY, folder)
    start_task(
        "Saving cache bodies",
        lambda progress, cancel: write_cache_bodies(rows, decoded, folder, progress, cancel),
        lambda result: cache_bodies_saved(result, folder),
    )


def search_cache_bodies(rows: Rows, needle: str, progress: Progress, cancel: Cancel) -> set[int]:
    """Search the bodies of cache entries for a text; give the ids of the rows that hold it."""
    needle = needle.lower()
    hits: set[int] = set()
    candidates = [row for row in rows if 0 < row["body_size"] <= SEARCH_BODY_LIMIT and (cache.is_texty(row) or row["content_type"].startswith(("application/gzip", "application/json", "unknown")))]
    for number, row in enumerate(candidates, 1):
        if number % 25 == 0:
            check_cancel(cancel)
            progress(f"Searching cache bodies ({len(hits)} matches)", number, len(candidates))
        try:
            if needle in cache_body(row, SEARCH_BODY_LIMIT)[1].decode("utf-8", "replace").lower():
                hits.add(id(row))
        except OSError:
            continue
    return hits


def ask_body_search(page: TablePage, rows: Rows, start_task: Callable[..., Any]) -> None:
    """Ask for a text and search the cache bodies for it as a task."""
    needle, ok = QInputDialog.getText(page, "Search cache bodies", "Text to find inside cached text, JSON and compressed bodies:")
    if not ok or not needle:
        return

    def found(hits: Collection[int]) -> None:
        """Show only the cache entries whose body holds the text."""
        audit.record("Search of cache bodies", f"“{needle}”: {len(hits):,} of {len(rows):,} entries match")
        page.set_predicate(lambda row: id(row) in hits, f"cache entries whose body contains “{esc(shorten(needle, NEEDLE_SHOWN))}”")

    start_task("Searching cache bodies", lambda progress, cancel: search_cache_bodies(rows, needle, progress, cancel), found)


class CachePage(TablePage):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Build the table page with a hex view of the selected body beside it."""
        super().__init__(*args, **kwargs)
        self.hex = HexView()
        panel = QSplitter(Qt.Orientation.Horizontal)
        panel.addWidget(self.view)
        panel.addWidget(self.hex)
        panel.setSizes([BLOB_INFO_WIDTH, BLOB_HEX_WIDTH])
        panel.setStretchFactor(1, 1)
        self.splitter.addWidget(panel)
        self.view.show()

    def release(self) -> None:
        """Close the body in the hex view."""
        self.hex.release()

    def _selected(self, index: QModelIndex, _previous: Any = None) -> None:
        """Show the body of the selected entry in the hex view."""
        super()._selected(index)
        if self.detail_stale:
            return
        self.hex.release()
        if not index.isValid():
            self.hex.info.setText("Select a cache entry")
            return
        row = self.proxy.row_at(index)
        if not row["body_size"] or not row.get("body"):
            self.hex.info.setText("This entry has no stored body.")
            return
        try:
            raw, body, note = cache_body(row, HEX_BODY_LIMIT)
        except OSError as error:
            self.hex.info.setText(f"Cannot read the body: {error}")
            return
        shown = body if row["encoding"] and body is not raw else raw
        title = cache_file_name(row)
        text = (f"Decoded from {row['encoding']}. " if shown is not raw else "") + (f"{note}. " if note else "") + (f"Only the first {human_size(HEX_BODY_LIMIT)} are shown. " if row["body_size"] > HEX_BODY_LIMIT else "")
        self.hex.open_bytes(shown, title, text)
