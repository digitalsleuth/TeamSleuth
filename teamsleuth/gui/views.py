import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices, QFont, QPageSize, QPdfWriter, QTextDocument
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QInputDialog,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from teamsleuth import __appname__, audit, cache, log
from teamsleuth.schema import schema_warnings
from teamsleuth import columns as cols
from teamsleuth import sources
from teamsleuth import discover
from teamsleuth.idb import check_cancel
from teamsleuth.gui.hexview import HexView
from teamsleuth.gui.imagelinks import ImageLinks
from teamsleuth.gui.pages import FILTER_CURRENT, FILTER_CURRENT_DELETED, TablePage, bubble_resources, image_resource
from teamsleuth.scheme import settings
from teamsleuth.render import (
    DEFAULT_COLORS,
    TRANSCRIPT_LIMIT,
    esc,
    kv_table,
    message_details,
    record_details,
    row_details,
    transcript_html,
)
from teamsleuth.util import dumps, human_size, norm_path, shorten, tail_path

PREVIEW_CHARS = 600
TEXT_PREVIEW_CHARS = 60000
JSON_PRETTY_LIMIT = 2 * 1024 * 1024
SEARCH_BODY_LIMIT = 16 * 1024 * 1024
TREE_WIDTH = 400
SOURCES_KEY = "raw/sources_shown"
LAST_BODY_DIR_KEY = "cache/last_body_dir"
INVALID_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
MAX_NAME_LENGTH = 150
FAILED_SHOWN = 10
HEX_BYTES = 512
HEX_BODY_LIMIT = 8 * 1024 * 1024
BLOB_INFO_WIDTH = 420
BLOB_HEX_WIDTH = 880
PDF_PAGE_SIZE = QPageSize.PageSizeId.Letter
PDF_FONT_POINTS = 10
PDF_NAME_LIMIT = 80
PDF_ID_SUFFIX = 8
UNSAFE_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
IMAGE_LIMIT = 8 * 1024 * 1024
IMAGE_WIDTH = 480
MAGIC = (
    (b"\x89PNG", "PNG image"),
    (b"\xff\xd8\xff", "JPEG image"),
    (b"GIF8", "GIF image"),
    (b"RIFF", "RIFF container (WebP/WAV/AVI)"),
    (b"%PDF", "PDF document"),
    (b"PK\x03\x04", "ZIP container (Office / package)"),
    (b"\xff\x11\x02", "Blink IndexedDB value wrapper, Snappy-compressed"),
    (b"\xff\x11\x01", "Blink IndexedDB value wrapper"),
)


def detail_for(columns):
    return lambda row, colors: row_details(row, columns, colors)


def wire_pdf_button(page, button, export):
    def update():
        rows = page.selected_rows()
        button.setEnabled(bool(rows))
        button.setText(f"Export {len(rows):,} as PDF…" if len(rows) > 1 else "Export PDF…")

    button.clicked.connect(lambda: export(page.selected_rows()))
    page.table.selectionModel().selectionChanged.connect(update)
    update()


def cache_body(row, limit):
    raw = cache.read_body(row, limit)
    encoding = row["encoding"] or ("gzip" if raw[:2] == b"\x1f\x8b" else "")
    body, note = cache.decode_body(raw, encoding)
    return raw, body, note


def cache_detail(row, colors, links=None):
    pairs =[(title, row.get(key)) for title, key, _ in cols.CACHE] + [("Full cache key", row["key"]), ("Method", row["method"]), ("Request time (UTC)", row["request_time"]), ("Entry created (UTC)", row["created"]), ("Source", row["source"])]
    html = kv_table(pairs, colors)
    if row["headers"]:
        html += f"<h4 style='color:{colors['accent']}'>Response headers</h4>{kv_table(row['headers'], colors)}"
    if links:
        html += links.referenced_by_html(row, colors)
    html += f"<h4 style='color:{colors['accent']}'>Body</h4>"
    if not row["body_size"]:
        return html + "<p>(empty)</p>"
    resources = {}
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


def cache_file_name(row):
    name = INVALID_NAME_CHARS.sub("_", Path(row["url"].split("?")[0].rstrip("/")).name)
    return name[:MAX_NAME_LENGTH].strip(" .") or "cache-body"


def save_cache_body(row, decoded):
    target, _ = QFileDialog.getSaveFileName(None, "Save cache body", cache_file_name(row))
    if not target:
        return
    raw, body, _ = cache_body(row, cache.BODY_LIMIT)
    Path(norm_path(target)).write_bytes(body if decoded else raw)
    audit.record("Cache body saved", f"{row['url']} ({'decoded' if decoded else 'as stored'}) to {norm_path(target)}")


