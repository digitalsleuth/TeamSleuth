"""The tagged-items and notes pages, and the page that searches the whole case and lists what it finds."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable, Mapping
from html import unescape
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import QDate, QModelIndex
from PyQt6.QtGui import QShowEvent
from PyQt6.QtWidgets import QCheckBox, QComboBox, QDateEdit, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMessageBox, QPushButton, QVBoxLayout, QWidget

from teamsleuth import audit, cache, logs, reading, sources, zone
from teamsleuth.aliases import Cancel, Progress, Row, Rows
from teamsleuth.matcher import ANY, MODES, TERM_LIMIT, Matcher, quote_terms
from teamsleuth.derive import TITLES, parse_key
from teamsleuth.gui.artifactsearch import BINARY_LIMIT, binary_values, search_artifacts, search_bytes, where_found
from teamsleuth.gui import jump
from teamsleuth.gui.filespage import line_detail
from teamsleuth.gui.fonts import scaled
from teamsleuth.gui.models import state_of
from teamsleuth.gui.pages import FittingLabel, TablePage
from teamsleuth.gui.tagging import edit_note
from teamsleuth.gui.views import SEARCH_BODY_LIMIT, cache_body, with_source
from teamsleuth.idb import IdbRecord, check_cancel
from teamsleuth.links import CONVERSATION_STORE
from teamsleuth.notifications import FEED_STORE, THREAD
from teamsleuth.profiles import PROFILE, dump_owners, label_for
from teamsleuth.render import Colors, cell, esc, kv_table, note_html, record_details
from teamsleuth.teams import SPECIAL_THREADS, store_key, title_map
from teamsleuth.util import human_size, norm_path, shorten, tail_path

if TYPE_CHECKING:
    from teamsleuth.gui.tagging import TagStore
    from teamsleuth.teamsbase import TeamsCase

TEXT_LIMIT = 400
RAW_SOURCE_PARTS = 2
SPECS: dict[str, tuple[Any, ...]] = {
    "conversations": ("last_message", "last_sender", "title", "kind"),
    "messages": ("time", "from_name", "body", "conversation_title"),
    "notifications": ("time", "actor", lambda r: ": ".join(filter(None, (r.get("kind"), r.get("what")))), "conversation"),
    "user_profiles": ("time", None, "name", "email"),
    "people": ("last_seen", None, "name", "email"),
    "missing_threads": ("time", None, lambda r: f"Index trace of missing thread {r.get('thread_id', '')}", "conversation"),
    "calendar": ("start", "organizer", "subject", "origin"),
    "calls": ("start", "caller", lambda r: f"{r.get('direction', '')} {r.get('call_type', '')} call to {r.get('callee', '')} ({r.get('call_state', '')})", "origin"),
    "meetings": ("time", "actor", lambda r: ": ".join(filter(None, (r.get("kind"), r.get("subject")))), "conversation"),
    "files": ("time", "who", "name", "conversation"),
    "links": ("time", "who", lambda r: r.get("title") or r.get("url"), "conversation"),
    "downloads": ("time", None, "name", "outcome"),
    "activity": ("time", "actor", lambda r: " ".join(filter(None, (r.get("category"), r.get("kind"), r.get("subtype")))), "thread"),
    "reactions": ("time", "user", lambda r: f"{r.get('reaction', '')} on {r.get('message_from', '')}: {r.get('message', '')}", "conversation"),
    "markers": ("time", None, "conversation", "source"),
    "events": ("time", None, "message", "kind"),
    "search_history": ("time", None, "name", "kind"),
    "sync_history": ("time", None, lambda r: f"Sync history of {r.get('conversation', '')}", "prunings"),
    "contacts": ("modified", None, "name", "emails"),
    "team_tags": ("time", None, "name", "conversation"),
    "tabs": ("time", None, "name", "conversation"),
    "loop_texts": ("time", "authors", lambda r: r.get("text") or r.get("removed") or r.get("note"), "conversation"),
    "whiteboards": ("time", "by", lambda r: " ".join(filter(None, (r.get("kind"), r.get("text") or r.get("note")))), "board"),
    "app_visits": ("time", None, lambda r: r.get("title") or r.get("url"), "how"),
    "log_events": ("time", None, "event", "message"),
    "cards": ("created", None, "text", "conversation"),
    "app_state": ("time", None, "name", "kind"),
    "cache_entries": ("time", None, "url", "content_type"),
    "tokens": ("seen", "user", lambda r: f"{r.get('kind', '')}: {r.get('audience', '')}", "stored_in"),
    "timeline": ("time", "actor", "summary", "conversation"),
    "raw": (None, None, lambda r: f"{r.database} / {r.store} / {r.key_text}", lambda r: tail_path(r.source, RAW_SOURCE_PARTS)),
    "blobs": (None, None, "name", "origin"),
    "inventory": (None, None, "rel", "label"),
    "log_files": ("first", None, "rel", None),
}
TAGGED_COLUMNS = [
    ("Tags", "tags", 150),
    ("Type", "type", 110),
    ("Time (UTC)", "time", 150),
    ("Who", "who", 160),
    ("Item", "item", 460),
    ("Context", "context", 260),
    ("State", "state", 75),
    ("Note", "note_line", 260),
]
TAGGED_EMPTY_HTML = "<p style='color:{dim}'>Nothing is tagged yet (or no tagged item matches the Tags menu filter).<br>Select rows in any table and use the Tag button to tag them.</p>"
NOTES_EMPTY_HTML = "<p style='color:{dim}'>No item has a note yet.<br>Right-click a row in any table and choose Tag → Add note…, or use the Tag button.</p>"
RESULT_LIMIT = 20000
PARTIAL_SUMMARY = " — WARNING: {count:,} other database(s) or blob file(s) could not be read in full (hover for details)"
PARTIAL_HINT = "These could not be read in full, so matches in them can be missing:"
PARTIAL_LISTED = 20
CHECK_EVERY = 4000
BODY_CHECK_EVERY = 25
SNIPPET_BEFORE = 40
SNIPPET_AFTER = 90
MARK_STYLE = "background-color:#ffd54f; color:#000000"
TEXT_RE = re.compile(r">([^<>]+)<")
LOG_TYPE, BODY_TYPE, BLOB_TYPE = "Log line", "Web cache body", "Blob file"
SEARCH_COLUMNS = [
    ("Type", "type", 110),
    ("Time (UTC)", "time", 150),
    ("Who", "who", 150),
    ("Item", "item", 340),
    ("Context", "context", 220),
    ("Match", "match", 420),
    ("State", "state", 75),
]
SEARCH_EMPTY_HTML = "<p style='color:{dim}'>{message}</p>"
HINT = "Type a word, a phrase, a list of words or a regular expression above and press Enter. The search covers the parsed tables, raw records and the binary data in them, blob files, cached web bodies, log files and other artifacts of this case, and ignores upper / lower case unless “Match case” is ticked."
MODE_TIP = (
    "Exact phrase: the text must appear as typed.\n"
    "All words, any order: every word must appear somewhere in the item; put a phrase in quotes.\n"
    "Any of the words: at least one word or quoted phrase must appear (also used for keyword files).\n"
    "Regular expression: Python syntax; ^ and $ match at the start and end of a line."
)
DATE_TIP = "Only items that have a time inside these days (in the time zone you are viewing). Raw records, blobs, the inventory and other artifacts have no time and are skipped."
DATE_FORMAT = "yyyy-MM-dd"
DAY_START, DAY_END, FRACTION_END = " 00:00:00", " 23:59:59", ".999999"
STORED_HEADER = "Saved searches…"
STORED_WIDTH = 180
NAME_LIMIT = 40
AUDIT_TEXT_LIMIT = 600
KEYWORD_FILTER = "Keyword lists (*.txt *.lst *.csv);;All files (*)"


def date_span(case: TeamsCase) -> tuple[QDate, QDate]:
    """Give the first and last day of the messages, or today if there are none."""
    days = sorted({row["time"][:10] for row in case.messages if len(row.get("time") or "") >= 10})
    first, last = (QDate.fromString(days[0], DATE_FORMAT), QDate.fromString(days[-1], DATE_FORMAT)) if days else (QDate(), QDate())
    today = QDate.currentDate()
    return (first if first.isValid() else today), (last if last.isValid() else today)


def field(spec: Any, row: Any) -> str:
    """Read a field of a row, by key or function, as short text on one line."""
    if spec is None:
        return ""
    value = spec(row) if callable(spec) else row.get(spec, "")
    return " ".join(cell(value).split())[:TEXT_LIMIT]


def describe(scope: str, source: Any, page: TablePage | None = None) -> dict[str, str]:
    """Describe a row of a table by its time, who, item, context and state."""
    time_spec, who, item, context = SPECS[scope]
    return {
        "profile": page.source_label(source) if page else "",
        "time": field(time_spec, source),
        "who": field(who, source),
        "item": field(item, source),
        "context": field(context, source),
        "state": state_of(source) or "",
    }


def several_sources(pages: Mapping[str, TablePage]) -> bool:
    """Tell whether the pages show a column for the data source."""
    return any(page.source_column is not None for page in pages.values())


def source_detail(page: TablePage, source: Any, colors: Colors) -> Any:
    """Build the details of a row of a page; give the text, or the text and its images."""
    if page.detail:
        return page.detail(source, colors)
    return kv_table([(column[0], page.model.value(source, number)) for number, column in enumerate(page.columns)], colors)


def with_note(row: Row, colors: Colors) -> tuple[str, dict[str, Any]]:
    """Build the details of a tagged item, with its note first."""
    result = source_detail(row["page"], row["row"], colors)
    html, resources = result if isinstance(result, tuple) else (result, {})
    return note_html(row["note"], colors) + html, resources


class TaggedPage(TablePage):
    def __init__(self, store: TagStore, sources: Mapping[str, TablePage], goto: Callable[..., Any], parent: QWidget | None = None, notes: bool = False) -> None:
        """Build the page of the tagged items, or of the items with a note."""
        note = FittingLabel()
        others, layout_key = with_source(several_sources(sources), TAGGED_COLUMNS[1:], "notes" if notes else "tagged")
        super().__init__(
            [TAGGED_COLUMNS[0], *others],
            detail=with_note,
            actions=[("Edit note…", lambda row: edit_note(self, store, row["key"]))],
            multi_actions=[] if notes else [("Remove all tags from the selected items", lambda rows: store.clear_keys([row["key"] for row in rows]))],
            extra_widgets=[note],
            layout_key=layout_key,
            tags_column=0,
            parent=parent,
        )
        self.note = note
        self.notes = notes
        self.store = store
        self.sources = sources
        self.goto = goto
        self.dirty = True
        self.menu_hooks.append(lambda menu, row: jump.add(menu, row["scope"], row.get("type"), lambda: goto(row["scope"], row["index"])))
        self.show_bubbles(store, lambda row: row["tag_names"])
        self.table.doubleClicked.connect(self._open)
        store.changed.connect(self._mark)
        store.filter_changed.connect(self._mark)

    def _open(self, index: QModelIndex) -> None:
        """Go to the item of a row in its own page."""
        row = self.proxy.row_at(index)
        self.goto(row["scope"], row["index"])

    def _mark(self) -> None:
        """Note that the rows are out of date, and refresh them if the page is visible."""
        self.dirty = True
        if self.isVisible():
            self.refresh()
        else:
            self.count_changed.emit()

    def showEvent(self, event: QShowEvent | None) -> None:
        """Refresh the rows if they are out of date."""
        super().showEvent(event)
        if self.dirty:
            self.refresh()
        else:
            self._explain_if_empty()

    def shown_count(self) -> int:
        """Give the number of rows shown, refreshing them first if they are out of date."""
        if self.dirty:
            self.refresh()
        return super().shown_count()

    def _explain_if_empty(self) -> None:
        """Say why the page is empty."""
        if not self.model.rowCount():
            self.view.setHtml((NOTES_EMPTY_HTML if self.notes else TAGGED_EMPTY_HTML).format(**self.colors))

    def refresh(self) -> None:
        """Collect the tagged items again."""
        self.dirty = False
        rows = collect_tagged(self.store, self.sources, self.store.matches if self.store.selected else None, self.store.notes if self.notes else None)
        self.set_rows(rows)
        chosen = [name for name in self.store.names if name in self.store.selected]
        self.note.setText(f"Tag filter: {'all' if self.store.match_all and len(chosen) > 1 else 'any'} of {', '.join(chosen)}" if chosen else "")
        self._explain_if_empty()


def tagged_row(store: TagStore, key: str, scope: str, index: int, page: TablePage) -> Row:
    """Build the row of a tagged item."""
    source = page.model.rows[index]
    return {
        "key": key,
        "scope": scope,
        "index": index,
        "type": TITLES.get(scope, scope),
        "tags": store.label(key),
        "tag_names": store.names_for(key),
        "note": store.note(key),
        "note_line": " ".join(store.note(key).split()),
        **describe(scope, source, page),
        "page": page,
        "row": source,
    }


def collect_tagged(store: TagStore, sources: Mapping[str, TablePage], keep: Callable[[str], bool] | None = None, keys: Iterable[str] | None = None) -> Rows:
    """Collect the rows of the tagged items, or of the given keys, in the order of the pages."""
    order = {scope: number for number, scope in enumerate(sources)}
    rows: Rows = []
    for key in store.items if keys is None else keys:
        if keep is not None and not keep(key):
            continue
        try:
            scope, index = parse_key(key)
        except ValueError:
            continue
        page = sources.get(scope)
        if page is not None and index < len(page.model.rows):
            rows.append(tagged_row(store, key, scope, index, page))
    rows.sort(key=lambda row: (order[row["scope"]], row["index"]))
    return rows


def snippet(text: str, matcher: Matcher) -> str:
    """Give the part of a text around the first match, on one line."""
    first, last = matcher.first(text)
    start, end = max(0, first - SNIPPET_BEFORE), min(len(text), last + SNIPPET_AFTER)
    return ("…" if start else "") + " ".join(text[start:end].split()) + ("…" if end < len(text) else "")


def match_of(page: TablePage, row: Any, matcher: Matcher) -> str:
    """Say where a row matches, with the text around the match."""
    if page.model.search_hook:
        return f"Record: {snippet(page.model.search_hook(row), matcher)}"
    for number in page.model.text_columns()[1 if page.tags else 0 :]:
        value = cell(page.model.value(row, number))
        if matcher.combined.search(value):
            return f"{page.columns[number][0]}: {snippet(value, matcher)}"
    return snippet(" ".join(cell(page.model.value(row, number)) for number in range(len(page.columns))), matcher)


def highlight(html: str, matcher: Matcher) -> str:
    """Mark the matches in the text of some HTML."""
    if not matcher:
        return html

    def mark(part: re.Match[str]) -> str:
        """Mark the matches in one piece of text."""
        pieces: list[str]
        text, pieces, last = unescape(part.group(1)), [], 0
        for start, end in matcher.spans(text):
            pieces += [esc(text[last:start]), f"<span style='{MARK_STYLE}'>{esc(text[start:end])}</span>"]
            last = end
        return f">{''.join(pieces)}{esc(text[last:])}<" if pieces else part.group(0)

    return TEXT_RE.sub(mark, html)


def conversation_names(case: TeamsCase) -> Callable[[IdbRecord], str]:
    """Give a function that names the conversation a raw record belongs to."""
    owners = dump_owners(case)
    titles = {label: title_map([row for row in case.conversations if row.get(PROFILE) == label]) for label in {owners.get(dump.path) for dump in case.dumps}}

    def conversation_of(record: IdbRecord) -> str:
        """Name the conversation of a raw record, or give an empty text."""
        value = record.value if isinstance(record.value, dict) else {}
        store = store_key(record)
        ident = THREAD if store == FEED_STORE else value.get("conversationId") or (value.get("id") if store == CONVERSATION_STORE else "")
        return titles.get(owners.get(record.source), {}).get(ident) or SPECIAL_THREADS.get(ident, "") if isinstance(ident, str) else ""

    return conversation_of


def search_case(
    case: TeamsCase,
    pages: Mapping[str, TablePage],
    matcher: Matcher,
    tables: bool,
    raw: bool,
    bodies: bool,
    log_files: bool,
    other: bool,
    window: tuple[str, str] | None,
    progress: Progress,
    cancel: Cancel,
    blobs: bool = False,
) -> tuple[Rows, bool, list[tuple[str, Any]]]:
    """Search the whole case; give the hits, whether the search stopped at the limit, and what could not be read in full."""
    results: Rows
    by_key: dict[str, Row]
    state: dict[str, bool]
    partial: list[tuple[str, Any]]
    hit: Row
    results, by_key, state, partial = [], {}, {"full": False}, []
    conversation_of = conversation_names(case)

    def add(row: Row) -> bool:
        """Add a hit; give False when the limit is reached."""
        if window and not window[0] <= row["time"] <= window[1]:
            return True
        if len(results) >= RESULT_LIMIT:
            state["full"] = True
            return False
        results.append(row)
        if row["key"]:
            by_key[row["key"]] = row
        return True

    scanned = [scope for scope in pages if ((scope == "raw" and raw) or (scope != "raw" and tables)) and not (window and SPECS[scope][0] is None)]
    for number, scope in enumerate(scanned):
        progress(f"Searching {TITLES.get(scope, scope)}", number, len(scanned))
        page = pages[scope]
        model, rows, cached = page.model, page.model.rows, page.model.searchable
        for index, row in enumerate(rows):
            if index % CHECK_EVERY == 0:
                check_cancel(cancel)
            if matcher.matches_folded((cached.get(index) or model.row_text(row)) if matcher.plain and not matcher.case else matcher.fold(model.row_text(row, False))):
                hit = {"key": f"{scope}:{index}", "scope": scope, "index": index, "type": TITLES.get(scope, scope), **describe(scope, row, page)}
                if scope == "raw":
                    hit["context"] = " · ".join(filter(None, (conversation_of(row), hit["context"])))
                if window and not window[0] <= hit["time"] <= window[1]:
                    continue
                hit.update(match=match_of(page, row, matcher), page=page, row=row)
                if not add(hit):
                    return results, True, partial
    if bodies and "cache_entries" in pages:
        page = pages["cache_entries"]
        candidates = [
            (index, row)
            for index, row in enumerate(page.model.rows)
            if row.get("body") and 0 < row["body_size"] <= SEARCH_BODY_LIMIT and (cache.is_texty(row) or row["content_type"].startswith(("application/gzip", "application/json", "unknown")))
        ]
        for number, (index, row) in enumerate(candidates, 1):
            if number % BODY_CHECK_EVERY == 0:
                check_cancel(cancel)
                progress(f"Searching cached web bodies ({number:,} of {len(candidates):,})", number, len(candidates))
            try:
                text = cache_body(row, SEARCH_BODY_LIMIT)[1].decode("utf-8", "replace")
            except (OSError, ValueError):
                continue
            if not matcher.matches(text):
                continue
            key = f"cache_entries:{index}"
            if key in by_key:
                by_key[key]["match"] += f"  |  Body: {snippet(text, matcher)}"
                continue
            hit = {"key": key, "scope": "cache_entries", "index": index, "type": BODY_TYPE, **describe("cache_entries", row, page)}
            hit.update(match=f"Body: {snippet(text, matcher)}", page=page, row=row)
            if not add(hit):
                return results, True, partial
    if raw and "raw" in pages and not window:
        page = pages["raw"]
        for index, record in enumerate(page.model.rows):
            if index % CHECK_EVERY == 0:
                check_cancel(cancel)
                progress("Searching binary values in raw records", index, len(page.model.rows))
            found = next(((name, result) for name, data in binary_values(record.value) if (result := search_bytes(data, matcher))), None)
            if not found:
                continue
            name, (offsets, excerpts, packing) = found
            said = f"Binary {name} {where_found(offsets, packing)}: {excerpts[0]}"
            key = f"raw:{index}"
            if key in by_key:
                by_key[key]["match"] += f"  |  {said}"
                continue
            hit = {"key": key, "scope": "raw", "index": index, "type": TITLES.get("raw", "raw"), **describe("raw", record, page)}
            hit["context"] = " · ".join(filter(None, (conversation_of(record), hit["context"])))
            hit.update(match=said, page=page, row=record)
            if not add(hit):
                return results, True, partial
    if blobs and "blobs" in pages and not window:
        page = pages["blobs"]
        for index, row in enumerate(page.model.rows):
            check_cancel(cancel)
            if index % BODY_CHECK_EVERY == 0:
                progress(f"Searching blob files ({index + 1:,} of {len(page.model.rows):,})", index, len(page.model.rows))
            try:
                with reading.whole(sources.resolve(row["path"])) as handle:
                    data = handle.read(BINARY_LIMIT)
            except OSError as failure:
                partial.append((f"blob file {row['name']}", [reading.why(failure)]))
                continue
            if row["size"] > BINARY_LIMIT:
                partial.append((f"blob file {row['name']}", [f"only the first {human_size(BINARY_LIMIT)} of {human_size(row['size'])} were searched"]))
            if not (result := search_bytes(data, matcher)):
                continue
            offsets, excerpts, packing = result
            hit = {"key": f"blobs:{index}", "scope": "blobs", "index": index, "type": BLOB_TYPE, **describe("blobs", row, page)}
            pairs = [("Blob file", row["path"]), ("Size", f"{row['size']:,} bytes"), ("Used by", row["used_by"] or "no record references this blob"), ("Found at byte offsets", ", ".join(f"{offset:,}" for offset in offsets) + (f" of the {packing}-unpacked data" if packing else ""))]
            hit.update(match=f"Blob {where_found(offsets, packing)}: {excerpts[0]}", pairs=pairs, excerpts=excerpts, page=page, row=row)
            if not add(hit):
                return results, True, partial
    if log_files:
        files = case.log_files
        for number, item in enumerate(files):
            check_cancel(cancel)
            progress(f"Searching log {item['name']}", number, len(files))
            if not matcher.matches("\n".join(logs.iter_lines(item["path"]))):
                continue
            for line in logs.read_log(item["path"], cancel):
                if matcher.matches(f"{line[-1]} {line[5]}"):
                    message = line[-1].split("\n")[0]
                    hit = {"key": None, "scope": "log_files", "index": number, "type": LOG_TYPE, "time": line[1], "who": "", "item": message[:200], "context": f"{item['name']}, line {line[0]}"}
                    hit.update(match=snippet(line[-1], matcher), state="", profile=item.get("profile", ""), target=line[0], log=(item["name"],) + line, page=pages["log_files"], row=item)
                    if not add(hit):
                        return results, True, partial
    if other and not window:
        search_artifacts(case.artifacts, matcher, lambda hit: add(dict(hit, profile=label_for(case, case.artifacts[hit["index"]].path))), progress, cancel, partial)
    return results, state["full"], partial


class SearchPage(QWidget):
    def __init__(
        self, case: TeamsCase, pages: Mapping[str, TablePage], store: TagStore, start_task: Callable[..., Any], goto: Callable[..., Any], saved: Callable[[], Any] | None = None, parent: QWidget | None = None
    ) -> None:
        """Build the search page: a search box with its options above a table of the results."""
        super().__init__(parent)
        self.case = case
        self.pages = pages
        self.start_task = start_task
        self.goto = goto
        self.saved = saved
        self.matcher = Matcher("")
        self.query: tuple[str, list[str], str] = ("", [], "")
        self.box = QLineEdit()
        self.box.setPlaceholderText("Search the whole case — a word, a phrase, a list of words or a regular expression…")
        self.box.setClearButtonEnabled(True)
        self.mode = QComboBox()
        for key, label in MODES:
            self.mode.addItem(label, key)
        self.mode.setToolTip(MODE_TIP)
        self.go = QPushButton("Search")
        self.go.setDefault(True)
        self.tables = QCheckBox("Parsed tables")
        self.raw = QCheckBox("Raw records")
        self.bodies = QCheckBox("Web cache bodies")
        self.logs = QCheckBox("Log files")
        self.other = QCheckBox("Other artifacts")
        self.other.setToolTip("SQLite databases, JSON and text files, other LevelDBs and the bytes of unparsed files")
        self.blob_files = QCheckBox("Blob files")
        self.blob_files.setToolTip("The bytes of the files IndexedDB keeps beside its records, such as attachments and large values")
        self.places = (self.tables, self.raw, self.bodies, self.logs, self.other, self.blob_files)
        for box in self.places:
            box.setChecked(True)
        self.match_case = QCheckBox("Match case")
        self.dated = QCheckBox("Only items dated")
        self.dated.setToolTip(DATE_TIP)
        first, last = date_span(case)
        self.since, self.until = QDateEdit(first), QDateEdit(last)
        for edit in (self.since, self.until):
            edit.setCalendarPopup(True)
            edit.setDisplayFormat(DATE_FORMAT)
            edit.setEnabled(False)
            self.dated.toggled.connect(edit.setEnabled)
        self.stored = QComboBox()
        self.stored.setMinimumWidth(scaled(STORED_WIDTH))
        self.stored.activated.connect(self._apply_stored)
        save, delete, keywords = QPushButton("Save search…"), QPushButton("Delete"), QPushButton("Keywords from file…")
        keywords.setToolTip("Reads one word or phrase per line (lines starting with # are ignored) and searches for any of them")
        save.clicked.connect(self._save_search)
        delete.clicked.connect(self._delete_search)
        keywords.clicked.connect(self._load_keywords)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setMinimumWidth(1)
        self.summary.hide()
        columns, layout_key = with_source(case.accounts, SEARCH_COLUMNS, "search")
        self.results = TablePage(
            columns,
            detail=self._detail,
            tags=store,
            tag_scope="search",
            key_of=lambda row: row["key"],
            layout_key=layout_key,
        )
        self.results.menu_hooks.append(lambda menu, row: jump.add(menu, row["scope"], row.get("type"), lambda: self._show(row)))
        self.results.table.doubleClicked.connect(lambda index: self._show(self.results.proxy.row_at(index)))
        top = QHBoxLayout()
        top.addWidget(self.box, 1)
        top.addWidget(self.mode)
        top.addWidget(self.go)
        top.addWidget(keywords)
        options = QHBoxLayout()
        for box in (*self.places, self.match_case):
            options.addWidget(box)
        options.addStretch(1)
        extras = QHBoxLayout()
        extras.addWidget(self.dated)
        extras.addWidget(self.since)
        extras.addWidget(QLabel("to"))
        extras.addWidget(self.until)
        extras.addStretch(1)
        for widget in (self.stored, save, delete):
            extras.addWidget(widget)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addLayout(top)
        layout.addLayout(options)
        layout.addLayout(extras)
        layout.addWidget(self.summary)
        layout.addWidget(self.results, 1)
        self.box.returnPressed.connect(self.run)
        self.go.clicked.connect(self.run)
        self.set_colors = self.results.set_colors
        self._fill_stored()
        self._hint(HINT)

    def focus_search(self) -> None:
        """Put the cursor in the search box with its text selected."""
        self.box.setFocus()
        self.box.selectAll()

    def _say(self, text: str, tip: str = "") -> None:
        """Show a line under the search box, with a tooltip."""
        self.summary.setText(text)
        self.summary.setToolTip(tip)
        self.summary.show()

    def _hint(self, text: str) -> None:
        """Show a message where the details of a result go."""
        self.results.view.setHtml(SEARCH_EMPTY_HTML.format(message=esc(text), dim=self.results.colors["dim"]))

    def window(self) -> tuple[str, str] | None:  # type: ignore[override]
        """Give the range of times to search, in UTC, or None when dates are not limited."""
        if not self.dated.isChecked():
            return None
        first, last = sorted((self.since.date(), self.until.date()))
        return zone.to_utc(first.toString(DATE_FORMAT) + DAY_START), zone.to_utc(last.toString(DATE_FORMAT) + DAY_END) + FRACTION_END

    def run(self) -> None:
        """Start the search as a task."""
        try:
            matcher = Matcher(self.box.text(), self.mode.currentData(), self.match_case.isChecked())
        except ValueError as error:
            self._say(str(error))
            return
        if not matcher:
            return
        places = tuple(box.isChecked() for box in self.places)
        if not any(places):
            self._say("Tick at least one place to search.")
            return
        window = self.window()
        self.matcher = matcher
        self.query = (shorten(matcher.label(), AUDIT_TEXT_LIMIT), [box.text().lower() for box in self.places if box.isChecked()], f" dated {self.since.text()} to {self.until.text()} ({zone.suffix()})" if window else "")
        self._say("Searching…")
        started = time.time()
        tables, raw, bodies, log_files, other, blobs = places
        self.start_task(
            "Searching the case",
            lambda progress, cancel: search_case(self.case, self.pages, matcher, tables, raw, bodies, log_files, other, window, progress, cancel, blobs=blobs),
            lambda result: self._done(result, time.time() - started),
        )

    def settings(self) -> dict[str, Any]:
        """Give the search as it is set up now, to save it."""
        return {
            "text": self.box.text(),
            "mode": self.mode.currentData(),
            "case": self.match_case.isChecked(),
            "places": [box.isChecked() for box in self.places],
            "dates": [self.since.date().toString(DATE_FORMAT), self.until.date().toString(DATE_FORMAT)] if self.dated.isChecked() else None,
        }

    def apply(self, settings: Mapping[str, Any]) -> None:
        """Set up the search as a saved one was."""
        self.box.setText(settings.get("text", ""))
        self.mode.setCurrentIndex(max(0, self.mode.findData(settings.get("mode"))))
        self.match_case.setChecked(bool(settings.get("case")))
        saved = settings.get("places") or [True] * len(self.places)
        for box, on in zip(self.places, [*saved, *[False] * (len(self.places) - len(saved))]):
            box.setChecked(bool(on))
        dates = settings.get("dates")
        self.dated.setChecked(bool(dates))
        if dates:
            self.since.setDate(QDate.fromString(dates[0], DATE_FORMAT))
            self.until.setDate(QDate.fromString(dates[1], DATE_FORMAT))

    def _fill_stored(self) -> None:
        """List the saved searches."""
        self.stored.clear()
        self.stored.addItem(STORED_HEADER)
        self.stored.addItems([item["name"] for item in self.case.searches])

    def _changed(self) -> None:
        """List the saved searches again and tell the owner that they changed."""
        self._fill_stored()
        if self.saved:
            self.saved()

    def _apply_stored(self, index: int) -> None:
        """Run the saved search that was chosen."""
        if index > 0:
            self.apply(self.case.searches[index - 1])
            self.run()
        self.stored.setCurrentIndex(0)

    def _save_search(self) -> None:
        """Ask for a name and save the search as it is set up."""
        if not self.box.text().strip():
            self._say("Type something to search for first.")
            return
        name, ok = QInputDialog.getText(self, "Save search", "Name for this search:", text=shorten(self.box.text(), NAME_LIMIT))
        name = " ".join(name.split())
        if not ok or not name:
            return
        item = {"name": name, **self.settings()}
        self.case.searches = [other for other in self.case.searches if other["name"].casefold() != name.casefold()] + [item]
        audit.record("Search saved", f"{name}: {shorten(self.box.text(), AUDIT_TEXT_LIMIT)}")
        self._changed()

    def _delete_search(self) -> None:
        """Delete the chosen saved search."""
        index = self.stored.currentIndex()
        if index < 1:
            QMessageBox.information(self, "Delete search", "Choose a saved search in the list first, then press Delete.")
            return
        gone = self.case.searches.pop(index - 1)
        audit.record("Saved search deleted", gone["name"])
        self._changed()

    def _load_keywords(self) -> None:
        """Ask for a keyword file and set up a search for any of its words."""
        path, _ = QFileDialog.getOpenFileName(self, "Keywords", "", KEYWORD_FILTER)
        if not path:
            return
        path = norm_path(path)
        try:
            with open(path, encoding="utf-8-sig", errors="replace") as handle:
                lines = [line.strip() for line in handle if line.strip() and not line.lstrip().startswith("#")]
        except OSError as error:
            self._say(f"The keyword file could not be read: {error}", str(error))
            return
        self.box.setText(quote_terms(lines[:TERM_LIMIT]))
        self.mode.setCurrentIndex(self.mode.findData(ANY))
        self._say(f"Loaded {min(len(lines), TERM_LIMIT):,} keywords from {path}" + (f" (the first {TERM_LIMIT:,} of {len(lines):,})" if len(lines) > TERM_LIMIT else ""), path)
        audit.record("Keyword list loaded", f"{min(len(lines), TERM_LIMIT):,} keyword(s) from {path}")

    def _done(self, result: tuple[Rows, bool, list[tuple[str, Any]]], seconds: float) -> None:
        """Show the results of a finished search."""
        rows, full, partial = result
        label, places, dates = self.query
        short = f"; not read in full: {audit.keys_text(name for name, _ in partial)}" if partial else ""
        audit.record("Search", f"“{label}” in {', '.join(places)}{dates}: {len(rows):,} result(s){' (stopped at the limit)' if full else ''}{short}")
        self.results.set_rows(rows)
        kinds: dict[str, int] = {}
        for row in rows:
            kinds[row["type"]] = kinds.get(row["type"], 0) + 1
        top = ", ".join(f"{name} {count:,}" for name, count in sorted(kinds.items(), key=lambda item: -item[1])[:4])
        left = f"… and {len(partial) - PARTIAL_LISTED:,} more" if len(partial) > PARTIAL_LISTED else ""
        listed = "\n".join([*(line for name, lines in partial[:PARTIAL_LISTED] for line in (name, *(f"    {text}" for text in lines))), *filter(None, [left])])
        self._say(
            f"{len(rows):,} results in {seconds:.1f} s" + (f" ({top})" if top else "") + (f" — stopped at {RESULT_LIMIT:,}, narrow the search" if full else "") + (PARTIAL_SUMMARY.format(count=len(partial)) if partial else ""),
            f"{PARTIAL_HINT}\n{listed}" if partial else "",
        )
        if not rows:
            self._hint(
                "Nothing found. Check the spelling, or tick more places to search." + (" Only items with a time were searched." if dates else "") + (f" {PARTIAL_HINT} {', '.join(filter(None, [*(name for name, _ in partial[:PARTIAL_LISTED]), left]))}" if partial else "")
            )

    def _detail(self, row: Row, colors: Colors) -> tuple[str, Any]:
        """Build the details of a result, with its matches marked."""
        if row.get("log"):
            result = line_detail(row["log"], colors)
        elif row.get("record"):
            result = record_details(row["record"], colors)
        elif row.get("pairs"):
            result = kv_table(row["pairs"], colors) + "".join(f"<hr><pre>{esc(text)}</pre>" for text in row.get("excerpts", ()))
        elif row.get("excerpts"):
            result = "<h4>Matches</h4>" + "".join(f"<pre>{esc(text)}</pre>" for text in row["excerpts"])
        else:
            result = source_detail(row["page"], row["row"], colors)
        resources: dict[str, Any]
        html, resources = result if isinstance(result, tuple) else (result, {})
        return highlight(html, self.matcher), resources

    def _show(self, row: Row) -> None:
        """Go to the item of a result in its own page."""
        self.goto(row["scope"], row["index"], row.get("target"))
