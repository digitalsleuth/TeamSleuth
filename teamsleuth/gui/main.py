import json
import os
import shutil
import sqlite3
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

from PyQt6.QtCore import QMargins, QSize, Qt, QUrl
from PyQt6.QtGui import QAction, QActionGroup, QDesktopServices, QIcon, QKeySequence, QPalette, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QStyledItemDelegate,
    QTextBrowser,
    QWidget,
)

from teamsleuth import __appname__, __assets__, __version__, audit, casefile, compare, derive, log, sources, verify, zone
from teamsleuth import columns as cols
from teamsleuth.export import export_case
from teamsleuth.gui import report as reports
from teamsleuth.gui import views
from teamsleuth.gui.comparepage import ComparisonPage
from teamsleuth.gui.dialogs import AuditDialog, CaseDialog, DeriveDialog, EmbedDialog, LogDialog, ReportDialog, VerifyDialog
from teamsleuth.gui.filespage import FilesPage, LogsPage
from teamsleuth.gui.modernstyle import ModernStyle
from teamsleuth.gui.pages import TablePage, colors_from_palette
from teamsleuth.gui.results import SearchPage, TaggedPage, collect_tagged
from teamsleuth.gui.startpage import LoadingPage, StartPage
from teamsleuth.gui.tagging import ManageDialog, StickyMenu, TagStore, new_tag, swatch
from teamsleuth.gui.workers import CANCELLED, LoadWorker, TaskWorker
from teamsleuth.render import row_details
from teamsleuth.schema import schema_warnings
from teamsleuth.scheme import (
    available_schemes,
    build_palette,
    save_scheme_name,
    saved_scheme,
    settings,
)
from teamsleuth.util import human_size, norm_path, sweep_temp, tail_path

LAST_FOLDER_KEY = "paths/last_folder"
LAST_CASE_DIR_KEY = "paths/last_case_dir"
ZONE_KEY = "display/time_zone"
PARALLEL_KEY = "parse/parallel"
RECENT_KEY = "paths/recent_cases"
RECENT_LIMIT = 10
CASE_SUFFIXES = (casefile.EXTENSION, ".teamscase")
CASE_FILTER = f"Teams case (*{casefile.EXTENSION});;All files (*)"
REPORT_FILTERS = {"html": "HTML page (*.html);;All files (*)", "pdf": "PDF document (*.pdf);;All files (*)"}
REPORT_TITLE = reports.TITLE
LABEL_PARTS = 3
INVENTORY_COLUMNS = [
    ("Type", "label", 150),
    ("Path (relative to the selected folder)", "rel", 560),
    ("Size", "size_text", 80),
    ("Note", "note", 220),
    ("SHA-256", "sha256", 480),
]
START_SIZE = (680, 440)
FULL_SIZE = (1500, 900)
NAV_WIDTH = 210
NAV_STYLE = (
    "QListWidget { border: none; border-right: 1px solid palette(mid); outline: 0; padding: 6px 0; }"
    "QListWidget::item { padding: 5px 12px; margin: 1px 8px; border-radius: 6px; }"
    "QListWidget::item:selected { background: palette(highlight); color: SELECTED_TEXT; }"
    "QListWidget::item:hover:!selected:enabled { background: palette(midlight); }"
    "QListWidget::item:disabled { color: palette(mid); }"
)
DARK_HIGHLIGHT_BELOW = 0.6
ITEM_INSET = QMargins(8, 1, 8, 1)
HEADER_PADDING = "0 8px"
SUB_ITEM_INDENT = 14
HEADER_HEIGHT = 30
ABOUT_ICON_SIZE = 96
STATUS_INDENT = 10
DERIVED = {
    derive.DELETE: ("Save the sanitized case", " (sanitized)", "Removed"),
    derive.EXPORT: ("Save the tagged items as a new case", " (tagged items)", "Exported only"),
}
NAV = (
    ("", ("start", "overview", "search")),
    ("Communication", ("conversations", "messages", "people", "calendar", "calls")),
    ("Evidence", ("files", "activity", "reactions", "markers", "events", "timeline")),
    ("Source data", ("cache_entries", "raw", "blobs", "logs", "other", "inventory")),
    ("Tags", ("tagged", "notes")),
    ("Compare", ("comparison",)),
)
TAG_ENTRIES = {"log_files": "logs"}
NAV_TITLES = {
    "start": "Start",
    "overview": "Overview",
    "raw": "Raw records",
    "blobs": "Blobs",
    "logs": "Logs",
    "other": "Other artifacts",
    "inventory": "Inventory",
    "tagged": "Tagged items",
    "notes": "Notes",
    "comparison": "Differences",
    "search": "Search",
    **{attribute: title for attribute, title, _ in cols.TABLES},
}


class NavDelegate(QStyledItemDelegate):
    def updateEditorGeometry(self, editor, option, index):
        editor.setGeometry(option.rect.marginsRemoved(ITEM_INSET))