def free_path(folder, name, taken):
    stem, suffix = Path(name).stem, Path(name).suffix
    candidate, number = name, 1
    while candidate.casefold() in taken or (folder / candidate).exists():
        number += 1
        candidate = f"{stem} ({number}){suffix}"
    taken.add(candidate.casefold())
    return folder / candidate


def write_cache_bodies(rows, decoded, folder, progress, cancel):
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


def cache_bodies_saved(result, folder):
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


def save_cache_bodies(rows, decoded, start_task):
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


def search_cache_bodies(rows, needle, progress, cancel):
    needle = needle.lower()
    hits = set()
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


def pdf_file_stem(row):
    title = UNSAFE_NAME.sub("_", row["title"] or "").strip(" ._")[:PDF_NAME_LIMIT] or "conversation"
    suffix = UNSAFE_NAME.sub("", row["id"] or "").replace(".", "")[-PDF_ID_SUFFIX:]
    return f"{title} [{suffix}]" if suffix else title


def write_pdf(path, title, html, resources=None):
    document = QTextDocument()
    document.setDefaultFont(QFont(QApplication.font().family(), PDF_FONT_POINTS))
    for name, image in {**bubble_resources(html), **(resources(html) if resources else {})}.items():
        document.addResource(QTextDocument.ResourceType.ImageResource, QUrl(name), image)
    document.setHtml(html)
    writer = QPdfWriter(norm_path(path))
    writer.setPageSize(QPageSize(PDF_PAGE_SIZE))
    writer.setTitle(title)
    writer.setCreator(__appname__)
    document.print(writer)


def export_pdfs(parent, rows, transcript, resources=None):
    rows = list({row["id"]: row for row in reversed(rows)}.values())[::-1]
    if not rows:
        return
    folder = QFileDialog.getExistingDirectory(parent, f"Choose a folder for {len(rows):,} PDF{'s' if len(rows) != 1 else ''}")
    if not folder:
        return
    folder = norm_path(folder)
    progress = QProgressDialog("Preparing…", "Cancel", 0, len(rows), parent)
    progress.setWindowTitle("Export PDF")
    progress.setMinimumDuration(0)
    progress.setAutoClose(False)
    progress.setAutoReset(False)
    used, written, failed = set(), [], []
    for number, row in enumerate(rows):
        progress.setLabelText(f"{number + 1} of {len(rows)}: {row['title'] or row['id']}")
        progress.setValue(number)
        QApplication.processEvents()
        if progress.wasCanceled():
            break
        stem = pdf_file_stem(row)
        path, copy = Path(folder) / f"{stem}.pdf", 1
        while path.name.lower() in used or path.exists():
            copy += 1
            path = Path(folder) / f"{stem} ({copy}).pdf"
        used.add(path.name.lower())
        try:
            write_pdf(path, row["title"] or row["id"], transcript(row, DEFAULT_COLORS), resources)
            written.append(path)
        except OSError as error:
            failed.append(f"{path.name}: {error}")
    progress.close()
    audit.record("Conversations exported to PDF", f"{len(written):,} file(s) to {folder}: {audit.keys_text(path.name for path in written)}")
    text = f"Wrote {len(written):,} PDF{'s' if len(written) != 1 else ''} to:\n{folder}"
    if failed:
        text += "\n\nFailed:\n" + "\n".join(failed[:10])
    QMessageBox.information(parent, "Export PDF", text)


