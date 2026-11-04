import re
import time
from html import unescape

from PyQt6.QtCore import QDate
from PyQt6.QtWidgets import QCheckBox, QComboBox, QDateEdit, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMessageBox, QPushButton, QVBoxLayout, QWidget

from teamsleuth import audit, cache, logs, zone
from teamsleuth.matcher import ANY, MODES, TERM_LIMIT, Matcher, quote_terms
from teamsleuth.derive import TITLES, parse_key
from teamsleuth.gui.artifactsearch import search_artifacts
from teamsleuth.gui.filespage import line_detail
from teamsleuth.gui.models import state_of
from teamsleuth.gui.pages import FILTER_ALL, TablePage
from teamsleuth.gui.tagging import edit_note
from teamsleuth.gui.views import SEARCH_BODY_LIMIT, cache_body
from teamsleuth.idb import check_cancel
from teamsleuth.render import cell, esc, kv_table, note_html, record_details
from teamsleuth.util import norm_path, shorten, tail_path

TEXT_LIMIT = 400
RAW_SOURCE_PARTS = 2
SPECS = {
    "conversations": ("last_message", "last_sender", "title", "kind"),
    "messages": ("time", "from_name", "body", "conversation_title"),
    "people": ("last_seen", None, "name", "email"),
    "calendar": ("start", "organizer", "subject", "origin"),
    "calls": ("start", "caller", lambda r: f"{r.get('direction', '')} {r.get('call_type', '')} call to {r.get('callee', '')} ({r.get('call_state', '')})", "origin"),
    "files": ("time", "who", "name", "conversation"),
    "activity": ("time", "actor", lambda r: " ".join(filter(None, (r.get("category"), r.get("kind"), r.get("subtype")))), "thread"),
    "reactions": ("time", "user", lambda r: f"{r.get('reaction', '')} on {r.get('message_from', '')}: {r.get('message', '')}", "conversation"),
    "markers": ("time", None, "conversation", "source"),
    "events": ("time", None, "message", "kind"),
    "cache_entries": ("time", None, "url", "content_type"),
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
CHECK_EVERY = 4000
BODY_CHECK_EVERY = 25
SNIPPET_BEFORE = 40
SNIPPET_AFTER = 90
MARK_STYLE = "background-color:#ffd54f; color:#000000"
TEXT_RE = re.compile(r">([^<>]+)<")
LOG_TYPE, BODY_TYPE = "Log line", "Web cache body"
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
HINT = "Type a word, a phrase, a list of words or a regular expression above and press Enter. The search covers the parsed tables, raw records, cached web bodies, log files and other artifacts of this case, and ignores upper / lower case unless “Match case” is ticked."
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


def date_span(case):
    days = sorted({row["time"][:10] for row in case.messages if len(row.get("time") or "") >= 10})
    first, last = (QDate.fromString(days[0], DATE_FORMAT), QDate.fromString(days[-1], DATE_FORMAT)) if days else (QDate(), QDate())
    today = QDate.currentDate()
    return (first if first.isValid() else today), (last if last.isValid() else today)


def field(spec, row):
    if spec is None:
        return ""
    value = spec(row) if callable(spec) else row.get(spec, "")
    return " ".join(cell(value).split())[:TEXT_LIMIT]


def describe(scope, source):
    time_spec, who, item, context = SPECS[scope]
    return {
        "time": field(time_spec, source),
        "who": field(who, source),
        "item": field(item, source),
        "context": field(context, source),
        "state": state_of(source) or "",
    }


def source_detail(page, source, colors):
    if page.detail:
        return page.detail(source, colors)
    return kv_table([(column[0], page.model.value(source, number)) for number, column in enumerate(page.columns)], colors)


def with_note(row, colors):
    result = source_detail(row["page"], row["row"], colors)
    html, resources = result if isinstance(result, tuple) else (result, {})
    return note_html(row["note"], colors) + html, resources


class TaggedPage(TablePage):
    def __init__(self, store, sources, goto, parent=None, notes=False):
        note = QLabel()
        super().__init__(
            TAGGED_COLUMNS,
            detail=with_note,
            default_filter=FILTER_ALL,
            actions=[("Show in its own table", lambda row: goto(row["scope"], row["index"])), ("Edit note…", lambda row: edit_note(self, store, row["key"]))],
            multi_actions=[] if notes else [("Remove all tags from the selected items", lambda rows: store.clear_keys([row["key"] for row in rows]))],
            extra_widgets=[note],
            layout_key="notes" if notes else "tagged",
            tags_column=0,
            parent=parent,
        )
        self.note = note
        self.notes = notes
        self.store = store
        self.sources = sources
        self.goto = goto
        self.dirty = True
        self.show_bubbles(store, lambda row: row["tag_names"])
        self.table.doubleClicked.connect(self._open)
        store.changed.connect(self._mark)
        store.filter_changed.connect(self._mark)

    def _open(self, index):
        row = self.proxy.row_at(index)
        self.goto(row["scope"], row["index"])

    def _mark(self):
        self.dirty = True
        if self.isVisible():
            self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        if self.dirty:
            self.refresh()

    def refresh(self):
        self.dirty = False
        rows = collect_tagged(self.store, self.sources, self.store.matches if self.store.selected else None, self.store.notes if self.notes else None)
        self.set_rows(rows)
        chosen = [name for name in self.store.names if name in self.store.selected]
        self.note.setText(f"Tag filter: {'all' if self.store.match_all and len(chosen) > 1 else 'any'} of {', '.join(chosen)}" if chosen else "")
        if not rows:
            self.view.setHtml((NOTES_EMPTY_HTML if self.notes else TAGGED_EMPTY_HTML).format(**self.colors))


def tagged_row(store, key, scope, index, page):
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
        **describe(scope, source),
        "page": page,
        "row": source,
    }


