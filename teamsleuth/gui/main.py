# ruff: noqa: F401
"""The main window of TeamSleuth, and the function that starts the application."""

from __future__ import annotations

import os
import sys
import traceback
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QModelIndex, QSize, QUrl, Qt
from PyQt6.QtGui import QAction, QActionGroup, QCloseEvent, QColor, QDragEnterEvent, QDropEvent, QIcon, QKeySequence, QPalette, QPixmap
from PyQt6.QtWidgets import QApplication, QFileDialog, QHBoxLayout, QLabel, QListWidget, QMainWindow, QMenu, QMessageBox, QProgressBar, QPushButton, QSizePolicy, QStackedWidget, QStyledItemDelegate, QStyleOptionViewItem, QWidget

from teamsleuth import __appname__, __assets__, __version__, addfolder, audit, log, profiles, sources, zone
from teamsleuth.desktopentry import DESKTOP_NAME, add_desktop_entry
from teamsleuth.gui import views
from teamsleuth.gui.dialogs import AuditDialog, CaseDialog, EmbedDialog, HexDialog, NarrowDialog, RemoveSourceDialog, TagPickDialog, VerifyDialog
from teamsleuth.gui.filespage import FilesPage
from teamsleuth.gui.fonts import scaled, use_color_emoji, use_real_bold
from teamsleuth.gui.modernstyle import ModernStyle
from teamsleuth.gui.windowframe import ask_for_no_decorations, frame_windows, quiet_grab_warning
from teamsleuth.gui.pages import colors_from_palette
from teamsleuth.gui.startpage import LoadingPage, StartPage, places_dialog
from teamsleuth.gui.tagging import StickyMenu, TagStore
from teamsleuth.gui.workers import CANCELLED, LoadWorker
from teamsleuth.render import Colors
from teamsleuth.scheme import READABLE_CONTRAST, available_schemes, build_palette, contrast, match_title_bars, save_scheme_name, saved_scheme, settings
from teamsleuth.util import norm_path, sweep_temp
from teamsleuth.gui.windowconst import (
    ABOUT_ICON_SIZE,
    CASE_SUFFIXES,
    FULL_SIZE,
    START_SIZE,
    HEADER_PADDING,
    HIDDEN_ITEM,
    ITEM_INSET,
    LAST_CASE_DIR_KEY,
    LAST_FOLDER_KEY,
    NAV,
    NAV_KEYS,
    NAV_STYLE,
    NAV_TITLES,
    NAV_WIDTH,
    PARALLEL_KEY,
    RECENT_KEY,
    RECENT_LIMIT,
    SELECTED_STYLE,
    STATUS_INDENT,
    SUB_ITEM_INDENT,
    ZONE_KEY,
)
from teamsleuth.gui.window_tasks import TasksMixin
from teamsleuth.gui.window_filters import FiltersMixin
from teamsleuth.gui.window_nav import NavMixin
from teamsleuth.gui.window_pages import PagesMixin
from teamsleuth.gui.window_jumps import JumpsMixin
from teamsleuth.gui.window_tags import TagsMixin
from teamsleuth.gui.window_cases import CasesMixin
from teamsleuth.gui.window_folders import FoldersMixin
from teamsleuth.gui.window_removal import RemovalMixin
from teamsleuth.gui.window_narrow import NarrowMixin
from teamsleuth.gui.window_tags import build_derived

MENU_MODULES = ("appmenu-gtk-module", "unity-gtk-module")


def gtk_modules_without_menus() -> str | None:
    """Leave the global-menu GTK modules out while Qt starts GTK, as they only print Wayland assertions there, and give the setting to put back."""
    original = os.environ.get("GTK_MODULES")
    if original is not None:
        os.environ["GTK_MODULES"] = ":".join(module for module in original.split(":") if module not in MENU_MODULES)
    return original