def build_table_pages(case, actions, start_task, tags=None):
    by_conversation = defaultdict(list)
    for message in case.messages:
        by_conversation[message["conversation_id"]].append(message)
    links = ImageLinks(case, lambda row: cache_body(row, IMAGE_LIMIT)[1])
    pages = {}
    for attribute, title, columns in cols.TABLES:
        kwargs = {"detail": detail_for(columns)}
        if attribute == "messages":

            def message_detail(row, colors, columns=columns):
                html = message_details(row, columns, colors, case.directory.label, links.resolver(), links.candidates_html(row, colors))
                return html, links.resources(html)

            kwargs["detail"] = message_detail
        elif attribute == "conversations":

            def transcript(row, colors, limit=TRANSCRIPT_LIMIT):
                return transcript_html(
                    by_conversation.get(row["id"], []), row["title"], colors, limit, me=case.directory.me, conversation_id=row["id"], label=case.directory.label, images=links.resolver()
                )

            def export_pdf(rows):
                export_pdfs(QApplication.activeWindow(), rows, lambda row, colors: transcript(row, colors, 0), links.resources)

            def shown_transcript(row, colors):
                html = transcript(row, colors)
                return html, {**bubble_resources(html), **links.resources(html)}

            pdf_button = QPushButton("Export PDF…")
            kwargs.update(
                detail=shown_transcript,
                default_filter=FILTER_CURRENT,
                orientation=Qt.Orientation.Horizontal,
                extra_widgets=[pdf_button],
                multi_actions=[("Export selected as PDF…", export_pdf)],
            )
        elif attribute == "people":
            kwargs["default_filter"] = FILTER_CURRENT
        elif attribute == "timeline":
            kwargs["default_filter"] = FILTER_CURRENT_DELETED
        elif attribute == "cache_entries":
            find, clear = QPushButton("Search bodies…"), QPushButton("Clear")
            kwargs.update(
                detail=lambda row, colors: cache_detail(row, colors, links),
                extra_widgets=[find, clear],
                multi_actions=[
                    ("Save body as stored…", lambda rows: save_cache_bodies(rows, False, start_task)),
                    ("Save body decoded…", lambda rows: save_cache_bodies(rows, True, start_task)),
                ],
            )
        if attribute in actions:
            kwargs["actions"] = actions[attribute]
        page = (CachePage if attribute == "cache_entries" else TablePage)(columns, tags=tags, tag_scope=attribute, **kwargs)
        page.set_rows(getattr(case, attribute))
        if attribute == "conversations":
            wire_pdf_button(page, pdf_button, export_pdf)
        if attribute == "cache_entries":
            find.clicked.connect(lambda _=False, page=page: ask_body_search(page, case.cache_entries, start_task))
            clear.clicked.connect(lambda _=False, page=page: page.set_predicate(None))
        pages[attribute] = (title, page)
    return pages


def ask_body_search(page, rows, start_task):
    needle, ok = QInputDialog.getText(page, "Search cache bodies", "Text to find inside cached text, JSON and compressed bodies:")
    if not ok or not needle:
        return

    def found(hits):
        audit.record("Search of cache bodies", f"“{needle}”: {len(hits):,} of {len(rows):,} entries match")
        page.set_predicate(lambda row: id(row) in hits)

    start_task("Searching cache bodies", lambda progress, cancel: search_cache_bodies(rows, needle, progress, cancel), found)


def raw_columns(labels):
    return [
        ("Source", lambda r: labels.get(r.source, Path(r.source).name), 190),
        ("Database", lambda r: r.database, 220),
        ("Store", lambda r: r.store, 160),
        ("Key", lambda r: r.key_text, 240),
        ("State", lambda r: r.state, 75),
        ("Seq", lambda r: r.seq, 70),
        ("Ver", lambda r: r.versions, 40),
        ("Files", lambda r: ", ".join(r.files), 130),
        ("Flags", lambda r: ", ".join(r.flags), 130),
        ("Value", lambda r: r.error or shorten(dumps(r.value, indent=None)[:PREVIEW_CHARS], PREVIEW_CHARS), 500),
    ]


def raw_search_text(record):
    value = "" if record.value is None else dumps(record.value, indent=None)
    return f"{record.database} {record.store} {record.key_text} {record.error} {value}"


class RawPage(QWidget):
    def __init__(self, dumps_list, labels, tags=None, parent=None):
        super().__init__(parent)
        self.dumps = dumps_list
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Source / database / store", "Records"])
        self.tree.setColumnWidth(0, 360)
        self.tree.setVisible(settings().value(SOURCES_KEY, True, type=bool))
        self.page = TablePage(
            raw_columns(labels),
            detail=lambda record, colors: record_details(record, colors),
            default_filter=0,
            search_hook=raw_search_text,
            tags=tags,
            tag_scope="raw",
        )
        self.page.set_rows([record for dump in dumps_list for record in dump.records])
        self.set_colors = self.page.set_colors
        self._fill(labels)
        self.tree.itemSelectionChanged.connect(self._selected)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self.tree)
        splitter.addWidget(self.page)
        splitter.setSizes([TREE_WIDTH, 1100])
        splitter.setCollapsible(1, False)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(splitter)

    def set_sources_shown(self, shown):
        self.tree.setVisible(shown)

    def reveal(self, index):
        self.tree.setCurrentItem(self.tree.topLevelItem(0))
        return self.page.reveal(index)

    def _fill(self, labels):
        everything = QTreeWidgetItem(["All sources", f"{self.page.model.rowCount():,}"])
        everything.setData(0, Qt.ItemDataRole.UserRole, ("all",))
        self.tree.addTopLevelItem(everything)
        for dump in self.dumps:
            databases = defaultdict(Counter)
            for record in dump.records:
                databases[record.database][record.store] += 1
            top = QTreeWidgetItem([f"{labels.get(dump.path, dump.path)}", f"{len(dump.records):,}"])
            top.setData(0, Qt.ItemDataRole.UserRole, ("source", dump.path))
            self.tree.addTopLevelItem(top)
            for database, stores in sorted(databases.items()):
                node = QTreeWidgetItem([database, f"{sum(stores.values()):,}"])
                node.setData(0, Qt.ItemDataRole.UserRole, ("database", dump.path, database))
                top.addChild(node)
                if len(stores) > 1 or next(iter(stores)):
                    for store, count in sorted(stores.items()):
                        leaf = QTreeWidgetItem([store or "(default)", f"{count:,}"])
                        leaf.setData(0, Qt.ItemDataRole.UserRole, ("store", dump.path, database, store))
                        node.addChild(leaf)
        self.tree.setCurrentItem(everything)

    def _selected(self):
        items = self.tree.selectedItems()
        if not items:
            return
        kind, *rest = items[0].data(0, Qt.ItemDataRole.UserRole)
        predicates = {
            "all": lambda r: True,
            "source": lambda r: r.source == rest[0],
            "database": lambda r: r.source == rest[0] and r.database == rest[1],
            "store": lambda r: r.source == rest[0] and r.database == rest[1] and r.store == rest[2],
        }
        self.page.set_predicate(predicates[kind])