def collect_tagged(store, sources, keep=None, keys=None):
    order = {scope: number for number, scope in enumerate(sources)}
    rows = []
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


def snippet(text, matcher):
    first, last = matcher.first(text)
    start, end = max(0, first - SNIPPET_BEFORE), min(len(text), last + SNIPPET_AFTER)
    return ("…" if start else "") + " ".join(text[start:end].split()) + ("…" if end < len(text) else "")


def match_of(page, row, matcher):
    if page.model.search_hook:
        return f"Record: {snippet(page.model.search_hook(row), matcher)}"
    for number in range(1 if page.tags else 0, len(page.columns)):
        value = cell(page.model.value(row, number))
        if matcher.combined.search(value):
            return f"{page.columns[number][0]}: {snippet(value, matcher)}"
    return snippet(" ".join(cell(page.model.value(row, number)) for number in range(len(page.columns))), matcher)


def highlight(html, matcher):
    if not matcher:
        return html

    def mark(part):
        text, pieces, last = unescape(part.group(1)), [], 0
        for start, end in matcher.spans(text):
            pieces += [esc(text[last:start]), f"<span style='{MARK_STYLE}'>{esc(text[start:end])}</span>"]
            last = end
        return f">{''.join(pieces)}{esc(text[last:])}<" if pieces else part.group(0)

    return TEXT_RE.sub(mark, html)


def search_case(case, pages, matcher, tables, raw, bodies, log_files, other, window, progress, cancel):
    results, by_key, state = [], {}, {"full": False}

    def add(row):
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
            if matcher.matches_folded(model.row_text(row, False) if matcher.case else (cached.get(index) or model.row_text(row))):
                hit = {"key": f"{scope}:{index}", "scope": scope, "index": index, "type": TITLES.get(scope, scope), **describe(scope, row)}
                if window and not window[0] <= hit["time"] <= window[1]:
                    continue
                hit.update(match=match_of(page, row, matcher), page=page, row=row)
                if not add(hit):
                    return results, True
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
            hit = {"key": key, "scope": "cache_entries", "index": index, "type": BODY_TYPE, **describe("cache_entries", row)}
            hit.update(match=f"Body: {snippet(text, matcher)}", page=page, row=row)
            if not add(hit):
                return results, True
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
                    hit.update(match=snippet(line[-1], matcher), state="", target=line[0], log=(item["name"],) + line, page=pages["log_files"], row=item)
                    if not add(hit):
                        return results, True
    if other and not window:
        search_artifacts(case.artifacts, matcher, add, progress, cancel)
    return results, state["full"]


