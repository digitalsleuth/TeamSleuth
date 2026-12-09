"""The part of the main window that builds the pages of a case."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from PyQt6.QtWidgets import QPushButton, QTextBrowser

from teamsleuth import profiles, reading, sources
from teamsleuth.aliases import Cancel, Progress, Rows
from teamsleuth.gui import views
from teamsleuth.gui.filespage import FilesPage, LogsPage
from teamsleuth.gui.overview import OverviewBrowser, RecordStatesDialog
from teamsleuth.gui.pages import TablePage
from teamsleuth.gui.results import SearchPage, TaggedPage
from teamsleuth.render import row_details
from teamsleuth.util import human_size, tail_path
from teamsleuth.gui.windowconst import INVENTORY_COLUMNS, LABEL_PARTS, NAV_TITLES, NOT_READ_STATUS, MixinBase

if TYPE_CHECKING:
    from teamsleuth.teamsbase import TeamsCase


class PagesMixin(MixinBase):
    def _refresh_overview(self, colors: Mapping[str, str] | None = None, case: TeamsCase | None = None) -> None:
        """Rebuild the Overview and Sources pages."""
        colors, case = colors or self.colors(), case or self.case
        self.overview.setHtml(views.overview_html(case, colors))
        self.overview.set_warnings(*views.warnings_html(case, colors), colors)
        self.sources_page.setHtml(views.sources_html(case, colors))

    def _record_states(self) -> None:
        """Show the dialog that explains the record states."""
        RecordStatesDialog(self, views.legend_html(self.colors())).exec()

    def _show_case(self, case: TeamsCase) -> None:
        """Build every page of a case and show the Overview."""
        labels = {item.path: tail_path(item.rel, LABEL_PARTS) for item in case.artifacts}
        for path, user in profiles.dump_owners(case).items():
            labels[path] = f"{user} · {labels.get(path, tail_path(path, LABEL_PARTS))}"
        colors = self.colors()
        self.overview = OverviewBrowser(self._follow_link)
        self.overview.anchorClicked.connect(self._follow_link)
        self.sources_page = QTextBrowser()
        self.sources_page.setOpenLinks(False)
        self._refresh_overview(colors, case)
        self._add("overview", self.overview, NAV_TITLES["overview"])
        self._add("sources", self.sources_page, NAV_TITLES["sources"])
        message_actions = [
            ("Jump to this message in the conversation", self._jump_to_message),
            ("Open containing folder", lambda row: views.open_folder(row["rec"].source) if row.get("rec") else None),
        ]
        meeting_actions = [("Jump to this message in the conversation", self._jump_from_meeting)]
        notification_actions = [
            ("Jump to the original message in the conversation", lambda row: self._from_notification(row, self._jump_to_message)),
            ("Show the original message in Messages", lambda row: self._from_notification(row, lambda message: self._show_row("messages", next(number for number, item in enumerate(case.messages) if item is message)))),
        ]
        link_actions = [("Jump to this message in the conversation", self._jump_from_link)]
        download_actions = [("Open the folder of the History file", lambda row: views.open_folder(row["path"]))]
        pages = views.build_table_pages(case, {"messages": message_actions, "meetings": meeting_actions, "notifications": notification_actions, "links": link_actions, "downloads": download_actions}, self.run_task, self.tags)
        for attribute, (title, page) in pages.items():
            self._add(attribute, page, f"{title} ({len(getattr(case, attribute)):,})")
        pages["conversations"][1].message_wanted.connect(self._show_in_messages)
        blobs = views.blobs_page(case, self.tags)
        raw = views.RawPage(case.dumps, labels, self.tags, views.raw_choices(case), profiles.dump_owners(case))
        logs = LogsPage(case, self.run_task, self.tags)
        inventory = self._inventory(case)
        self._add("raw", raw, f"{NAV_TITLES['raw']} ({sum(len(dump.records) for dump in case.dumps):,})")
        self._add("blobs", blobs, f"{NAV_TITLES['blobs']} ({blobs.model.rowCount():,})")
        self._add("logs", logs, f"{NAV_TITLES['logs']} ({len(case.log_files)})")
        self._add("other", FilesPage(case, labels), NAV_TITLES["other"])
        self._add("inventory", inventory, f"{NAV_TITLES['inventory']} ({len(case.artifacts):,})")
        tagged = self.scoped = {attribute: page for attribute, (_, page) in pages.items()} | {"raw": raw.page, "blobs": blobs, "log_files": logs.files, "inventory": inventory}
        for scope, page in tagged.items():
            page.menu_hooks.append(self._file_menu)
            if scope == "timeline":
                page.menu_hooks.append(self._timeline_menu)
            if scope == "tokens":
                page.menu_hooks.append(self._tokens_menu)
            if scope != "inventory":
                page.menu_hooks.append(lambda menu, row, page=page: self._removal_menu(page, menu, row))  # type: ignore[misc]
        self._add("tagged", TaggedPage(self.tags, tagged, self._goto),f"{NAV_TITLES['tagged']} ({len(self.tags.items):,})")
        self._add("notes", TaggedPage(self.tags, tagged, self._goto, notes=True), f"{NAV_TITLES['notes']} ({len(self.tags.notes):,})")
        self._add("search", SearchPage(case, tagged, self.tags, self.run_task, self._goto, self._searches_changed), NAV_TITLES["search"])
        for widget in self.pages:
            if hasattr(widget, "set_colors"):
                widget.set_colors(colors)
        self._build_nav()
        self.nav.setVisible(True)
        self.hidden_sources: set[str] = set()
        self.source_note.setText("")
        self.sources_menu.menuAction().setVisible(len(case.accounts) > 1)
        self._grow()
        self._select(self.overview)
        for action in self.case_actions:
            action.setEnabled(True)
        self.remove_action.setEnabled(len(case.accounts) > 1)
        self.details_action.setEnabled(bool(self.case_path))
        self.setWindowTitle(self._title())
        self.verify_action.setEnabled(bool(self.case_path))
        embedded = sources.summary()[0]
        unread = sum(item["problem"] == reading.NOT_READ for item in case.file_problems)
        self.status.setText(
            f"Loaded {len(case.artifacts):,} artifacts — {len(case.messages):,} messages in {len(case.conversations):,} conversation records"
            + (f" — {embedded:,} source files embedded in the case" if embedded else "")
            + (NOT_READ_STATUS.format(unread) if unread else "")
        )

    def _inventory(self, case: TeamsCase) -> TablePage:
        """Build the page that lists the source files found."""
        self.hash_button = QPushButton("Compute SHA-256…")
        columns, layout_key = views.with_source(case.accounts, INVENTORY_COLUMNS, "inventory")
        page = TablePage(
            columns,
            detail=lambda row, colors: row_details(row, columns, colors),
            stateful=False,
            tags=self.tags,
            tag_scope="inventory",
            layout_key=layout_key,
            extra_widgets=[self.hash_button],
            actions=[("Open containing folder", lambda row: views.open_folder(row["path"]))],
        )
        rows: Rows = [
            {profiles.PROFILE: profiles.label_for(case, item.path), "label": item.label, "rel": item.rel, "size": item.size, "size_text": human_size(item.size), "note": item.note, "sha256": "", "path": item.path}
            for item in case.artifacts
        ]
        page.set_rows(rows)
        self.hash_button.clicked.connect(lambda: self._hash_all(page, rows))
        return page

    def _hash_all(self, page: TablePage, rows: Rows) -> None:
        """Compute the SHA-256 of every source file in the background."""

        def work(progress: Progress, cancel: Cancel) -> Rows:
            """Hash each file and fill its row."""
            files = [row for row in rows if sources.is_file(row["path"])]
            for number, row in enumerate(files, 1):
                if cancel():
                    break
                progress(f"Hashing {row['rel']}", number, len(files))
                row["sha256"] = sources.sha256(row["path"]) or "could not be read"
            return rows

        self.run_task("Hashing source files", work, lambda result: page.set_rows(result))