def blob_rows(case):
    references = defaultdict(list)
    mimes = {}
    for dump in case.dumps:
        for record in dump.records:
            for blob in record.blobs:
                references[blob["path"]].append(f"{record.database} / {record.store} / {record.key_text[:60]} [{record.state}]")
                mimes.setdefault(blob["path"], blob["mime"] or "")
    rows = []
    for dump in case.dumps:
        for item in dump.blob_files:
            path = item["path"]
            rows.append(
                {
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


BLOB_COLUMNS = [
    ("Blob (db/dir/number)", "name", 160),
    ("Size", "size", 80),
    ("Referenced by a record", "referenced", 130),
    ("MIME (from record)", "mime", 200),
    ("Origin", "origin", 200),
    ("Used by", "used_by", 500),
    ("Full path", "path", 400),
]


def blob_detail(row, colors):
    path = Path(row["path"])
    try:
        with open(sources.resolve(path), "rb") as handle:
            data = handle.read(IMAGE_LIMIT)
    except OSError as error:
        return f"<p>Cannot read blob: {esc(error)}</p>"
    kind = next((label for magic, label in MAGIC if data.startswith(magic)), "unrecognised")
    pairs = [("File", row["path"]), ("Size", f"{row['size']:,} bytes ({human_size(row['size'])})"), ("Detected type", kind), ("MIME (from record)", row["mime"]), ("Used by", row["used_by"] or "no record references this blob")]
    html = kv_table(pairs, colors)
    resources = {}
    image = image_resource(data) if kind.endswith("image") else None
    if image is not None:
        name = f"blob://{path.name}"
        resources[name] = image
        html += f"<h4>Preview</h4><img src='{name}' width='{min(image.width(), IMAGE_WIDTH)}'>"
    return html, resources


class BlobsPage(TablePage):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.hex = HexView()
        panel = QSplitter(Qt.Orientation.Horizontal)
        panel.addWidget(self.view)
        panel.addWidget(self.hex)
        panel.setSizes([BLOB_INFO_WIDTH, BLOB_HEX_WIDTH])
        panel.setStretchFactor(1, 1)
        self.splitter.addWidget(panel)
        self.view.show()

    def release(self):
        self.hex.release()

    def _selected(self, index, _previous=None):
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


class CachePage(TablePage):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.hex = HexView()
        panel = QSplitter(Qt.Orientation.Horizontal)
        panel.addWidget(self.view)
        panel.addWidget(self.hex)
        panel.setSizes([BLOB_INFO_WIDTH, BLOB_HEX_WIDTH])
        panel.setStretchFactor(1, 1)
        self.splitter.addWidget(panel)
        self.view.show()

    def release(self):
        self.hex.release()

    def _selected(self, index, _previous=None):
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


def open_folder(path):
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(path).parent)))


def save_blob(row):
    target, _ = QFileDialog.getSaveFileName(None, "Save a copy of the blob", Path(row["path"]).name)
    if target:
        target = norm_path(target)
        Path(target).write_bytes(Path(sources.resolve(row["path"])).read_bytes())
        audit.record("Blob copied", f"{row['path']} to {target}")


def blobs_page(case, tags=None):
    page = BlobsPage(
        BLOB_COLUMNS,
        detail=blob_detail,
        stateful=False,
        tags=tags,
        tag_scope="blobs",
        actions=[("Open containing folder", lambda row: open_folder(row["path"])), ("Save a copy…", save_blob)],
    )
    page.set_rows(blob_rows(case))
    return page