class MainWindow(QMainWindow):
    def __init__(self, target=None):
        super().__init__()
        self.setWindowTitle(__appname__)
        self.resize(*START_SIZE)
        self.setAcceptDrops(True)
        self.case = None
        self.case_path = ""
        self.pending = None
        self.worker = None
        self.problem_open = False
        self.started = 0.0
        self.scoped = {}
        zone.load(settings().value(ZONE_KEY, "", type=str))
        self.pages = []
        self.entries = {}
        self.groups = {}
        self.collapsed = set()
        self.tags = TagStore(self)
        self.tags_dirty = False
        self.searches_dirty = False
        self.tags_warned = False
        self.start = StartPage(self.new_case, self.choose_case, self.choose_folder)
        self.nav = QListWidget()
        self.nav.setFixedWidth(NAV_WIDTH)
        self.nav.setItemDelegate(NavDelegate(self.nav))
        self.nav.setIconSize(QSize(SUB_ITEM_INDENT, 1))
        blank = QPixmap(SUB_ITEM_INDENT, 1)
        blank.fill(Qt.GlobalColor.transparent)
        self.indent = QIcon(blank)
        self.nav.setStyleSheet(self._nav_style())
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.nav.currentItemChanged.connect(self._navigate)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.start)
        self.loading = LoadingPage(self._cancel)
        self.stack.addWidget(self.loading)
        shell = QWidget()
        layout = QHBoxLayout(shell)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.nav)
        layout.addWidget(self.stack, 1)
        self.setCentralWidget(shell)
        self.status = QLabel("Ready")
        self.status.setContentsMargins(STATUS_INDENT, 0, 0, 0)
        self.zone_note = QLabel()
        self.tag_note = QLabel()
        self.progress = QProgressBar()
        self.progress.setMaximumWidth(260)
        self.progress.setVisible(False)
        self.cancel = QPushButton("Cancel")
        self.cancel.setVisible(False)
        self.cancel.clicked.connect(self._cancel)
        self.statusBar().addWidget(self.status, 1)
        self.statusBar().addPermanentWidget(self.tag_note)
        self.statusBar().addPermanentWidget(self.zone_note)
        self.statusBar().addPermanentWidget(self.progress)
        self.statusBar().addPermanentWidget(self.cancel)
        self._menus()
        self.tags.changed.connect(self._tags_changed)
        self.tags.filter_changed.connect(self._tag_filter_changed)
        self.start.set_colors(self.colors())
        self.loading.set_colors(self.colors())
        self._reset()
        if target:
            self.open_path(target)

    def _menus(self):
        file_menu = self.menuBar().addMenu("&File")
        self.new_action = QAction("&New case…", self)
        self.new_action.setShortcut(QKeySequence.StandardKey.New)
        self.new_action.triggered.connect(self.new_case)
        self.open_case_action = QAction("Open &case…", self)
        self.open_case_action.setShortcut(QKeySequence("Ctrl+Shift+O"))
        self.open_case_action.triggered.connect(self.choose_case)
        self.open_action = QAction("&Open Teams data folder…", self)
        self.open_action.setShortcut(QKeySequence.StandardKey.Open)
        self.open_action.triggered.connect(self.choose_folder)
        self.save_action = QAction("&Save case as…", self)
        self.save_action.setShortcut(QKeySequence.StandardKey.Save)
        self.save_action.triggered.connect(self.save_case_as)
        self.details_action = QAction("Case &details…", self)
        self.details_action.triggered.connect(self.edit_details)
        self.verify_action = QAction("&Verify case…", self)
        self.verify_action.setToolTip("Check that the case file, its parsed contents, its embedded source files and its audit trail are intact")
        self.verify_action.triggered.connect(self.verify_case)
        self.export_action = QAction("&Export all tables…", self)
        self.export_action.triggered.connect(self.export_all)
        self.compare_action = QAction("&Compare with another case…", self)
        self.compare_action.setToolTip("Shows what was added, removed or changed between an earlier case (the baseline) and this one")
        self.compare_action.triggered.connect(self.compare_case)
        self.parallel_action = QAction("Parse large sources in s&everal processes", self, checkable=True)
        self.parallel_action.setChecked(settings().value(PARALLEL_KEY, True, type=bool))
        self.parallel_action.setToolTip("Reads the big IndexedDB folders at the same time on separate processor cores. Faster on a multi-core computer; uses more memory while parsing.")
        self.parallel_action.toggled.connect(lambda on: settings().setValue(PARALLEL_KEY, on))
        quit_action = QAction("&Quit", self)
        quit_action.setShortcut(QKeySequence.StandardKey.Quit)
        quit_action.triggered.connect(self.close)
        self.recent_menu = QMenu("Open &recent", self)
        self.recent_menu.aboutToShow.connect(self._fill_recent)
        self.loaders = (self.new_action, self.open_case_action, self.recent_menu.menuAction(), self.open_action)
        self.case_actions = (self.save_action, self.details_action, self.verify_action, self.export_action, self.compare_action)
        for action in (*self.loaders, None, self.save_action, self.details_action, self.verify_action, None, self.export_action, self.compare_action):
            file_menu.addSeparator() if action is None else file_menu.addAction(action)
        file_menu.addSeparator()
        file_menu.addAction(self.parallel_action)
        file_menu.addSeparator()
        file_menu.addAction(quit_action)
        view_menu = self.menuBar().addMenu("&View")
        self.sources_action = QAction("&Source tree in Raw records", self, checkable=True)
        self.sources_action.setChecked(settings().value(views.SOURCES_KEY, True, type=bool))
        self.sources_action.setToolTip("Show or hide the source / database / store tree next to the raw records")
        self.sources_action.toggled.connect(self._sources_toggled)
        self.case_actions += (self.sources_action,)
        view_menu.addAction(self.sources_action)
        self.search_action = QAction("&Search the case…", self)
        self.search_action.setShortcut(QKeySequence("Ctrl+Shift+F"))
        self.search_action.triggered.connect(self._open_search)
        self.case_actions += (self.search_action,)
        view_menu.insertAction(self.sources_action, self.search_action)
        self.audit_action = QAction("&Audit trail…", self)
        self.audit_action.setToolTip("Who did what to this case: tagging, searches, exports and more")
        self.audit_action.triggered.connect(lambda: AuditDialog(self).exec())
        self.case_actions += (self.audit_action,)
        view_menu.addAction(self.audit_action)
        zone_menu = view_menu.addMenu("&Time zone")
        zone_group = QActionGroup(self)
        self.zone_actions = {}
        for mode, text in ((zone.UTC, "&UTC"), (zone.LOCAL, "This computer's &local time"), (zone.FIXED, "Another &offset…")):
            action = QAction(text, self, checkable=True)
            action.triggered.connect(lambda _=False, mode=mode: self._choose_zone(mode))
            zone_group.addAction(action)
            zone_menu.addAction(action)
            self.zone_actions[mode] = action
        self._sync_zone()
        self.tags_menu = StickyMenu("&Tags", self)
        self.tags_menu.aboutToShow.connect(self._fill_tags_menu)
        self.menuBar().addMenu(self.tags_menu)
        self.tags_menu.menuAction().setVisible(False)
        theme_menu = self.menuBar().addMenu("&Theme")
        group = QActionGroup(self)
        current = saved_scheme()
        for name, scheme in available_schemes().items():
            action = QAction(name, self, checkable=True)
            action.setChecked(scheme == current)
            action.triggered.connect(lambda _=False, name=name: self.set_scheme(name))
            group.addAction(action)
            theme_menu.addAction(action)
        help_menu = self.menuBar().addMenu("&Help")
        view_log = QAction("&View log…", self)
        view_log.triggered.connect(self.show_log)
        about = QAction("&About", self)
        about.triggered.connect(self._about)
        help_menu.addAction(view_log)
        help_menu.addAction(about)

    def show_log(self):
        LogDialog(self).exec()

    def show_problem(self, headline, details):
        location = log.path()
        box = QMessageBox(QMessageBox.Icon.Critical, "Error", headline, parent=self)
        box.setInformativeText(
            f"The details were saved to the log file next to the case:\n{location}"
            if location
            else "The details were written to the log. It is saved next to the case file as soon as there is one (File → Save case as…); until then, use Help → View log… to read or copy it."
        )
        box.setDetailedText(details)
        view = box.addButton("View log", QMessageBox.ButtonRole.ActionRole)
        folder = box.addButton("Show log folder", QMessageBox.ButtonRole.ActionRole) if location else None
        box.addButton(QMessageBox.StandardButton.Close)
        self.problem_open = True
        box.exec()
        self.problem_open = False
        if box.clickedButton() is view:
            self.show_log()
        elif folder is not None and box.clickedButton() is folder:
            views.open_folder(location)

    def _sync_zone(self):
        self.zone_actions[zone.state["mode"]].setChecked(True)
        self.zone_note.setText(f"Times: {zone.suffix()}   ")
        self.zone_note.setToolTip(f"All times are shown in {zone.name()}. Change it under View → Time zone.")

    def _choose_zone(self, mode):
        if mode == zone.FIXED:
            labels = [zone.offset_text(minutes) for minutes in zone.OFFSETS]
            current = zone.offset_text(zone.state["minutes"]) if zone.state["mode"] == zone.FIXED else zone.offset_text(0)
            label, accepted = QInputDialog.getItem(self, "Time zone", "Show all times as:", labels, labels.index(current), False)
            if not accepted:
                self._sync_zone()
                return
            zone.set_zone(zone.FIXED, zone.OFFSETS[labels.index(label)])
        else:
            zone.set_zone(mode)
        settings().setValue(ZONE_KEY, zone.dump())
        self._zone_changed()

    def _zone_changed(self):
        self._sync_zone()
        log.info("Times are now shown in %s", zone.name())
        if self.case:
            audit.record("Time zone changed", f"Times are now shown in {zone.name()}")
        for page in self.findChildren(TablePage):
            page.refresh_display()
        if self.case and "overview" in self.entries:
            self.overview.setHtml(views.overview_html(self.case, self.colors()))

    def _sources_toggled(self, shown):
        settings().setValue(views.SOURCES_KEY, shown)
        raw = self.entries.get("raw")
        if raw:
            raw[1].set_sources_shown(shown)

    def _fill_tags_menu(self):
        menu = self.tags_menu
        menu.clear()
        for name in self.tags.names:
            action = menu.addAction(f"{name.replace('&', '&&')}  ({self.tags.count(name):,})")
            action.setCheckable(True)
            action.setChecked(name in self.tags.selected)
            if self.tags.color(name):
                action.setIcon(swatch(self.tags.color(name)))
            action.triggered.connect(lambda on, name=name: self.tags.select(name, on))
        menu.addSeparator()
        match = menu.addAction("Items must have all the selected tags")
        match.setCheckable(True)
        match.setChecked(self.tags.match_all)
        match.triggered.connect(self.tags.set_match_all)
        show_all = menu.addAction("Show all items")
        show_all.setEnabled(bool(self.tags.selected))
        show_all.triggered.connect(self.tags.select_none)
        menu.addSeparator()
        menu.addAction("New tag…").triggered.connect(lambda: new_tag(self, self.tags))
        menu.addAction("Manage tags…").triggered.connect(lambda: ManageDialog(self, self.tags).exec())
        menu.addSeparator()
        for text, mode in (("Delete tagged items…", derive.DELETE), ("Export tagged items to a new case…", derive.EXPORT)):
            action = menu.addAction(text)
            action.setEnabled(bool(self.case) and not self.worker)
            action.triggered.connect(lambda _=False, mode=mode: self._derive(mode))
        report = menu.addAction("Create a report of tagged items…")
        report.setEnabled(bool(self.case) and not self.worker)
        report.triggered.connect(self._report)

    def _report(self):
        if not self.case or self.worker or not self.tags.names:
            return
        dialog = ReportDialog(self, self.tags)
        if not dialog.exec():
            return
        names, kind = set(dialog.names()), dialog.kind()
        stem = f"{(self.case.meta or {}).get('name') or Path(self.case.root).name} tagged items"
        folder = Path(self.case_path).parent if self.case_path else Path(settings().value(LAST_CASE_DIR_KEY, "", type=str) or ".")
        path, _ = QFileDialog.getSaveFileName(self, "Save the report", str(folder / f"{stem}.{kind}"), REPORT_FILTERS[kind])
        if not path:
            return
        path = norm_path(path)
        rows = collect_tagged(self.tags, self.scoped, lambda key: bool(names & self.tags.items[key]))
        case, store, case_path, details, hashes = self.case, self.tags, self.case_path, dialog.details.isChecked(), dialog.hashes.isChecked()
        self.run_task(
            "Building the report",
            lambda progress, cancel: reports.prepare(case, store, rows, details, hashes, case_path, progress, cancel),
            lambda html: self._report_built(html, path, kind, len(rows), sorted(names)),
        )

    def _report_built(self, html, path, kind, count, names):
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            views.write_pdf(path, REPORT_TITLE, html) if kind == "pdf" else Path(path).write_text(html, encoding="utf-8", newline="\n")
        except OSError as error:
            log.exception("The report could not be saved to %s", path)
            QMessageBox.warning(self, "Report", f"The report could not be saved:\n{error}")
            return
        finally:
            QApplication.restoreOverrideCursor()
        log.info("Saved a report of %s tagged items to %s", f"{count:,}", path)
        audit.record("Report saved", f"{count:,} item(s) tagged {', '.join(names)} as {kind.upper()} to {path}")
        box = QMessageBox(QMessageBox.Icon.Information, "Report saved", f"The report of {count:,} tagged {'item' if count == 1 else 'items'} was saved to:\n\n{path}", QMessageBox.StandardButton.Close, self)
        box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        open_it = box.addButton("Open the report", QMessageBox.ButtonRole.AcceptRole)
        show = box.addButton("Show in folder", QMessageBox.ButtonRole.ActionRole)
        box.exec()
        if box.clickedButton() is open_it:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))
        elif box.clickedButton() is show:
            views.open_folder(path)

    def _derive(self, mode):
        if not self.case or self.worker or not self.tags.names:
            return
        dialog = DeriveDialog(self, self.tags, self.case, mode)
        if not dialog.exec():
            return
        chosen, names, tag_data, sizes = dialog.plan, dialog.names(), self.tags.to_data(), dialog.sizes
        title, suffix, verb = DERIVED[mode]
        old = self.case.meta or {}
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        note = f"{verb} items tagged {', '.join(names)} ({'all' if dialog.match_all() else 'any'}) from the case “{old.get('name') or self.case.root}” on {stamp}: {derive.describe(chosen, sizes)}."
        meta = {**old, "name": f"{old.get('name') or Path(self.case.root).name}{suffix}", "notes": f"{old.get('notes', '')}\n\n{note}".strip()}
        ask = CaseDialog(self, title, meta, ask_file=True, directory=settings().value(LAST_CASE_DIR_KEY, "", type=str))
        ask._suggest(meta["name"])
        if not ask.exec():
            return
        meta, _, path = ask.values()
        if path == self.case_path:
            QMessageBox.warning(self, title, "Choose a different file: the new case cannot replace the case that is open.")
            return
        self._remember_case(path)
        case = self.case
        self.run_task(
            f"Building {Path(path).name}",
            lambda progress, cancel: build_derived(case, chosen, tag_data, path, meta, progress, cancel),
            lambda _: self._derived_saved(path, derive.describe(chosen, sizes), mode),
        )

    def _derived_saved(self, path, summary, mode):
        what = "removed" if mode == derive.DELETE else "exported"
        log.info("Created the new case %s from the open case; items %s: %s", path, what, summary)
        audit.record("Sanitized case created" if mode == derive.DELETE else "Tagged items exported to a new case", f"{path}; items {what}: {summary}")
        try:
            audit.append(path, [audit.entry("Case created", f"from {self.case_path or self.case.root}; items {what}: {summary}")])
        except (sqlite3.Error, OSError) as failure:
            log.warning("The audit trail of %s could not be started: %s", path, failure)
        box = QMessageBox(
            QMessageBox.Icon.Information,
            "Case saved",
            f"The new case was saved to:\n\n{path}\n\nItems {what}: {summary}.\n\nThe case that is open was not changed.",
            QMessageBox.StandardButton.Close,
            self,
        )
        box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        show = box.addButton("Show in folder", QMessageBox.ButtonRole.ActionRole)
        open_it = box.addButton("Open the new case", QMessageBox.ButtonRole.AcceptRole)
        box.exec()
        if box.clickedButton() is show:
            views.open_folder(path)
        elif box.clickedButton() is open_it:
            self.open_case(path)

    def _tags_changed(self):
        self.tags_menu.menuAction().setVisible(bool(self.tags.names))
        self._tagged_title()
        self._write_tags()

    def _tagged_title(self):
        for key, count in (("tagged", len(self.tags.items)), ("notes", len(self.tags.notes))):
            entry = self.entries.get(key)
            if not entry:
                continue
            title = f"{NAV_TITLES[key]} ({count:,})"
            self.entries[key] = (title, entry[1])
            for row in range(self.nav.count()):
                if self.nav.item(row).data(Qt.ItemDataRole.UserRole) is entry[1]:
                    self.nav.item(row).setText(title)

    def _goto(self, scope, index, target=None):
        entry = self.entries.get(TAG_ENTRIES.get(scope, scope))
        if entry:
            self._select(entry[1])
            entry[1].reveal(index)
            if target is not None:
                entry[1].reveal_target(target)

    def _open_search(self):
        entry = self.entries.get("search")
        if entry and not self.worker:
            self._select(entry[1])
            entry[1].focus_search()

    def _tag_filter_changed(self):
        selected = [name for name in self.tags.names if name in self.tags.selected]
        mode = "all of" if self.tags.match_all and len(selected) > 1 else "any of"
        self.tag_note.setText(f"Tag filter: {mode} {', '.join(selected)}   " if selected else "")

    def _write_tags(self):
        if not self.case_path:
            return
        if self.worker:
            self.tags_dirty = True
            return
        self.tags_dirty = False
        try:
            casefile.write_tags(self.case_path, self.tags.to_data())
        except (OSError, sqlite3.Error) as error:
            log.warning("Could not save the tags to %s: %s", self.case_path, error)
            self.status.setText(f"Could not save the tags to the case file: {error}")
            if not self.tags_warned:
                self.tags_warned = True
                QMessageBox.warning(self, "Tags", f"The tags could not be saved to the case file:\n{error}\n\nThey stay in memory until the case is closed.")

    def _searches_changed(self):
        if not self.case_path:
            return
        if self.worker:
            self.searches_dirty = True
            return
        self.searches_dirty = False
        try:
            casefile.write_searches(self.case_path, self.case.searches)
        except (OSError, sqlite3.Error) as error:
            log.warning("Could not save the saved searches to %s: %s", self.case_path, error)
            self.status.setText(f"Could not save the saved searches to the case file: {error}")

    def _about(self):
        box = QMessageBox(self)
        box.setWindowTitle("About")
        box.setText(
            f"<b>{__appname__}</b><br>Parses Microsoft Teams (new Teams / WebView2) artifacts using "
            "Google's dfindexeddb.<br><br>Source files are never modified; SQLite databases are "
            "opened from temporary copies."
        )
        ratio = self.devicePixelRatioF()
        logo = QPixmap(str(__assets__ / "logo.png")).scaled(
            round(ABOUT_ICON_SIZE * ratio), round(ABOUT_ICON_SIZE * ratio), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        logo.setDevicePixelRatio(ratio)
        box.setIconPixmap(logo)
        box.exec()

    def _release(self):
        for widget in self.pages:
            if hasattr(widget, "release"):
                widget.release()
        self.nav.blockSignals(True)
        self.nav.clear()
        self.nav.blockSignals(False)
        for widget in self.pages:
            self.stack.removeWidget(widget)
            widget.deleteLater()
        self.pages = []

    def _reset(self):
        self._release()
        sources.detach()
        log.detach()
        audit.detach()
        self.scoped = {}
        self.case = None
        self.case_path = ""
        self.pending = None
        self.tags_warned = False
        self.tags.reset()
        self.entries = {"start": (NAV_TITLES["start"], self.start)}
        self._build_nav()
        self.stack.setCurrentWidget(self.start)
        self.nav.setVisible(False)
        for action in self.case_actions:
            action.setEnabled(False)
        self.setWindowTitle(__appname__)

    def _build_nav(self):
        self.nav.blockSignals(True)
        self.nav.clear()
        self.groups = {}
        for heading, keys in NAV:
            present = [key for key in keys if key in self.entries]
            members = []
            if heading and present:
                button = QPushButton()
                button.setFlat(True)
                button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.clicked.connect(lambda _=False, heading=heading: self._toggle(heading))
                item = QListWidgetItem()
                item.setFlags(Qt.ItemFlag.NoItemFlags)
                item.setSizeHint(QSize(NAV_WIDTH, HEADER_HEIGHT))
                self.nav.addItem(item)
                self.nav.setItemWidget(item, button)
                self.groups[heading] = (button, members)
            for key in present:
                title, widget = self.entries[key]
                item = QListWidgetItem(title)
                item.setData(Qt.ItemDataRole.UserRole, widget)
                item.setData(Qt.ItemDataRole.UserRole + 1, heading)
                if heading:
                    item.setIcon(self.indent)
                    members.append(item)
                self.nav.addItem(item)
            if heading and present:
                self._refresh_group(heading)
        self.nav.blockSignals(False)
        self._style_headers(self.colors())

    def _refresh_group(self, heading):
        button, members = self.groups[heading]
        collapsed = heading in self.collapsed
        button.setText(f"{'▸' if collapsed else '▾'}  {heading}")
        for item in members:
            item.setHidden(collapsed)

    def _toggle(self, heading):
        self.collapsed ^= {heading}
        self._refresh_group(heading)

    def _nav_style(self):
        color = QApplication.palette().color(QPalette.ColorGroup.Active, QPalette.ColorRole.Highlight)
        brightness = 0.299 * color.redF() + 0.587 * color.greenF() + 0.114 * color.blueF()
        return NAV_STYLE.replace("SELECTED_TEXT", "#ffffff" if brightness < DARK_HIGHLIGHT_BELOW else "#000000")

    def _style_headers(self, colors):
        for button, _members in self.groups.values():
            button.setStyleSheet(
                f"QPushButton {{ text-align: left; border: none; border-radius: 6px; margin: 2px 0; "
                f"padding: {HEADER_PADDING}; background: {colors['header']}; color: {colors['text']}; font-weight: bold; }}"
                f"QPushButton:hover {{ background: {colors['header_hover']}; }}"
            )

    def _navigate(self, item, previous=None):
        for entry, bold in ((previous, False), (item, True)):
            if entry:
                font = entry.font()
                font.setBold(bold)
                entry.setFont(font)
        widget = item.data(Qt.ItemDataRole.UserRole) if item else None
        if widget is not None:
            self.stack.setCurrentWidget(widget)

    def _select(self, widget):
        for row in range(self.nav.count()):
            item = self.nav.item(row)
            if item.data(Qt.ItemDataRole.UserRole) is widget:
                heading = item.data(Qt.ItemDataRole.UserRole + 1)
                if heading in self.collapsed:
                    self.collapsed.discard(heading)
                    self._refresh_group(heading)
                self.nav.setCurrentRow(row)
                return

    def _grow(self):
        area = self.screen().availableGeometry()
        width, height = min(FULL_SIZE[0], area.width()), min(FULL_SIZE[1], area.height())
        if self.isMaximized() or (self.width() >= width and self.height() >= height):
            return
        self._resize_centered(max(self.width(), width), max(self.height(), height))

    def _compact(self):
        if not self.isMaximized():
            self._resize_centered(*START_SIZE)

    def _resize_centered(self, width, height):
        area = self.screen().availableGeometry()
        extra = self.frameGeometry().size() - self.size()
        self.resize(width, height)
        self.move(
            area.left() + max(0, area.width() - width - extra.width()) // 2,
            area.top() + max(0, area.height() - height - extra.height()) // 2,
        )

    def colors(self):
        return colors_from_palette(QApplication.palette())

    def set_scheme(self, name):
        save_scheme_name(name)
        QApplication.instance().setPalette(build_palette(available_schemes()[name]))
        colors = self.colors()
        self.nav.setStyleSheet(self._nav_style())
        self.start.set_colors(colors)
        self.loading.set_colors(colors)
        self._style_headers(colors)
        for page in self.pages:
            if hasattr(page, "set_colors"):
                page.set_colors(colors)
        if self.case and self.pages:
            self.overview.setHtml(views.overview_html(self.case, colors))

    @staticmethod
    def _droppable(url):
        path = Path(url.toLocalFile())
        return path.is_dir() or (path.is_file() and path.suffix.lower() in CASE_SUFFIXES)

    def dragEnterEvent(self, event):
        if any(self._droppable(url) for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        for url in event.mimeData().urls():
            if self._droppable(url):
                self.open_path(url.toLocalFile())
                return

    def choose_folder(self):
        start = settings().value(LAST_FOLDER_KEY, "", type=str)
        folder = QFileDialog.getExistingDirectory(self, "Select the extracted Teams data folder", start)
        if folder:
            self.open_folder(folder)

    def new_case(self):
        if self.worker:
            return
        store = settings()
        dialog = CaseDialog(
            self,
            "New case",
            ask_folder=True,
            ask_file=True,
            folder=store.value(LAST_FOLDER_KEY, "", type=str),
            directory=store.value(LAST_CASE_DIR_KEY, "", type=str),
        )
        if dialog.exec():
            meta, folder, file = dialog.values()
            self.open_folder(folder, (meta, file), dialog.extra_folders())

    def choose_case(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open case", settings().value(LAST_CASE_DIR_KEY, "", type=str), CASE_FILTER)
        if path:
            self.open_case(path)

    def _recent(self):
        try:
            paths = json.loads(settings().value(RECENT_KEY, "[]", type=str))
        except ValueError:
            return []
        return [path for path in paths if isinstance(path, str)] if isinstance(paths, list) else []

    def _remember_case(self, path):
        store = settings()
        store.setValue(LAST_CASE_DIR_KEY, str(Path(path).parent))
        recent = [path] + [item for item in self._recent() if os.path.normcase(item) != os.path.normcase(path)]
        store.setValue(RECENT_KEY, json.dumps(recent[:RECENT_LIMIT]))
        store.sync()

    def _fill_recent(self):
        self.recent_menu.clear()
        paths = [path for path in self._recent() if os.path.isfile(path)]
        for number, path in enumerate(paths, 1):
            name = Path(path).name.replace("&", "&&")
            action = self.recent_menu.addAction(f"&{number}  {name}" if number < 10 else f"{number}  {name}")
            action.setToolTip(path)
            action.setStatusTip(path)
            action.triggered.connect(lambda _=False, path=path: self.open_case(path))
        if paths:
            self.recent_menu.addSeparator()
            self.recent_menu.addAction("Clear list").triggered.connect(lambda: settings().remove(RECENT_KEY))
        else:
            self.recent_menu.addAction("(no recent cases)").setEnabled(False)

    def open_path(self, path):
        path = Path(path)
        if path.is_dir():
            self.open_folder(str(path))
        elif path.is_file() and path.suffix.lower() in CASE_SUFFIXES:
            self.open_case(str(path))

    def _title(self):
        name = self.case.meta.get("name") if self.case and self.case.meta else ""
        return f"{__appname__} — {name} ({self.case_path})" if name and self.case_path else f"{__appname__} — {name or self.case.root}"

    def open_case(self, path):
        if self.worker:
            return
        path = norm_path(path)
        self._remember_case(path)
        self._reset()
        self.setWindowTitle(f"{__appname__} — {path}")
        try:
            meta = casefile.read_meta(path)
        except (OSError, sqlite3.Error, ValueError) as failure:
            meta = {}
            log.warning("%s could not be read as a case file: %s", path, failure)
        else:
            log.attach(path)
            log.info("Opening the case %s", path)
            audit.attach(path)
            audit.record("Case opened", path)
        self.loading.show_case(path, meta)
        self.stack.setCurrentWidget(self.loading)
        self._compact()
        self.run_task("Opening case", lambda progress, cancel: casefile.load_case(path, progress, cancel), lambda case: self._case_opened(case, path))

    def _case_opened(self, case, path):
        try:
            sources.attach(path)
            self.tags.load(case.tags)
            self.case, self.case_path = case, path
            self._show_case(case)
            log.info("Opened the case: %s conversations, %s messages, %s raw records, %s source files embedded", f"{len(case.conversations):,}", f"{len(case.messages):,}", f"{sum(len(dump.records) for dump in case.dumps):,}", f"{sources.summary()[0]:,}")
        except Exception:
            self._failed(traceback.format_exc())

    def save_case_as(self):
        if not self.case or self.worker:
            return
        store = settings()
        if self.case_path:
            target, _ = QFileDialog.getSaveFileName(self, "Save a copy of the case", self.case_path, CASE_FILTER)
            if target and norm_path(target) != self.case_path:
                self._remember_case(target)
                source, target = self.case_path, norm_path(target)
                self.run_task(
                    "Copying case",
                    lambda progress, cancel: shutil.copyfile(source, target),
                    lambda _: self._copy_saved(source, target),
                )
            return
        dialog = CaseDialog(self, "Save case", self.case.meta, ask_file=True, directory=store.value(LAST_CASE_DIR_KEY, "", type=str))
        if dialog.exec():
            meta, _, file = dialog.values()
            self._save_case(file, meta)

    def _copy_saved(self, source, target):
        audit.record("Copy of the case saved", target)
        try:
            audit.append(target, [audit.entry("Case copied", f"from {source}")])
        except (sqlite3.Error, OSError) as failure:
            log.warning("The audit trail of %s could not be extended: %s", target, failure)
        self._saved("Saved a copy of the case to:", target)

    def _saved(self, text, path):
        box = QMessageBox(QMessageBox.Icon.Information, "Case saved", f"{text}\n\n{path}", QMessageBox.StandardButton.Ok, self)
        box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        show = box.addButton("Show in folder", QMessageBox.ButtonRole.ActionRole)
        box.exec()
        if box.clickedButton() is show:
            views.open_folder(path)

    def _save_case(self, path, meta):
        path = norm_path(os.path.abspath(path))
        dialog = EmbedDialog(self, self.case.artifacts, path)
        if not dialog.exec():
            self.status.setText("Case not saved — use File → Save case as… to save it")
            return
        case, kinds, tags, compress = self.case, dialog.kinds(), self.tags.to_data(), dialog.compress()
        self._remember_case(path)
        self.run_task(
            f"Saving case {Path(path).name}",
            lambda progress, cancel: casefile.save_case(path, case, meta, kinds, progress, cancel, tags, case.searches, compress),
            lambda count: self._case_saved(path, meta, count),
        )

    def _case_saved(self, path, meta, count):
        sources.attach(path)
        log.attach(path)
        audit.attach(path)
        audit.record("Case saved", f"{path}; {count:,} source file(s) embedded")
        log.info("Saved the case to %s (%s, %s source files embedded)", path, human_size(Path(path).stat().st_size), f"{count:,}")
        self.case_path = path
        self._write_tags()
        self.case.meta = {**meta, "path": path}
        self.details_action.setEnabled(True)
        self.verify_action.setEnabled(True)
        self.setWindowTitle(self._title())
        self.overview.setHtml(views.overview_html(self.case, self.colors()))
        self.status.setText(f"Saved case to {path} ({human_size(Path(path).stat().st_size)}, {count:,} source files embedded)")
        self._saved("The case was saved to:", path)

    def edit_details(self):
        if not self.case_path or self.worker:
            return
        dialog = CaseDialog(self, "Case details", self.case.meta)
        if dialog.exec():
            meta = dialog.values()[0]
            try:
                casefile.write_meta(self.case_path, meta)
            except Exception as error:
                log.exception("Could not update the details of %s", self.case_path)
                QMessageBox.warning(self, "Case details", f"Could not update the case file:\n{error}")
                return
            changes = [f"{key}: “{self.case.meta.get(key, '')}” → “{value}”" if key != "notes" else "notes edited" for key, value in meta.items() if value != self.case.meta.get(key, "")]
            if changes:
                audit.record("Case details edited", "; ".join(changes))
            self.case.meta = {**self.case.meta, **meta}
            self.setWindowTitle(self._title())
            self.overview.setHtml(views.overview_html(self.case, self.colors()))

    def open_folder(self, folder, case_target=None, extra=()):
        if self.worker:
            return
        folder = norm_path(folder)
        extra = [norm_path(item) for item in extra]
        store = settings()
        store.setValue(LAST_FOLDER_KEY, folder)
        store.sync()
        self._reset()
        self.pending = case_target
        self.started = time.time()
        log.info("Parsing the folder %s%s", folder, f" together with {len(extra)} more: {'; '.join(extra)}" if extra else "")
        self.setWindowTitle(f"{__appname__} — {folder}" + (f" (+{len(extra)} more)" if extra else ""))
        self.worker = LoadWorker(folder, self, self.parallel_action.isChecked(), extra)
        self.worker.progress.connect(self._progress)
        self.worker.done.connect(self._loaded)
        self.worker.failed.connect(self._failed)
        self._busy(True)
        self.worker.start()

    def run_task(self, text, function, on_done):
        if self.worker:
            QMessageBox.information(self, "Busy", "Another operation is still running.")
            return
        self.worker = TaskWorker(function, self)
        self.worker.progress.connect(self._progress)
        self.worker.done.connect(lambda result: (self._finish(), on_done(result)))
        self.worker.failed.connect(self._failed)
        self.status.setText(text)
        self._busy(True)
        self.worker.start()

    def _busy(self, busy):
        audit.pause() if busy else audit.resume()
        on_page = busy and self.stack.currentWidget() is self.loading
        self.progress.setVisible(busy and not on_page)
        self.cancel.setVisible(busy and not on_page)
        for action in self.loaders:
            action.setEnabled(not busy)
        for button in self.start.buttons:
            button.setEnabled(not busy)
        if busy:
            self.progress.setRange(0, 0)

    def _cancel(self):
        if self.worker:
            self.worker.requestInterruption()
            self.status.setText("Cancelling…")

    def _progress(self, text, value, maximum):
        self.status.setText(text)
        self.progress.setRange(0, maximum)
        self.progress.setValue(value)
        self.loading.progress(text, value, maximum)

    def _finish(self):
        worker, self.worker = self.worker, None
        if worker:
            worker.wait()
            worker.deleteLater()
        self._busy(False)
        self.status.setText("Ready")
        if self.tags_dirty:
            self._write_tags()
        if self.searches_dirty:
            self._searches_changed()

    def _failed(self, message):
        self._finish()
        self.pending = None
        if self.stack.currentWidget() is self.loading:
            self.stack.setCurrentWidget(self.start)
        if message == CANCELLED:
            log.info("Cancelled by the user")
            self.status.setText("Cancelled")
            return
        log.error("The operation failed:\n%s", message)
        self.status.setText("Failed")
        self.show_problem("The operation failed.", message)

    def _loaded(self, case):
        self._finish()
        self.case = case
        target, self.pending = self.pending, None
        if target:
            case.meta = {**target[0], "path": target[1]}
        log.info("Parsed %s in %.0f s: %s artifacts, %s conversation records, %s messages, %s raw records", case.root, time.time() - self.started, f"{len(case.artifacts):,}", f"{len(case.conversations):,}", f"{len(case.messages):,}", f"{sum(len(dump.records) for dump in case.dumps):,}")
        for dump in case.dumps:
            for note in dump.messages:
                log.skipped("Note while reading a source", f"{tail_path(dump.path, 3)}: {note}")
        log.summarize()
        for text in schema_warnings(case):
            log.warning("Schema warning: %s", text)
        audit.record("Folder parsed", f"{case.root}: {len(case.artifacts):,} artifacts, {len(case.messages):,} messages")
        try:
            self._show_case(case)
        except Exception:
            self._failed(traceback.format_exc())
            return
        if target:
            self._save_case(target[1], target[0])

    def _add(self, key, widget, title):
        self.pages.append(widget)
        self.stack.addWidget(widget)
        self.entries[key] = (title, widget)

    def _show_case(self, case):
        labels = {item.path: tail_path(item.rel, LABEL_PARTS) for item in case.artifacts}
        colors = self.colors()
        self.overview = QTextBrowser()
        self.overview.setOpenLinks(False)
        self.overview.setHtml(views.overview_html(case, colors))
        self._add("overview", self.overview, NAV_TITLES["overview"])
        pages = views.build_table_pages(case, {"messages": [("Open containing folder", lambda row: views.open_folder(row["rec"].source) if row.get("rec") else None)]}, self.run_task, self.tags)
        for attribute, (title, page) in pages.items():
            self._add(attribute, page, f"{title} ({len(getattr(case, attribute)):,})")
        blobs = views.blobs_page(case, self.tags)
        raw = views.RawPage(case.dumps, labels, self.tags)
        logs = LogsPage(case, self.run_task, self.tags)
        inventory = self._inventory(case)
        self._add("raw", raw, f"{NAV_TITLES['raw']} ({sum(len(dump.records) for dump in case.dumps):,})")
        self._add("blobs", blobs, f"{NAV_TITLES['blobs']} ({blobs.model.rowCount():,})")
        self._add("logs", logs, f"{NAV_TITLES['logs']} ({len(case.log_files)})")
        self._add("other", FilesPage(case, labels), NAV_TITLES["other"])
        self._add("inventory", inventory, f"{NAV_TITLES['inventory']} ({len(case.artifacts):,})")
        tagged = self.scoped = {attribute: page for attribute, (_, page) in pages.items()} | {"raw": raw.page, "blobs": blobs, "log_files": logs.files, "inventory": inventory}
        self._add("tagged", TaggedPage(self.tags, tagged, self._goto), f"{NAV_TITLES['tagged']} ({len(self.tags.items):,})")
        self._add("notes", TaggedPage(self.tags, tagged, self._goto, notes=True), f"{NAV_TITLES['notes']} ({len(self.tags.notes):,})")
        self._add("search", SearchPage(case, tagged, self.tags, self.run_task, self._goto, self._searches_changed), NAV_TITLES["search"])
        for page in self.pages:
            if hasattr(page, "set_colors"):
                page.set_colors(colors)
        self._build_nav()
        self.nav.setVisible(True)
        self._grow()
        self._select(self.overview)
        for action in self.case_actions:
            action.setEnabled(True)
        self.details_action.setEnabled(bool(self.case_path))
        self.setWindowTitle(self._title())
        self.verify_action.setEnabled(bool(self.case_path))
        embedded = sources.summary()[0]
        self.status.setText(
            f"Loaded {len(case.artifacts):,} artifacts — {len(case.messages):,} messages in {len(case.conversations):,} conversation records"
            + (f" — {embedded:,} source files embedded in the case" if embedded else "")
        )

    def _inventory(self, case):
        self.hash_button = QPushButton("Compute SHA-256…")
        page = TablePage(
            INVENTORY_COLUMNS,
            detail=lambda row, colors: row_details(row, INVENTORY_COLUMNS, colors),
            stateful=False,
            tags=self.tags,
            tag_scope="inventory",
            extra_widgets=[self.hash_button],
            actions=[("Open containing folder", lambda row: views.open_folder(row["path"]))],
        )
        rows = [
            {"label": item.label, "rel": item.rel, "size": item.size, "size_text": human_size(item.size), "note": item.note, "sha256": "", "path": item.path}
            for item in case.artifacts
        ]
        page.set_rows(rows)
        self.hash_button.clicked.connect(lambda: self._hash_all(page, rows))
        return page

    def _hash_all(self, page, rows):
        def work(progress, cancel):
            files = [row for row in rows if sources.is_file(row["path"])]
            for number, row in enumerate(files, 1):
                if cancel():
                    break
                progress(f"Hashing {row['rel']}", number, len(files))
                row["sha256"] = sources.sha256(row["path"])
            return rows

        self.run_task("Hashing source files", work, lambda result: page.set_rows(result))

    def export_all(self):
        if not self.case:
            return
        folder = QFileDialog.getExistingDirectory(self, "Choose an empty folder for the export")
        if not folder:
            return
        folder = norm_path(folder)
        answer = QMessageBox.question(self, "Export", "Also compute the SHA-256 of every source file? This can take a while.")
        hashed = answer == QMessageBox.StandardButton.Yes
        self.run_task(
            "Exporting",
            lambda progress, cancel: export_case(self.case, folder, hashed, progress),
            lambda written: (
                log.info("Exported %s files to %s", len(written), folder),
                audit.record("All tables exported", f"{len(written):,} file(s) to {folder}{'; SHA-256 of the source files included' if hashed else ''}"),
                QMessageBox.information(self, "Export complete", f"Wrote {len(written)} files to:\n{folder}"),
            ),
        )

    def compare_case(self):
        if not self.case or self.worker:
            return
        folder = Path(self.case_path).parent if self.case_path else Path(settings().value(LAST_CASE_DIR_KEY, "", type=str) or ".")
        path, _ = QFileDialog.getOpenFileName(self, "Choose the baseline case to compare with", str(folder), CASE_FILTER)
        if not path:
            return
        path = norm_path(path)
        if self.case_path and os.path.normcase(path) == os.path.normcase(self.case_path):
            QMessageBox.information(self, "Compare", "That is the case that is open. Choose a different case file as the baseline.")
            return
        case = self.case
        self.run_task(
            f"Comparing with {Path(path).name}",
            lambda progress, cancel: compare.compare_cases(casefile.load_case(path, progress, cancel), case, cancel),
            lambda changes: self._compared(path, changes),
        )

    def _compared(self, path, changes):
        totals = {kind: sum(1 for change in changes if change["change"] == kind) for kind in (compare.ADDED, compare.REMOVED, compare.CHANGED)}
        log.info("Compared this case with the baseline %s: %s", path, totals)
        audit.record("Cases compared", f"baseline {path}: {totals[compare.ADDED]:,} added, {totals[compare.REMOVED]:,} removed, {totals[compare.CHANGED]:,} changed")
        old = self.entries.pop("comparison", None)
        if old:
            self.pages.remove(old[1])
            self.stack.removeWidget(old[1])
            old[1].deleteLater()
        page = ComparisonPage(path, changes, self.scoped, self._goto)
        page.set_colors(self.colors())
        self._add("comparison", page, f"{NAV_TITLES['comparison']} ({len(changes):,})")
        self._build_nav()
        self._select(page)

    def verify_case(self):
        if not self.case_path or self.worker:
            return
        path = self.case_path
        self.run_task("Verifying the case", lambda progress, cancel: verify.run(path, progress, cancel), self._verified)

    def _verified(self, report):
        log.info("Verification of %s:\n%s", report.path, report.text())
        audit.record("Case verified", f"{'every check passed' if report.passed else 'AT LEAST ONE CHECK FAILED'}; file SHA-256 {report.file_sha256}")
        VerifyDialog(self, report).exec()

    def closeEvent(self, event):
        if self.worker:
            self.worker.requestInterruption()
            self.worker.wait(5000)
        for page in self.pages:
            if isinstance(page, FilesPage):
                page.release()
        sources.detach()
        log.info("Closed")
        log.detach()
        audit.detach()
        super().closeEvent(event)


def build_derived(case, chosen, tag_data, path, meta, progress, cancel):
    progress("Building the new case", 0, 0)
    derived, tags = derive.apply(case, chosen, tag_data)
    return casefile.save_case(path, derived, meta, (), progress, cancel, tags, compress=case.compressed)


def gui(argv=None):
    argv = list(sys.argv if argv is None else argv)
    try:
        from ctypes import windll

        windll.shell32.SetCurrentProcessExplicitAppUserModelID(f"digitalsleuth.teamsleuth.v{__version__.replace('.', '-')}")
    except (ImportError, AttributeError):
        pass
    app = QApplication([__appname__])
    log.setup()
    app.setStyle(ModernStyle())
    app.setApplicationName(__appname__)
    app.setPalette(build_palette(saved_scheme()))
    app.setWindowIcon(QIcon(str(__assets__ / "logo.ico")))
    sweep_temp()
    window = MainWindow(argv[1] if len(argv) > 1 else None)
    sys.excepthook = lambda kind, value, trace: report_unhandled(window, "".join(traceback.format_exception(kind, value, trace)))
    window.show()
    return app.exec()


def report_unhandled(window, details):
    log.error("Unhandled error:\n%s", details)
    if not window.problem_open:
        window.show_problem("Something unexpected went wrong. You can keep working, but it is best to save your case first.", details)