class SearchPage(QWidget):
    def __init__(self, case, pages, store, start_task, goto, saved=None, parent=None):
        super().__init__(parent)
        self.case = case
        self.pages = pages
        self.start_task = start_task
        self.goto = goto
        self.saved = saved
        self.matcher = Matcher("")
        self.query = ("", [], "")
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
        self.places = (self.tables, self.raw, self.bodies, self.logs, self.other)
        for box in self.places:
            box.setChecked(True)
        self.match_case = QCheckBox("Match case")
        self.dated = QCheckBox("Only items dated")
        self.dated.setToolTip(DATE_TIP)
        first, last = date_span(case)
        self.since, self.until = QDateEdit(first), QDateEdit(last)
        for box in (self.since, self.until):
            box.setCalendarPopup(True)
            box.setDisplayFormat(DATE_FORMAT)
            box.setEnabled(False)
            self.dated.toggled.connect(box.setEnabled)
        self.stored = QComboBox()
        self.stored.setMinimumWidth(STORED_WIDTH)
        self.stored.activated.connect(self._apply_stored)
        save, delete, keywords = QPushButton("Save search…"), QPushButton("Delete"), QPushButton("Keywords from file…")
        keywords.setToolTip("Reads one word or phrase per line (lines starting with # are ignored) and searches for any of them")
        save.clicked.connect(self._save_search)
        delete.clicked.connect(self._delete_search)
        keywords.clicked.connect(self._load_keywords)
        self.summary = QLabel()
        self.results = TablePage(
            SEARCH_COLUMNS,
            detail=self._detail,
            default_filter=FILTER_ALL,
            tags=store,
            tag_scope="search",
            key_of=lambda row: row["key"],
            actions=[("Show in its own table", self._show)],
            layout_key="search",
        )
        self.results.table.doubleClicked.connect(lambda index: self._show(self.results.proxy.row_at(index)))
        top = QHBoxLayout()
        top.addWidget(self.box, 1)
        top.addWidget(self.mode)
        top.addWidget(self.go)
        options = QHBoxLayout()
        for box in (*self.places, self.match_case):
            options.addWidget(box)
        options.addStretch(1)
        options.addWidget(self.summary)
        extras = QHBoxLayout()
        extras.addWidget(self.dated)
        extras.addWidget(self.since)
        extras.addWidget(QLabel("to"))
        extras.addWidget(self.until)
        extras.addStretch(1)
        for widget in (keywords, self.stored, save, delete):
            extras.addWidget(widget)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addLayout(top)
        layout.addLayout(options)
        layout.addLayout(extras)
        layout.addWidget(self.results, 1)
        self.box.returnPressed.connect(self.run)
        self.go.clicked.connect(self.run)
        self.set_colors = self.results.set_colors
        self._fill_stored()
        self._hint(HINT)

    def focus_search(self):
        self.box.setFocus()
        self.box.selectAll()

    def _hint(self, text):
        self.results.view.setHtml(SEARCH_EMPTY_HTML.format(message=esc(text), dim=self.results.colors["dim"]))

    def window(self):
        if not self.dated.isChecked():
            return None
        first, last = sorted((self.since.date(), self.until.date()))
        return zone.to_utc(first.toString(DATE_FORMAT) + DAY_START), zone.to_utc(last.toString(DATE_FORMAT) + DAY_END) + FRACTION_END

    def run(self):
        try:
            matcher = Matcher(self.box.text(), self.mode.currentData(), self.match_case.isChecked())
        except ValueError as error:
            self.summary.setText(str(error))
            return
        if not matcher:
            return
        places = tuple(box.isChecked() for box in self.places)
        if not any(places):
            self.summary.setText("Tick at least one place to search.")
            return
        window = self.window()
        self.matcher = matcher
        self.query = (shorten(matcher.label(), AUDIT_TEXT_LIMIT), [box.text().lower() for box in self.places if box.isChecked()], f" dated {self.since.text()} to {self.until.text()} ({zone.suffix()})" if window else "")
        self.summary.setText("Searching…")
        started = time.time()
        args = (self.case, self.pages, matcher, *places, window)
        self.start_task(
            "Searching the case",
            lambda progress, cancel: search_case(*args, progress, cancel),
            lambda result: self._done(result, time.time() - started),
        )

    def settings(self):
        return {
            "text": self.box.text(),
            "mode": self.mode.currentData(),
            "case": self.match_case.isChecked(),
            "places": [box.isChecked() for box in self.places],
            "dates": [self.since.date().toString(DATE_FORMAT), self.until.date().toString(DATE_FORMAT)] if self.dated.isChecked() else None,
        }

    def apply(self, settings):
        self.box.setText(settings.get("text", ""))
        self.mode.setCurrentIndex(max(0, self.mode.findData(settings.get("mode"))))
        self.match_case.setChecked(bool(settings.get("case")))
        for box, on in zip(self.places, settings.get("places") or [True] * len(self.places)):
            box.setChecked(bool(on))
        dates = settings.get("dates")
        self.dated.setChecked(bool(dates))
        if dates:
            self.since.setDate(QDate.fromString(dates[0], DATE_FORMAT))
            self.until.setDate(QDate.fromString(dates[1], DATE_FORMAT))

    def _fill_stored(self):
        self.stored.clear()
        self.stored.addItem(STORED_HEADER)
        self.stored.addItems([item["name"] for item in self.case.searches])

    def _changed(self):
        self._fill_stored()
        if self.saved:
            self.saved()

    def _apply_stored(self, index):
        if index > 0:
            self.apply(self.case.searches[index - 1])
            self.run()
        self.stored.setCurrentIndex(0)

    def _save_search(self):
        if not self.box.text().strip():
            self.summary.setText("Type something to search for first.")
            return
        name, ok = QInputDialog.getText(self, "Save search", "Name for this search:", text=shorten(self.box.text(), NAME_LIMIT))
        name = " ".join(name.split())
        if not ok or not name:
            return
        item = {"name": name, **self.settings()}
        self.case.searches = [other for other in self.case.searches if other["name"].casefold() != name.casefold()] + [item]
        audit.record("Search saved", f"{name}: {shorten(self.box.text(), AUDIT_TEXT_LIMIT)}")
        self._changed()

    def _delete_search(self):
        index = self.stored.currentIndex()
        if index < 1:
            QMessageBox.information(self, "Delete search", "Choose a saved search in the list first, then press Delete.")
            return
        gone = self.case.searches.pop(index - 1)
        audit.record("Saved search deleted", gone["name"])
        self._changed()

    def _load_keywords(self):
        path, _ = QFileDialog.getOpenFileName(self, "Keywords", "", KEYWORD_FILTER)
        if not path:
            return
        path = norm_path(path)
        try:
            with open(path, encoding="utf-8-sig", errors="replace") as handle:
                lines = [line.strip() for line in handle if line.strip() and not line.lstrip().startswith("#")]
        except OSError as error:
            self.summary.setText(f"The keyword file could not be read: {error}")
            return
        self.box.setText(quote_terms(lines[:TERM_LIMIT]))
        self.mode.setCurrentIndex(self.mode.findData(ANY))
        self.summary.setText(f"Loaded {min(len(lines), TERM_LIMIT):,} keywords from {path}" + (f" (the first {TERM_LIMIT:,} of {len(lines):,})" if len(lines) > TERM_LIMIT else ""))
        audit.record("Keyword list loaded", f"{min(len(lines), TERM_LIMIT):,} keyword(s) from {path}")

    def _done(self, result, seconds):
        rows, full = result
        label, places, dates = self.query
        audit.record("Search", f"“{label}” in {', '.join(places)}{dates}: {len(rows):,} result(s){' (stopped at the limit)' if full else ''}")
        self.results.set_rows(rows)
        kinds = {}
        for row in rows:
            kinds[row["type"]] = kinds.get(row["type"], 0) + 1
        top = ", ".join(f"{name} {count:,}" for name, count in sorted(kinds.items(), key=lambda item: -item[1])[:4])
        self.summary.setText(f"{len(rows):,} results in {seconds:.1f} s" + (f" ({top})" if top else "") + (f" — stopped at {RESULT_LIMIT:,}, narrow the search" if full else ""))
        if not rows:
            self._hint("Nothing found. Check the spelling, or tick more places to search." + (" Only items with a time were searched." if dates else ""))

    def _detail(self, row, colors):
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
        html, resources = result if isinstance(result, tuple) else (result, {})
        return highlight(html, self.matcher), resources

    def _show(self, row):
        self.goto(row["scope"], row["index"], row.get("target"))