def case_pairs(case):
    if not case.meta:
        return []
    count, size = sources.summary()
    if count:
        stored = f"{count:,} source files embedded ({human_size(size)} before compression)"
    elif case.meta.get("path"):
        stored = f"not embedded — views of raw files need the original folder ({case.root})"
    else:
        stored = ""
    pairs = [
        ("Case", case.meta.get("name")),
        ("Case number", case.meta.get("number")),
        ("Examiner", case.meta.get("examiner")),
        ("Notes", case.meta.get("notes")),
        ("Case file", case.meta.get("path")),
        ("Case file created (UTC)", case.meta.get("created_utc")),
        ("Source files", stored),
        ("Log file", log.path()),
    ]
    return [(label, value) for label, value in pairs if value]


def overview_html(case, colors):
    flags = Counter(flag for dump in case.dumps for record in dump.records for flag in record.flags)
    states = Counter(record.state for dump in case.dumps for record in dump.records)
    v8_flags = {flag: count for flag, count in flags.items() if flag.startswith("v8-format-")}
    errors = [record for dump in case.dumps for record in dump.records if record.error]
    kinds = Counter(item.kind for item in case.artifacts)
    sizes = Counter()
    for item in case.artifacts:
        sizes[item.kind] += item.size
    inventory = [(discover.KIND_LABELS.get(kind, kind), f"{count} item(s), {human_size(sizes[kind])}{' — parsed automatically' if kind in discover.AUTO_KINDS else ''}") for kind, count in sorted(kinds.items())]
    counts = [(title, f"{len(getattr(case, attribute)):,}") for attribute, title, _ in cols.TABLES]
    findings = [
        ("Records parsed", f"{sum(states.values()):,} — current {states['current']:,}, historical {states['historical']:,}, deleted {states['deleted']:,}, deletion markers {states['tombstone']:,}"),
        ("Newer V8 serialization format", ", ".join(f"{name.split('-')[-1]}: {count:,} records" for name, count in sorted(v8_flags.items())) or "none"),
        ("Records that could not be decoded", f"{len(errors):,}" + (" — see the Raw records tab (error text is shown for each)" if errors else "")),
        ("Records only in obsolete LevelDB files", f"{flags['orphaned-file']:,} (files not referenced by the MANIFEST — often leftover from compaction; may hold deleted data)"),
        ("Blob-wrapped values", f"{flags['blob-wrapped']:,} decoded from external blob files; {flags['blob-missing']:,} blob file(s) missing"),
    ]
    caches = defaultdict(lambda: [0, 0, 0])
    for row in case.cache_entries:
        summary = caches[row["cache"].split(":")[0]]
        summary[0] += 1
        summary[1] += row["body_size"]
        summary[2] += row["state"] == "deleted"
    cache_summary = [(kind, f"{count:,} entries, {human_size(size)} of bodies, {recovered:,} unreferenced / recovered") for kind, (count, size, recovered) in sorted(caches.items())]
    heading = f"color:{colors['accent']}"
    legend = (
        "<p><b>Record states</b>: <b>current</b> — newest version of a key; "
        "<span style='color:#8a8a8a'><i>historical</i></span> — an older version that LevelDB has not yet compacted away (e.g. before an edit); "
        "<span style='color:#cc3333'>deleted</span> — the last version before a deletion marker was written; "
        "<span style='color:#cc7a00'>tombstone</span> — the deletion marker itself.</p>"
    )
    warnings = schema_warnings(case)
    notice = (
        f"<h3 style='color:{colors['warn']}'>Warnings</h3><ul>{''.join(f'<li>{esc(text)}</li>' for text in warnings)}</ul>" if warnings else ""
    )
    return (
        f"<h2>Microsoft Teams artifact analysis</h2>{kv_table(case_pairs(case) + list(case.info.items()), colors)}{notice}"
        f"<h3 style='{heading}'>Extracted data</h3>{kv_table(counts, colors)}"
        f"<h3 style='{heading}'>Analyst notes</h3>{kv_table(findings, colors)}{legend}"
        f"<h3 style='{heading}'>Artifact inventory</h3>{kv_table(inventory, colors)}"
        f"<h3 style='{heading}'>Browser caches (Web cache tab)</h3>"
        f"{kv_table(cache_summary, colors) if cache_summary else '<p>No cache entries found.</p>'}"
        "<p>Not parsed: Code Cache (V8 bytecode) and GPU / shader caches — they hold no user content.</p>"
    )