class NavDelegate(QStyledItemDelegate):
    def updateEditorGeometry(self, editor: QWidget | None, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        """Keep an editor inside the item's inset."""
        editor.setGeometry(option.rect.marginsRemoved(ITEM_INSET))


class MainWindow(TasksMixin, FiltersMixin, NavMixin, PagesMixin, JumpsMixin, TagsMixin, CasesMixin, FoldersMixin, RemovalMixin, NarrowMixin, QMainWindow):
    def __init__(self, target: str | None = None) -> None:
        """Build the window; open a folder or case file straight away if one is given."""
        super().__init__()
        self.setWindowTitle(__appname__)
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
        self.collapsed: set[str] = set()
        self.tags = TagStore(self)
        self.tags_dirty = False
        self.searches_dirty = False
        self.tags_warned = False
        self.start = StartPage(self.new_case, self.choose_case, self.choose_folder)
        self.nav = QListWidget()
        self.nav.setFixedWidth(scaled(NAV_WIDTH))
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
        self.source_note = QLabel()
        self.hidden_sources = set()
        self.shown_file = None
        self.file_note = QPushButton()
        self.file_note.setFlat(True)
        self.file_note.setCursor(Qt.CursorShape.PointingHandCursor)
        self.file_note.clicked.connect(lambda: self.show_file(None))
        self.file_note.hide()
        self.progress = QProgressBar()
        self.progress.setMaximumWidth(scaled(260))
        self.progress.setVisible(False)
        self.cancel = QPushButton("Cancel")
        self.cancel.setVisible(False)
        self.cancel.clicked.connect(self._cancel)
        self.statusBar().addWidget(self.status, 1)
        self.statusBar().addPermanentWidget(self.file_note)
        self.statusBar().addPermanentWidget(self.source_note)
        self.statusBar().addPermanentWidget(self.tag_note)
        self.statusBar().addPermanentWidget(self.zone_note)
        self.statusBar().addPermanentWidget(self.progress)
        self.statusBar().addPermanentWidget(self.cancel)
        self.focused_table = None
        self.selection_note = QLabel()
        self.selection_note.setStyleSheet(SELECTED_STYLE.format(**self.colors()))
        self.selection_note.setToolTip("Rows selected in the table on this page. On a page with two tables, the one you clicked last.")
        self.selection_note.hide()
        self.statusBar().addPermanentWidget(self.selection_note)
        self.stack.currentChanged.connect(self._show_selection)
        QApplication.instance().focusChanged.connect(self._focus_moved)
        self._menus()
        self.tags.changed.connect(self._tags_changed)
        self.tags.filter_changed.connect(self._tag_filter_changed)
        self.start.set_colors(self.colors())
        self.loading.set_colors(self.colors())
        self._reset()
        self.resize(self._start_size())
        if target:
            self.open_path(target)

    def _menus(self) -> None:
        """Build the menus."""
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
        self.whole_action = QAction("Open folder, searching a&ll of it…", self)
        self.whole_action.setToolTip("Searches every folder inside the one chosen, without asking which users to search.")
        self.whole_action.triggered.connect(lambda _=False: self.choose_folder(whole=True))
        self.add_action = QAction("&Add Teams folder to this case…", self)
        self.add_action.setToolTip("Parses another extracted folder and adds it to the open case as a further data source. What the case already holds is kept.")
        self.add_action.triggered.connect(self.choose_added_folder)
        self.remove_action = QAction("Re&move a data source from this case…", self)
        self.remove_action.setToolTip("Makes a new case file without a data source. The current case file is not changed.")
        self.remove_action.triggered.connect(self.choose_removal)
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
        self.case_report_action = QAction("Create case &report…", self)
        self.case_report_action.setToolTip("One report on the whole case: sources, what was found, how it was read, warnings and source file checksums")
        self.case_report_action.triggered.connect(lambda _=False: self._case_report())
        self.compare_action = QAction("&Compare with another case…", self)
        self.compare_action.setToolTip("Shows what was added, removed or changed between an earlier case (the baseline) and this one")
        self.compare_action.triggered.connect(self.compare_case)
        self.parallel_action = QAction("Parse large sources in s&everal processes", self, checkable=True)  # type: ignore[call-overload]
        self.parallel_action.setChecked(settings().value(PARALLEL_KEY, True, type=bool))
        self.parallel_action.setToolTip("Reads the big IndexedDB folders at the same time on separate processor cores. Faster on a multi-core computer; uses more memory while parsing.")
        self.parallel_action.toggled.connect(lambda on: settings().setValue(PARALLEL_KEY, on))
        quit_action = QAction("&Quit", self)
        quit_action.setShortcut(QKeySequence.StandardKey.Quit)
        quit_action.triggered.connect(self.close)
        self.recent_menu = QMenu("Open &recent", self)
        self.recent_menu.aboutToShow.connect(self._fill_recent)
        self.loaders = (self.new_action, self.open_case_action, self.recent_menu.menuAction(), self.open_action, self.whole_action)
        self.case_actions: tuple[QAction, ...] = (self.add_action, self.save_action, self.details_action, self.verify_action, self.case_report_action, self.export_action, self.compare_action)
        for action in (*self.loaders, None, self.add_action, self.remove_action, self.save_action, self.details_action, self.verify_action, None, self.case_report_action, self.export_action, self.compare_action):
            file_menu.addSeparator() if action is None else file_menu.addAction(action)
        file_menu.addSeparator()
        file_menu.addAction(self.parallel_action)
        file_menu.addSeparator()
        file_menu.addAction(quit_action)
        view_menu = self.menuBar().addMenu("&View")
        self.sources_action = QAction("&Source tree in Raw records", self, checkable=True)  # type: ignore[call-overload]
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
        self.file_action = QAction("Show results from one source &file…", self)
        self.file_action.setToolTip("Limit every section to the items read from one database file")
        self.file_action.triggered.connect(self.choose_file)
        self.case_actions += (self.file_action,)
        view_menu.insertAction(self.sources_action, self.file_action)
        self.all_files_action = QAction("Show results from all source files", self)
        self.all_files_action.setEnabled(False)
        self.all_files_action.triggered.connect(lambda: self.show_file(None))
        view_menu.insertAction(self.sources_action, self.all_files_action)
        self.audit_action = QAction("&Audit trail…", self)
        self.audit_action.setToolTip("Who did what to this case: tagging, searches, exports and more")
        self.audit_action.triggered.connect(lambda: AuditDialog(self).exec())
        self.case_actions += (self.audit_action,)
        view_menu.addAction(self.audit_action)
        zone_menu = view_menu.addMenu("&Time zone")
        zone_group = QActionGroup(self)
        self.zone_actions: dict[Any, QAction] = {}
        for mode, text in ((zone.UTC, "&UTC"), (zone.LOCAL, "This computer's &local time"), (zone.FIXED, "Another &offset…")):
            action = QAction(text, self, checkable=True)  # type: ignore[call-overload]
            action.triggered.connect(lambda _=False, mode=mode: self._choose_zone(mode))
            zone_group.addAction(action)
            zone_menu.addAction(action)
            self.zone_actions[mode] = action
        self._sync_zone()
        self.sources_menu = StickyMenu("&Data Sources", self)
        self.sources_menu.aboutToShow.connect(self._fill_sources_menu)
        self.sources_menu.hold_place()
        self.menuBar().addMenu(self.sources_menu)
        self.sources_menu.menuAction().setVisible(False)
        self.tags_menu = StickyMenu("&Tags", self)
        self.tags_menu.aboutToShow.connect(self._fill_tags_menu)
        self.tags_menu.hold_place()
        self.menuBar().addMenu(self.tags_menu)
        self.tags_menu.menuAction().setVisible(False)
        theme_menu = self.menuBar().addMenu("&Theme")
        group = QActionGroup(self)
        current = saved_scheme()
        for name, scheme in available_schemes().items():
            action = QAction(name, self, checkable=True)  # type: ignore[call-overload]
            action.setChecked(scheme == current)
            action.triggered.connect(lambda _=False, name=name: self.set_scheme(name))
            group.addAction(action)
            theme_menu.addAction(action)
        help_menu = self.menuBar().addMenu("&Help")
        view_log = QAction("&View log…", self)
        view_log.triggered.connect(self.show_log)
        about = QAction("&About", self)
        about.triggered.connect(self._about)
        states = QAction("&Record states…", self)
        states.setStatusTip("What current, historical, deleted, tombstone, recovered and unverified mean, in the colours they are shown in")
        states.triggered.connect(self._record_states)
        paths = QAction("Common Teams &Paths…", self)
        paths.setStatusTip("Where Teams data is usually found on Windows, Linux and Mac")
        paths.triggered.connect(lambda: places_dialog(self).exec())
        help_menu.addAction(states)
        help_menu.addAction(paths)
        help_menu.addAction(view_log)
        if sys.platform.startswith("linux"):
            add_entry = QAction("Add to &application list", self)
            add_entry.setStatusTip("Lists TeamSleuth among your applications with its own icon, for your user only")
            add_entry.triggered.connect(self._add_desktop_entry)
            help_menu.addAction(add_entry)
        help_menu.addAction(about)

    def _add_desktop_entry(self) -> None:
        """Add TeamSleuth to the desktop's application list and say where the entry went."""
        try:
            entry = norm_path(add_desktop_entry())
        except OSError as error:
            log.error("Could not add the desktop entry: %s", error)
            QMessageBox.warning(self, "Add to application list", f"TeamSleuth could not be added to the application list:\n{error}")
            return
        log.info("Added the desktop entry %s", entry)
        QMessageBox.information(
            self,
            "Add to application list",
            f"TeamSleuth is now in your application list, with its own icon.\n\nThe entry is {entry}. Start TeamSleuth from the application list "
            "to see its icon in the dock. If the executable is moved or a new version is built, choose this again.",
        )

    def _about(self) -> None:
        """Show the About box."""
        box = QMessageBox(self)
        box.setWindowTitle("About")
        box.setText(
            f"<b>{__appname__}</b><br>Parses Microsoft Teams (new Teams / WebView2) artifacts using "
            "Google's dfindexeddb, and Teams web data in Firefox with its own reader.<br><br>Source files are never modified; SQLite databases are "
            "opened from temporary copies."
        )
        ratio = self.devicePixelRatioF()
        logo = QPixmap(str(__assets__ / "logo.png")).scaled(
            round(ABOUT_ICON_SIZE * ratio), round(ABOUT_ICON_SIZE * ratio), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        logo.setDevicePixelRatio(ratio)
        box.setIconPixmap(logo)
        box.exec()

    def _nav_style(self) -> str:
        """Give the style sheet of the navigation list, with text that is readable on the highlight colour."""
        color = QApplication.palette().color(QPalette.ColorGroup.Active, QPalette.ColorRole.Highlight)
        return NAV_STYLE.replace("SELECTED_TEXT", "#ffffff" if contrast(color, QColor("#ffffff")) >= READABLE_CONTRAST else "#000000")

    def _style_headers(self, colors: Colors) -> None:
        """Colour the group headers of the navigation list."""
        for button, _members in self.groups.values():
            button.setStyleSheet(
                f"QPushButton {{ text-align: left; border: none; border-radius: 6px; margin: 2px 0; "
                f"padding: {HEADER_PADDING}; background: {colors['header']}; color: {colors['text']}; font-weight: bold; }}"
                f"QPushButton:hover {{ background: {colors['header_hover']}; }}"
            )

    def _grow(self) -> None:
        """Make the window big enough for a case, unless it is already."""
        area = self.screen().availableGeometry()
        frame = self.frameGeometry().size() - self.size()
        width, height = min(FULL_SIZE[0], area.width() - frame.width()), min(FULL_SIZE[1], area.height() - frame.height())
        if self.isMaximized() or (self.width() >= width and self.height() >= height):
            return
        self._resize_centered(max(self.width(), width), max(self.height(), height))

    def _compact(self) -> None:
        """Shrink the window to the size of the start or loading page."""
        if not self.isMaximized():
            size = self._start_size()
            self._resize_centered(size.width(), size.height())

    def _start_size(self) -> QSize:
        """Give the window size for the start page, or for the loading page, made taller if its details need it."""
        for page in (self.start, self.loading):
            policy = QSizePolicy.Policy.Preferred if page is self.stack.currentWidget() else QSizePolicy.Policy.Ignored
            page.setSizePolicy(policy, policy)
        for layout in (self.stack.layout(), self.centralWidget().layout(), self.layout()):
            layout.invalidate()
            layout.activate()
        if self.stack.currentWidget() is self.start:
            return QSize(*START_SIZE)
        menu = 0 if self.menuBar().isNativeMenuBar() else self.menuBar().sizeHint().height()
        return QSize(*START_SIZE).expandedTo(self.loading.fitted_size() + QSize(0, menu + self.statusBar().sizeHint().height()))

    def _resize_centered(self, width: int, height: int) -> None:
        """Resize the window and keep it centred on its screen."""
        area = self.screen().availableGeometry()
        extra = self.frameGeometry().size() - self.size()
        self.resize(width, height)
        self.move(
            area.left() + max(0, area.width() - width - extra.width()) // 2,
            area.top() + max(0, area.height() - height - extra.height()) // 2,
        )

    def colors(self) -> Colors:
        """Give the colours of the current palette."""
        return colors_from_palette(QApplication.palette())

    def set_scheme(self, name: str) -> None:
        """Switch to a colour scheme and remember it."""
        save_scheme_name(name)
        palette = build_palette(available_schemes()[name])
        match_title_bars(palette)
        QApplication.instance().setPalette(palette)
        colors = self.colors()
        self.nav.setStyleSheet(self._nav_style())
        self.selection_note.setStyleSheet(SELECTED_STYLE.format(**colors))
        self.start.set_colors(colors)
        self.loading.set_colors(colors)
        self._style_headers(colors)
        for page in self.pages:
            if hasattr(page, "set_colors"):
                page.set_colors(colors)
        if self.case and self.pages:
            self._refresh_overview(colors)

    @staticmethod
    def _droppable(url: QUrl) -> bool:
        """Tell whether a dropped item is a folder or a case file."""
        path = url.toLocalFile()
        return os.path.isdir(path) or (os.path.isfile(path) and Path(path).suffix.lower() in CASE_SUFFIXES)

    def dragEnterEvent(self, event: QDragEnterEvent | None) -> None:
        """Accept a drag that carries a folder or a case file."""
        if any(self._droppable(url) for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent | None) -> None:
        """Open the first folder or case file that was dropped."""
        for url in event.mimeData().urls():
            if self._droppable(url):
                self.open_path(url.toLocalFile())
                return

    def closeEvent(self, event: QCloseEvent | None) -> None:
        """Stop the worker, release the open files and close the log and audit trail."""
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


def gui(argv: Sequence[str] | None = None) -> int:
    """Start the application, optionally opening the first argument, and give its exit code."""
    argv = list(sys.argv if argv is None else argv)
    try:
        from ctypes import windll

        windll.shell32.SetCurrentProcessExplicitAppUserModelID(f"digitalsleuth.teamsleuth.v{__version__.replace('.', '-')}")
    except (ImportError, AttributeError):
        pass
    if sys.platform != "win32":
        os.environ.setdefault("QT_NO_SYNTHESIZED_BOLD", "1")
    if sys.platform.startswith("linux"):
        ask_for_no_decorations()
        quiet_grab_warning()
    original_modules = gtk_modules_without_menus()
    app = QApplication([DESKTOP_NAME])
    if original_modules is not None:
        os.environ["GTK_MODULES"] = original_modules
    log.setup()
    log.info(use_real_bold())
    if sys.platform.startswith("linux"):
        log.info(use_color_emoji())
    app.setStyle(ModernStyle())
    log.info(frame_windows(app))
    app.setApplicationName(__appname__)
    palette = build_palette(saved_scheme())
    match_title_bars(palette)
    app.setPalette(palette)
    app.setDesktopFileName(DESKTOP_NAME)
    app.setWindowIcon(QIcon(str(__assets__ / ("logo.ico" if sys.platform == "win32" else "logo.png"))))
    sweep_temp()
    window = MainWindow(argv[1] if len(argv) > 1 else None)
    sys.excepthook = lambda kind, value, trace: report_unhandled(window, "".join(traceback.format_exception(kind, value, trace)))
    window.show()
    return app.exec()


def report_unhandled(window: MainWindow, details: str) -> None:
    """Log an unhandled error and tell the user."""
    log.error("Unhandled error:\n%s", details)
    if not window.problem_open:
        window.show_problem("Something unexpected went wrong. You can keep working, but it is best to save your case first.", details)
