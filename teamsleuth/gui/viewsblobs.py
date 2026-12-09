"""The Blobs page, which lists the blob files of the IndexedDB databases and previews them."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import QModelIndex, QUrl, Qt
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QFileDialog, QMessageBox, QSplitter

from teamsleuth import audit, log, reading, sources
from teamsleuth.aliases import Row, Rows
from teamsleuth.gui.hexview import HexView
from teamsleuth.gui.pages import TablePage, image_resource
from teamsleuth.idb import SNAPPY_VALUE_HEADER
from teamsleuth.profiles import PROFILE, dump_owners
from teamsleuth.render import esc, kv_table
from teamsleuth.util import human_size, norm_path, tail_path

from teamsleuth.gui.viewsbase import with_source
from teamsleuth.gui.viewscache import BLOB_HEX_WIDTH, BLOB_INFO_WIDTH, IMAGE_LIMIT, IMAGE_WIDTH

if TYPE_CHECKING:
    from teamsleuth.teamsbase import TeamsCase


MAGIC = (
    (b"\x89PNG", "PNG image"),
    (b"\xff\xd8\xff", "JPEG image"),
    (b"GIF8", "GIF image"),
    (b"RIFF", "RIFF container (WebP/WAV/AVI)"),
    (b"%PDF", "PDF document"),
    (b"PK\x03\x04", "ZIP container (Office / package)"),
    (SNAPPY_VALUE_HEADER, "Blink IndexedDB value wrapper, Snappy-compressed"),
    (b"\xff\x11\x01", "Blink IndexedDB value wrapper"),
)
BLOB_COLUMNS = [
    ("Blob (db/dir/number)", "name", 160),
    ("Size", "size", 80),
    ("Referenced by a record", "referenced", 130),
    ("MIME (from record)", "mime", 200),
    ("Origin", "origin", 200),
    ("Used by", "used_by", 500),
    ("Full path", "path", 400),
]


def blob_rows(case: TeamsCase) -> Rows:
    """List the blob files of the case with what refers to them."""
    references: defaultdict[str, list[str]] = defaultdict(list)
    mimes: dict[str, str] = {}
    for dump in case.dumps:
        for record in dump.records:
            for blob in record.blobs:
                references[blob["path"]].append(f"{record.database} / {record.store} / {record.key_text[:60]} [{record.state}]")
                mimes.setdefault(blob["path"], blob["mime"] or "")
    rows: Rows = []
    owners = dump_owners(case)
    for dump in case.dumps:
        for item in dump.blob_files:
            path = item["path"]
            rows.append(
                {
                    **({PROFILE: owners.get(dump.path, "")} if owners else {}),
                    "name": tail_path(path, 3),
                    "size": item["size"],
                    "referenced": item["referenced"],
                    "mime": mimes.get(path, ""),
                    "used_by": "; ".join(references.get(path, [])[:3]),
                    "origin": dump.origin,
                    "path": path,
                }
            )
    return rows


def blob_detail(row: Row, colors: Mapping[str, str]) -> Any:
    """Build the details of a blob, with a preview if it is an image; give the text, or the text and its images."""
    path = Path(row["path"])
    try:
        with reading.whole(sources.resolve(path)) as handle:
            data = handle.read(IMAGE_LIMIT)
    except OSError as error:
        return f"<p>Cannot read blob: {esc(error)}</p>"
    kind = next((label for magic, label in MAGIC if data.startswith(magic)), "unrecognised")
    pairs = [("File", row["path"]), ("Size", f"{row['size']:,} bytes ({human_size(row['size'])})"), ("Detected type", kind), ("MIME (from record)", row["mime"]), ("Used by", row["used_by"] or "no record references this blob")]
    html = kv_table(pairs, colors)
    resources: dict[str, Any] = {}
    image = image_resource(data) if kind.endswith("image") else None
    if image is not None:
        name = f"blob://{path.name}"
        resources[name] = image
        html += f"<h4>Preview</h4><img src='{name}' width='{min(image.width(), IMAGE_WIDTH)}'>"
    return html, resources


class BlobsPage(TablePage):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Build the table page with a hex view of the selected blob beside it."""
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
        """Close the blob in the hex view."""
        self.hex.release()

    def _selected(self, index: QModelIndex, _previous: Any = None) -> None:
        """Show the selected blob in the hex view."""
        super()._selected(index)
        if self.detail_stale:
            return
        self.hex.release()
        if not index.isValid():
            self.hex.info.setText("Select a blob")
            return
        try:
            self.hex.open(self.proxy.row_at(index)["path"])
        except OSError as error:
            self.hex.info.setText(f"Cannot read blob: {error}")


def open_folder(path: str | Path) -> None:
    """Open the nearest folder of a path that exists."""
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(next((item for item in Path(path).parents if item.is_dir()), Path(path).parent))))


def save_blob(row: Row) -> None:
    """Ask where to save a copy of a blob, and write it."""
    target, _ = QFileDialog.getSaveFileName(None, "Save a copy of the blob", Path(row["path"]).name)
    if target:
        target = norm_path(target)
        try:
            Path(target).write_bytes(reading.read_bytes(sources.resolve(row["path"])))
        except OSError as failure:
            log.warning("The blob %s was not copied: %s", row["path"], failure)
            QMessageBox.warning(None, "Save a copy of the blob", f"The copy was not saved:\n{reading.why(failure)}")
            return
        audit.record("Blob copied", f"{row['path']} to {target}")


def blobs_page(case: TeamsCase, tags: Any = None) -> BlobsPage:
    """Build the Blobs page."""
    columns, layout_key = with_source(case.accounts, BLOB_COLUMNS, "blobs")
    page = BlobsPage(
        columns,
        detail=blob_detail,
        stateful=False,
        tags=tags,
        tag_scope="blobs",
        layout_key=layout_key,
        actions=[("Open containing folder", lambda row: open_folder(row["path"])), ("Save a copy…", save_blob)],
    )
    page.set_rows(blob_rows(case))
    return page
