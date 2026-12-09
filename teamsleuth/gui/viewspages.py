"""Builds the table pages of the case, with their details, banners and PDF exports, and the Conversations page."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Collection, Mapping
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import QModelIndex, QPoint, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import QApplication, QMenu, QPushButton, QSplitter, QTextBrowser

from teamsleuth import columns as cols, credentials, downloads, firefox, logevents, roster, tokens, visits, whiteboard, zone
from teamsleuth.aliases import Row, Rows
from teamsleuth.casefile import MISSING_NOT_COLLECTED_KEY
from teamsleuth.gui.boardview import open_board
from teamsleuth.gui.imagelinks import ImageLinks
from teamsleuth.gui.infostrip import InfoStrip
from teamsleuth.gui.pages import TablePage, bubble_resources
from teamsleuth.gui.rangebar import SpanDialog
from teamsleuth.idb import CURRENT, UNVERIFIED
from teamsleuth.profiles import PROFILE
from teamsleuth.render import FOCUS_ANCHOR, MESSAGE_LINK, Colors, TRANSCRIPT_LIMIT, conversation_details, download_details, esc, link_details, message_details, missing_details, notification_details, sync_details, transcript_html, visit_details
from teamsleuth.teams import build_directory, teams_records

from teamsleuth.gui.viewsbase import best_version, detail_for, original_message, with_source
from teamsleuth.gui.viewscache import CachePage, IMAGE_LIMIT, ask_body_search, cache_body, cache_detail, save_cache_bodies
from teamsleuth.gui.viewspdf import PDF_SPAN_END, PDF_SPAN_START, export_pdfs, in_span, one_per_conversation, span_name, time_span, wire_pdf_button

if TYPE_CHECKING:
    from teamsleuth.teamsbase import TeamsCase

MESSAGE_JUMP_TEXT = "Jump to this message in Messages"
MISSING_TITLE = "Index traces, not messages."
MISSING_INFO = (
    "Each row is a message thread that leftover index entries still name, although neither its record nor any of its messages was found in this case. "
    "No message text is recovered, and the entries do not show why the data is gone."
)
MISSING_BANNER_NAME = "missing_banner"
LINKS_TITLE = "Links that were shared, not links that were visited."
LINKS_INFO = (
    "Each row comes from a chat’s list of shared items, a cached message, or both. "
    "“Download record” is filled in only where the Teams desktop app’s own download history matches. An empty cell does not show that a link or file was never opened or downloaded."
)
DOWNLOADS_TITLE = "Downloads recorded by the Teams desktop app’s own browser."
DOWNLOADS_INFO = (
    "Downloads and visits made in a web browser are not here. "
    "A match with a shared item needs the same file ID or the same address, never just the same file name."
)
VISITS_TITLE = "Page visits recorded by the Teams desktop app’s own browser."
VISITS_INFO = (
    "Many are pages the app loads by itself, so a visit does not show that a person opened the page. "
    "Visits made in a web browser are not here."
)
TIMELINE_TIME = "Time (UTC)"
RANGE_COLUMNS = {
    "timeline": TIMELINE_TIME,
    "conversations": "Last message (UTC)",
    "messages": "Time (UTC)",
    "notifications": "Time (UTC)",
    "calendar": "Start (UTC)",
    "meetings": "Time (UTC)",
    "calls": "Start (UTC)",
    "files": "Time (UTC)",
    "links": "Time (UTC)",
    "downloads": "Started (UTC)",
    "whiteboards": "Time (UTC)",
}
WHITEBOARD_TITLE = "Microsoft Whiteboard boards: from .whiteboard files the folder search reached, and boards a browser cached."
BOARD_BUTTON = "Board view…"
BOARD_TIP = "Draw the board of the selected row from its stored data, and step through its stored edits."
WHITEBOARD_INFO = (
    "Each board has a <b>Board</b> row, a row for each <b>item on the board</b> as it was stored, and a row for each <b>stored edit</b>. "
    "Edits are listed one change at a time, so typing shows as a run of rows, with the text before each change; text later removed from an item can be found there. "
    "<b>Later edit (not applied)</b> rows came after the stored board was made and are not part of the items shown. "
    "An item’s time is its edit stamp, written by the editing computer’s clock, which can be off from the server’s; an edit’s time is the server’s. "
    "Item kinds (sticky note, text, shape) are told apart by the parts each holds; other kinds show as Other item. "
    "An editor that joined before the stored messages begin is named only by a client ID."
)
TOKENS_TITLE = "Readable sign-in tokens in this case, one row for each distinct token."
TOKENS_NONE = "No readable sign-in token was found in this case."
LOOP_TITLE = "Text from Loop documents that Teams cached, such as what was typed in a chat’s Notes tab."
LOOP_INFO = (
    "Each row is the text as the cached copy holds it, which may be older than the document is now. "
    "<b>The time a cache entry was written does not date its text:</b> compare the newest server time in the copy, which can be hours earlier; edits made after it are not in the copy. "
    "Authors and author times are as the document stores them. An author time can be a rounded value (such as a whole five minutes) and earlier than the server's record of an edit to the same text. "
    "Documents holding no text are not listed. Only running text is read: task lists, tables and other parts of a document are not (see Raw records)."
)
SYNC_TITLE = "What Teams stored about syncing each conversation, as stored."
SYNC_INFO = (
    "In the data this was tested on, messages older than the stored window start or retention horizon were often still cached, "
    "so these values do not show what the cache holds or what is missing from it."
)
LOG_EVENTS_TITLE = "Selected lines from the Teams desktop app’s logs, as the log words them."
CARDS_TITLE = "Adaptive cards that Teams cached."
CARDS_INFO = (
    "An adaptive card is a small, structured piece of content, such as a poll, a form, an approval request or a notification, that an app, a bot or a workflow puts into a chat or channel. "
    "It is written as data, and Teams draws it as text, pictures, buttons and input fields. "
    "Each row is a card Teams kept: its visible text, the links in it, when it was created and last used, its conversation, and the message ID in the card’s key (that message is not necessarily cached)."
)
PDF_SPAN_NOTE = "Only messages from {first} to {last} ({zone})"
PDF_SELECTED_NOTE = "Only the {count:,} selected messages of {total:,}"
PDF_SELECTED_NAME = "selected messages"
PDF_SELECTED_AUDIT = "{count:,} selected message(s)"
PDF_SELECTED_MENU = "Export selected messages as PDF…"


def build_table_pages(case: TeamsCase, actions: Mapping[str, Any], start_task: Callable[..., Any], tags: Any = None) -> dict[str, tuple[str, TablePage]]:
    """Build the table page of each kind of item in the case, by the name of its table."""
    by_conversation: defaultdict[tuple[Any, Any], Rows] = defaultdict(list)
    for message in case.messages:
        by_conversation[(message.get("profile"), message["conversation_id"])].append(message)
    image_links: dict[Any, ImageLinks] = {}

    def links_for(row: Row) -> ImageLinks:
        """Give the image links of the user a row belongs to."""
        user = row.get("profile")
        if user not in image_links:
            mine = SimpleNamespace(cache_entries=[item for item in case.cache_entries if item.get("profile") == user], messages=[item for item in case.messages if item.get("profile") == user])
            image_links[user] = ImageLinks(mine, lambda entry: cache_body(entry, IMAGE_LIMIT)[1])  # type: ignore[arg-type]
        return image_links[user]

    def all_resources(html: str) -> dict[str, Any]:
        """Give the images that a page of HTML needs, from every user."""
        return {name: image for links in image_links.values() for name, image in links.resources(html).items()}

    directories: dict[Any, Any] = {}
    numbers = {id(message): number for number, message in enumerate(case.messages)}

    def directory_for(user: Any) -> Any:
        """Give the directory of people of a user."""
        if not case.accounts.get(user):
            return case.directory
        if user not in directories:
            paths = set(case.accounts[user]["dumps"])
            directories[user] = build_directory(teams_records([dump for dump in case.dumps if dump.path in paths]), case.accounts[user]["me"])
        return directories[user]

    def transcript(row: Row, colors: Colors, limit: int = TRANSCRIPT_LIMIT, focus: Any = None, link: Callable[[Row], str] | None = None, only: Collection[int] | None = None, note: str = "") -> str:
        """Write the transcript of a conversation as HTML, optionally with only some messages."""
        user = row.get("profile")
        messages = by_conversation.get((user, row["id"]), [])
        if only is not None:
            messages = [message for message in messages if id(message) in only]
        return transcript_html(
            messages,
            f"{row['title']} — from “{user}”" if user else row["title"],
            colors,
            limit,
            me=case.accounts.get(user, {}).get("me", case.directory.me),  # type: ignore[arg-type]
            conversation_id=row["id"],
            label=case.directory.label,
            images=links_for(row).resolver(),
            focus=focus,
            link=link,
            note=note,
        )

    def export_pdf(rows: Rows) -> None:
        """Export the selected conversations as PDF files, within a range of dates if asked."""
        parent, rows = QApplication.activeWindow(), one_per_conversation(rows)
        if not rows:
            return
        everything = [message for row in rows for message in by_conversation.get((row.get("profile"), row["id"]), [])]
        dialog = SpanDialog(parent, lambda: time_span(everything), lambda first, last: (sum(in_span(message, first, last) for message in everything), len(everything)))
        if not dialog.exec():
            return
        first, last = dialog.bounds()
        if not (first or last):
            export_pdfs(parent, rows, lambda row, colors: transcript(row, colors, 0), all_resources)
            return
        wanted = (zone.to_utc(first) if first else "", zone.to_utc(last) if last else "")
        found = {(row.get("profile"), row["id"]): {id(message) for message in by_conversation.get((row.get("profile"), row["id"]), []) if in_span(message, *wanted)} for row in rows}
        text = PDF_SPAN_NOTE.format(first=first or PDF_SPAN_START, last=last or PDF_SPAN_END, zone=zone.suffix())

        def only_in_range(row: Row, colors: Colors) -> str | None:
            """Write the transcript of the messages in the range, or None if there are none."""
            ids = found[(row.get("profile"), row["id"])]
            return transcript(row, colors, 0, only=ids, note=f"{text}: {len(ids):,} of {len(by_conversation.get((row.get('profile'), row['id']), [])):,} messages") if ids else None

        export_pdfs(parent, rows, only_in_range, all_resources, span_name(first, last), text)

    def export_messages_pdf(messages: Rows) -> None:
        """Export the selected messages, with their conversations, as PDF files."""
        parent = QApplication.activeWindow()
        chosen: dict[tuple[Any, Any], set[int]] = {}
        for message in messages:
            chosen.setdefault((message.get(PROFILE), message["conversation_id"]), set()).add(id(message))
        rows: Rows = []
        for (user, identifier), ids in chosen.items():
            known = [row for row in case.conversations if row["id"] == identifier and row.get(PROFILE) == user]
            rows.append(min(known, key=best_version) if known else {"id": identifier, "title": identifier, "profile": user, "state": CURRENT})
        if not rows:
            return

        def only_selected(row: Row, colors: Colors) -> str:
            """Write the transcript of the selected messages of a conversation."""
            ids = chosen[(row.get(PROFILE), row["id"])]
            total = len(by_conversation.get((row.get(PROFILE), row["id"]), []))
            return transcript(row, colors, 0, only=ids, note=PDF_SELECTED_NOTE.format(count=len(ids), total=total))

        export_pdfs(parent, rows, only_selected, all_resources, PDF_SELECTED_NAME, PDF_SELECTED_AUDIT.format(count=len(messages)))

    pages: dict[str, tuple[str, TablePage]] = {}
    for attribute, title, columns in cols.TABLES:
        columns, layout_key = with_source(case.accounts, columns, attribute)
        kwargs: dict[str, Any] = {"detail": detail_for(columns), "layout_key": layout_key}
        if attribute == "messages":
            kwargs["multi_actions"] = [(PDF_SELECTED_MENU, export_messages_pdf)]

            def message_detail(row: Row, colors: Colors, columns: Any = columns) -> tuple[str, dict[str, Any]]:
                """Build the details of a message, with the images it needs."""
                links = links_for(row)
                html = message_details(row, columns, colors, case.directory.label, links.resolver(), links.candidates_html(row, colors))
                return html, links.resources(html)

            kwargs["detail"] = message_detail
        elif attribute == "notifications":
            kwargs["detail"] = lambda row, colors, columns=columns: notification_details(row, columns, original_message(case.messages, row), colors)
        elif attribute == "missing_threads":
            kwargs.update(detail=lambda row, colors, columns=columns: missing_details(row, columns, colors), stateful=False)
        elif attribute == "links":
            kwargs["detail"] = lambda row, colors, columns=columns: link_details(row, columns, colors)
        elif attribute == "downloads":
            kwargs.update(detail=lambda row, colors, columns=columns: download_details(row, columns, colors), stateful=False)
        elif attribute == "app_visits":
            kwargs.update(detail=lambda row, colors, columns=columns: visit_details(row, columns, colors), stateful=False)
        elif attribute == "log_events":
            kwargs["stateful"] = False
        elif attribute == "whiteboards":
            board_button = QPushButton(BOARD_BUTTON)
            board_button.setToolTip(BOARD_TIP)
            kwargs.update(stateful=False, extra_widgets=[board_button])
        elif attribute == "sync_history":
            kwargs["detail"] = lambda row, colors, columns=columns: sync_details(row, columns, colors)
        elif attribute == "tokens":
            kwargs.update(detail=tokens.detail_html, stateful=False)
        elif attribute == "conversations":

            def shown_transcript(row: Row, colors: Colors, focus: Any = None) -> tuple[str, dict[str, Any]]:
                """Build the transcript of a conversation, with a link on each message and the images it needs."""
                html = transcript(row, colors, focus=focus, link=lambda message: f"{MESSAGE_LINK}{numbers[id(message)]}")
                return html, {**bubble_resources(html), **all_resources(html)}

            def conversation_info(row: Row, colors: Colors, columns: Any = columns) -> str:
                """Build the overview of who took part in a conversation."""
                user = row.get("profile")
                record = row.get("rec")
                found = roster.overview(
                    record.value if record is not None and isinstance(record.value, dict) else {},
                    [message for message in by_conversation.get((user, row["id"]), []) if message["state"] != UNVERIFIED],
                    directory_for(user).name,
                    case.accounts.get(user, {}).get("me", case.directory.me),  # type: ignore[arg-type]
                )
                return conversation_details(row, columns, found, colors)

            pdf_button = QPushButton("Export PDF…")
            kwargs.update(
                info=conversation_info,
                detail=shown_transcript,
                orientation=Qt.Orientation.Horizontal,
                extra_widgets=[pdf_button],
                multi_actions=[("Export selected as PDF…", export_pdf)],
            )
        elif attribute == "cache_entries":
            find = QPushButton("Search bodies…")
            kwargs.update(
                detail=lambda row, colors: cache_detail(row, colors, links_for(row)),
                extra_widgets=[find],
                multi_actions=[
                    ("Save body as stored…", lambda rows: save_cache_bodies(rows, False, start_task)),
                    ("Save body decoded…", lambda rows: save_cache_bodies(rows, True, start_task)),
                ],
            )
        if attribute in actions:
            kwargs["actions"] = actions[attribute]
        page = PAGE_CLASSES.get(attribute, TablePage)(columns, tags=tags, tag_scope=attribute, **kwargs)
        page.set_rows(getattr(case, attribute))
        notes = case.info or {}
        banners = {
            "missing_threads": (MISSING_BANNER_NAME, MISSING_TITLE, "<br>".join(filter(None, [MISSING_INFO if case.missing_threads else "", esc(notes.get(MISSING_NOT_COLLECTED_KEY) or ""), esc(firefox.missing_note(case.dumps))])) or MISSING_INFO),
            "links": ("links_banner", LINKS_TITLE, LINKS_INFO),
            "downloads": ("downloads_banner", DOWNLOADS_TITLE, "<br>".join(filter(None, [DOWNLOADS_INFO, esc(notes.get(downloads.INFO_KEY) or "")]))),
            "app_visits": ("visits_banner", VISITS_TITLE, "<br>".join(filter(None, [VISITS_INFO, esc(notes.get(visits.INFO_KEY) or "")]))),
            "sync_history": ("sync_banner", SYNC_TITLE, SYNC_INFO),
            "loop_texts": ("loop_banner", LOOP_TITLE, LOOP_INFO),
            "whiteboards": ("whiteboard_banner", WHITEBOARD_TITLE, "<br>".join(filter(None, [WHITEBOARD_INFO, esc(notes.get(whiteboard.INFO_KEY) or "")]))),
            "log_events": ("log_events_banner", LOG_EVENTS_TITLE, esc(notes.get(logevents.INFO_KEY) or "")),
            "cards": ("cards_banner", CARDS_TITLE, CARDS_INFO),
            "tokens": ("tokens_banner", TOKENS_TITLE if case.tokens else TOKENS_NONE, tokens_info(case)),
        }
        if attribute in RANGE_COLUMNS:
            page.enable_range(RANGE_COLUMNS[attribute])
        if attribute in banners:
            page.layout().insertWidget(0, InfoStrip(banners[attribute][1], banners[attribute][2], banners[attribute][0]))
        if attribute == "conversations":
            wire_pdf_button(page, pdf_button, export_pdf)
        if attribute == "whiteboards":
            board_button.clicked.connect(lambda _=False, page=page: open_board(page.current_row(), page, case.cache_entries))
        if attribute == "cache_entries":
            find.clicked.connect(lambda _=False, page=page: ask_body_search(page, case.cache_entries, start_task))
        pages[attribute] = (title, page)
    return pages


class ConversationsPage(TablePage):
    focus: Row | None = None
    message_wanted = pyqtSignal(int)

    def __init__(self, *args: Any, info: Callable[[Row, Colors], str], **kwargs: Any) -> None:
        """Build the page with the transcript beside a table of conversations and an overview below it."""
        super().__init__(*args, **kwargs)
        self.info_html = info
        self.info = QTextBrowser()
        self.info.setOpenLinks(False)
        self.listing = QSplitter(Qt.Orientation.Vertical)
        self.splitter.insertWidget(0, self.listing)
        self.listing.addWidget(self.table)
        self.listing.addWidget(self.info)
        for splitter in (self.listing, self.splitter):
            splitter.setStretchFactor(0, 3)
            splitter.setStretchFactor(1, 2)
        self.scroller = QTimer(self)
        self.scroller.setSingleShot(True)
        self.scroller.timeout.connect(lambda: self.view.scrollToAnchor(FOCUS_ANCHOR))
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self._show_transcript_menu)

    def transcript_menu(self, position: QPoint) -> QMenu:
        """Build the context menu of the transcript, with a jump to the message under the mouse."""
        menu = self.view.createStandardContextMenu()
        link = self.view.anchorAt(position)
        if link.startswith(MESSAGE_LINK):
            action = QAction(MESSAGE_JUMP_TEXT, menu)
            action.triggered.connect(lambda _=False: self.message_wanted.emit(int(link.removeprefix(MESSAGE_LINK))))
            first = menu.actions()[0]
            menu.insertAction(first, action)
            menu.insertSeparator(first)
        return menu  # type: ignore[return-value]

    def _show_transcript_menu(self, position: QPoint) -> None:
        """Show the context menu of the transcript."""
        menu = self.transcript_menu(position)
        menu.exec(self.view.viewport().mapToGlobal(position))
        menu.deleteLater()

    def show_message(self, index: int, message: Row) -> bool:
        """Show a conversation scrolled to a message; tell whether the conversation could be shown."""
        self.focus = message
        if not self.reveal(index):
            self.focus = None
            return False
        self._selected(self.table.currentIndex())
        self.scroller.start(0)
        return True

    def clear_detail(self) -> None:
        """Clear the transcript and the overview."""
        super().clear_detail()
        self.info.clear()

    def _selected(self, index: QModelIndex, _previous: Any = None) -> None:
        """Show the transcript and the overview of the selected conversation."""
        super()._selected(index)
        if not self.detail_stale and index.isValid():
            self.info.setHtml(self.info_html(self.proxy.row_at(index), self.colors))

    def render_detail(self, row: Row) -> Any:
        """Build the transcript of a conversation, scrolled to the message in focus if it is one of its own."""
        if self.focus is not None and (self.focus.get("profile"), self.focus["conversation_id"]) != (row.get("profile"), row["id"]):
            self.focus = None
        return self.detail(row, self.colors, self.focus)  # type: ignore[call-arg, misc]


PAGE_CLASSES: dict[str, type[TablePage]] = {"conversations": ConversationsPage, "cache_entries": CachePage}


def tokens_info(case: TeamsCase) -> str:
    """Write the note under the tokens page."""
    info = tokens.NOTE.format(now=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"))
    if said := (case.info or {}).get(tokens.INFO_KEY):
        info += "<br><br>" + esc(said)
    return info + "<br><br>" + esc(credentials.NOT_CHECKED)
