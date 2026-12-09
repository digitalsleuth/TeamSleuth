"""The part of the main window that keeps the navigation list, its groups and the selection count."""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtWidgets import QListWidgetItem, QPushButton, QTableView, QWidget

from teamsleuth import __appname__, audit, log, sources
from teamsleuth.gui.filespage import FilesPage
from teamsleuth.gui.fonts import scaled
from teamsleuth.gui.pages import TablePage
from teamsleuth.gui.windowconst import HEADER_HEIGHT, NAV, NAV_KEYS, NAV_TITLES, NAV_WIDTH, SELECTED_NOTE, MixinBase

class NavMixin(MixinBase):
    def _nav_counts(self) -> None:
        """Show the row count of each page in the navigation list."""
        pages = {NAV_KEYS.get(scope, scope): page for scope, page in self.scoped.items()}
        for row in range(self.nav.count()):
            item = self.nav.item(row)
            widget = item.data(Qt.ItemDataRole.UserRole)
            key = next((name for name, (_, page) in self.entries.items() if page is widget), None)
            if key is None:
                continue
            counted = pages.get(key, widget)
            if isinstance(counted, TablePage):
                item.setText(f"{NAV_TITLES[key]} ({counted.shown_count():,})")

    def _tables(self, widget: QWidget) -> list[QTableView]:
        """List the visible tables of a page."""
        found = [page.table for page in (widget, *widget.findChildren(TablePage)) if isinstance(page, TablePage)]
        if isinstance(widget, FilesPage):
            found.append(widget.sqlite.view)
        return [table for table in found if table.isVisibleTo(widget)]

    def _watch_tables(self, widget: QWidget) -> None:
        """Follow the row counts and selections of the tables of a page."""
        for page in (widget, *widget.findChildren(TablePage)):
            if isinstance(page, TablePage):
                page.count_changed.connect(self._counts_changed)
                page.table.selectionModel().selectionChanged.connect(self._show_selection)
        if isinstance(widget, FilesPage):
            widget.stack.currentChanged.connect(self._show_selection)
            widget.sqlite.view.selectionModel().selectionChanged.connect(self._show_selection)
            widget.sqlite.proxy.modelReset.connect(self._show_selection)

    def _counts_changed(self) -> None:
        """Refresh the counts after a table changed."""
        self._nav_counts()
        self._show_selection()

    def _focus_moved(self, _old: QWidget | None, new: QWidget | None) -> None:
        """Remember the table that has the focus."""
        if isinstance(new, QTableView):
            self.focused_table: QTableView | None = new
            self._show_selection()

    def _show_selection(self) -> None:
        """Show how many rows are selected in the table in use."""
        widget = self.stack.currentWidget()
        tables = self._tables(widget) if widget in self.pages else []
        self.selection_note.setVisible(bool(tables))
        if tables:
            table = self.focused_table if self.focused_table in tables else tables[0]
            rows = {number for block in table.selectionModel().selection() for number in range(block.top(), block.bottom() + 1)}
            self.selection_note.setText(SELECTED_NOTE.format(count=len(rows)))

    def _release(self) -> None:
        """Remove every page."""
        for widget in self.pages:
            if hasattr(widget, "release"):
                widget.release()
        self.nav.blockSignals(True)
        self.nav.clear()
        self.nav.blockSignals(False)
        for widget in self.pages:
            self.stack.removeWidget(widget)
            widget.deleteLater()
        self.pages: list[QWidget] = []

    def _clear_view(self) -> None:
        """Remove the pages and reset what depends on the case."""
        self._release()
        self.scoped: dict[str, TablePage] = {}
        self.hidden_sources: set[str] = set()
        self.source_note.setText("")
        self.focused_table = None
        self.selection_note.hide()
        self.shown_file: tuple[str, str] | None = None
        self.file_note.hide()
        self.all_files_action.setEnabled(False)
        self.sources_menu.menuAction().setVisible(False)
        self.entries: dict[str, tuple[str, QWidget]] = {"start": (NAV_TITLES["start"], self.start)}

    def _reset(self) -> None:
        """Close the case and return to the start page."""
        self._clear_view()
        sources.detach()
        log.detach()
        audit.detach()
        self.case = None
        self.case_path: str = ""
        self.pending: Any = None
        self.tags_warned = False
        self.tags.reset()
        self._build_nav()
        self.stack.setCurrentWidget(self.start)
        self.nav.setVisible(False)
        for action in (*self.case_actions, self.remove_action):
            action.setEnabled(False)
        self.setWindowTitle(__appname__)

    def _build_nav(self) -> None:
        """Fill the navigation list with the pages there are, in groups."""
        self.nav.blockSignals(True)
        self.nav.clear()
        self.groups: dict[str, tuple[QPushButton, list[QListWidgetItem]]] = {}
        for heading, keys in NAV:
            present = [key for key in keys if key in self.entries]
            members: list[QListWidgetItem] = []
            if heading and present:
                button = QPushButton()
                button.setFlat(True)
                button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.clicked.connect(lambda _=False, heading=heading: self._toggle(heading))
                item = QListWidgetItem()
                item.setFlags(Qt.ItemFlag.NoItemFlags)
                item.setSizeHint(QSize(scaled(NAV_WIDTH), scaled(HEADER_HEIGHT)))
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
        self._nav_counts()

    def _refresh_group(self, heading: str) -> None:
        """Show a group collapsed or expanded."""
        button, members = self.groups[heading]
        collapsed = heading in self.collapsed
        button.setText(f"{'▸' if collapsed else '▾'}  {heading}")
        for item in members:
            item.setHidden(collapsed)

    def _toggle(self, heading: str) -> None:
        """Collapse or expand a group."""
        self.collapsed ^= {heading}
        self._refresh_group(heading)

    def _navigate(self, item: QListWidgetItem | None, previous: QListWidgetItem | None = None) -> None:
        """Show the page of the chosen entry, with its entry in bold."""
        for entry, bold in ((previous, False), (item, True)):
            if entry:
                font = entry.font()
                font.setBold(bold)
                entry.setFont(font)
        widget = item.data(Qt.ItemDataRole.UserRole) if item else None
        if widget is not None:
            self.stack.setCurrentWidget(widget)

    def _select(self, widget: QWidget) -> None:
        """Choose the entry of a page."""
        for row in range(self.nav.count()):
            item = self.nav.item(row)
            if item.data(Qt.ItemDataRole.UserRole) is widget:
                heading = item.data(Qt.ItemDataRole.UserRole + 1)
                if heading in self.collapsed:
                    self.collapsed.discard(heading)
                    self._refresh_group(heading)
                self.nav.setCurrentRow(row)
                return

    def _add(self, key: str, widget: QWidget, title: str) -> None:
        """Add a page."""
        self.pages.append(widget)
        self.stack.addWidget(widget)
        self.entries[key] = (title, widget)
        self._watch_tables(widget)
