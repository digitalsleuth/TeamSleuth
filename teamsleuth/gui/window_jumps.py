"""The part of the main window that jumps from an item to related items, such as its message or its raw record."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import QUrl
from PyQt6.QtWidgets import QMenu, QMessageBox

from teamsleuth import derive, links, notifications, profiles, timelinelinks
from teamsleuth.aliases import Row
from teamsleuth.gui import jump, views
from teamsleuth.gui.dialogs import HexDialog
from teamsleuth.util import tail_path
from teamsleuth.gui.windowconst import HIDDEN_ITEM, LABEL_PARTS, RECORD_MENU_WIDTH, TAG_ENTRIES, MixinBase

if TYPE_CHECKING:
    from teamsleuth.idb import IdbRecord


class JumpsMixin(MixinBase):
    def _file_menu(self, menu: QMenu, row: Row) -> None:
        """Add entries that show everything from the source files of a row."""
        found = links.row_files(row)
        if not found:
            return
        target = menu.addMenu("Show everything from a source file") if len(found) > 1 else menu
        for source, name in found:
            text = f"{name}  —  {tail_path(source, LABEL_PARTS)}" if len(found) > 1 else f"Show everything from {name}"
            target.addAction(text).triggered.connect(lambda _=False, chosen=(source, name): self.show_file(chosen))

    def _timeline_menu(self, menu: QMenu, row: Row) -> None:
        """Add the jumps from a timeline entry to its source item, conversation and raw records."""
        lists = derive.collections(self.case)
        source = timelinelinks.source_of(lists, row)
        raw_at = self._raw_positions(lists)
        records = [record for record in links.row_records(row) if id(record) in raw_at]
        conversation = timelinelinks.conversation_of(lists, row, source)
        if not (source or conversation or records):
            return
        menu.addSeparator()
        if source:
            position, scope = source
            jump.action(menu, jump.text(scope), lambda: self._show_row(scope, position))
        if source and source[1] == "messages":
            jump.action(menu, jump.CONVERSATION_TEXT, lambda: self._jump_to_message(self.case.messages[source[0]]))
        elif conversation is not None and not (source and source[1] == "conversations"):
            jump.action(menu, jump.CONVERSATION_TEXT, lambda: self._show_conversation(conversation))
        self._raw_jumps(menu, records, raw_at)

    def _raw_positions(self, lists: Mapping[str, Sequence[Any]]) -> dict[int, int]:
        """Map each raw record to its position."""
        return {id(record): number for number, record in enumerate(lists[derive.RAW])}

    def _raw_jumps(self, menu: QMenu, records: Sequence[IdbRecord], raw_at: Mapping[int, int]) -> None:
        """Add the jumps to raw records."""
        if len(records) == 1:
            jump.action(menu, jump.RAW_TEXT, lambda: self._goto("raw", raw_at[id(records[0])]))
        elif records:
            more = menu.addMenu(jump.RAW_TEXT)
            for record in records:
                jump.action(more, f"{record.database} / {record.store} / {record.key_text}"[:RECORD_MENU_WIDTH].replace("&", "&&"), lambda record=record: self._goto("raw", raw_at[id(record)]))

    def _tokens_menu(self, menu: QMenu, row: Row) -> None:
        """Add the jumps from a token to its raw records and log lines."""
        raw_at = self._raw_positions(derive.collections(self.case))
        records = [record for record in links.row_records(row) if id(record) in raw_at]
        logs_at = {item["path"]: number for number, item in enumerate(self.case.log_files)}
        entries = [place for place in row["places"] if place.get("log_path") in logs_at]
        if not (records or entries):
            return
        menu.addSeparator()
        self._raw_jumps(menu, records, raw_at)
        if len(entries) == 1:
            jump.action(menu, jump.text("log_files", jump.LOG_LINE), lambda: self._goto("log_files", logs_at[entries[0]["log_path"]], entries[0]["line"]))
        elif entries:
            more = menu.addMenu(jump.text("log_files", jump.LOG_LINE))
            for place in entries:
                jump.action(more, f"{place['source'].split(' / ', 1)[-1]}, {place['key']}"[:RECORD_MENU_WIDTH].replace("&", "&&"), lambda place=place: self._goto("log_files", logs_at[place["log_path"]], place["line"]))

    def _show_conversation(self, conversation: Row) -> None:
        """Show a conversation on the Conversations page."""
        self.show_file(None)
        page = self.scoped["conversations"]
        same = [number for number, row in enumerate(page.model.rows) if row["id"] == conversation["id"] and row.get("profile") == conversation.get("profile")]
        self._select(page)
        if not same or not page.reveal(min(same, key=lambda number: views.best_version(page.model.rows[number]))):
            QMessageBox.information(self, "Jump to Conversation", HIDDEN_ITEM)

    def _jump_from_link(self, row: Row) -> None:
        """Jump from a link to the message it was shared in."""
        found = [message for message in self.case.messages if (message["conversation_id"], message["id"], message.get("profile")) == (row["conversation_id"], row["message_id"], row.get("profile"))]
        if not found:
            QMessageBox.information(self, "Jump to conversation", "The message this link was shared in is not in this case.")
            return
        self._jump_to_message(next((message for message in found if message["rec"] is row["rec"]), min(found, key=views.best_version)))

    def _jump_from_meeting(self, row: Row) -> None:
        """Jump from a meeting record to the message or notification it comes from."""
        if row["conversation_id"] == notifications.THREAD:
            number = next((number for number, item in enumerate(self.case.notifications) if item["notice_id"] == row["message_id"] and item.get(profiles.PROFILE) == row.get(profiles.PROFILE)), None)
            if number is not None:
                self._show_row("notifications", number)
                return
        found = [
            message
            for message in self.case.messages
            if message["id"] == row["message_id"] and message["conversation_id"] == row["conversation_id"] and message.get("profile") == row.get("profile")
        ]
        if not found:
            QMessageBox.information(self, "Jump to conversation", "This meeting record does not come from a chat message that can be shown in a conversation.")
            return
        self._jump_to_message(next((message for message in found if message["rec"] is row["rec"]), found[0]))

    def _goto(self, scope: str, index: int, target: Any = None) -> None:
        """Show an item, and a place in it, on the page of its scope."""
        entry = self.entries.get(TAG_ENTRIES.get(scope, scope))
        if entry:
            self._select(entry[1])
            if entry[1].reveal(index) is False:
                QMessageBox.information(self, "Show item", HIDDEN_ITEM)
            if target is not None:
                entry[1].reveal_target(target)

    def _show_row(self, scope: str, number: int) -> None:
        """Show a row of a scoped page."""
        self.show_file(None)
        self._select(self.scoped[scope])
        if not self.scoped[scope].reveal(number):
            QMessageBox.information(self, "Show item", HIDDEN_ITEM)

    def _show_in_messages(self, number: int) -> None:
        """Show a message on the Messages page."""
        self._show_row("messages", number)

    def _from_notification(self, row: Row, show: Callable[[Row], Any]) -> None:
        """Find the message a notification points to and show it."""
        message = views.original_message(self.case.messages, row)
        if message is None:
            QMessageBox.information(self, "Original message", "The message this notification points to is not in this case.")
            return
        show(message)

    def _jump_to_message(self, message: Row) -> None:
        """Show a message in its conversation."""
        self.show_file(None)
        page = self.scoped["conversations"]
        found = [number for number, row in enumerate(page.model.rows) if row["id"] == message["conversation_id"] and row.get("profile") == message.get("profile")]
        if not found:
            QMessageBox.information(
                self,
                "Jump to conversation",
                f"This message cannot be shown in Conversations: the data holds no conversation record for it.\n\nConversation ID: {message['conversation_id'] or '(none)'}",
            )
            return
        self._select(page)
        if not page.show_message(min(found, key=lambda number: views.best_version(page.model.rows[number])), message):
            QMessageBox.information(self, "Jump to conversation", HIDDEN_ITEM)

    def _follow_link(self, url: QUrl) -> None:
        """Open what an internal link in a page points to."""
        scope, _, value = links.parts(url.toString())
        if scope == links.FILE_SCOPE:
            HexDialog(self, value).exec()
            return
        if scope == links.SOURCES_SCOPE:
            self._select(self.sources_page)
            return
        if scope == links.TOKENS_SCOPE:
            self._select(self.entries["tokens"][1])
            return
        scope, description, predicate = links.selection(url.toString())
        entry = self.entries.get(scope)
        if entry:
            self.show_file(None)
            self._select(entry[1])
            entry[1].show_only(predicate, description)

    def _open_search(self) -> None:
        """Show the Search page with the search box focused."""
        entry = self.entries.get("search")
        if entry and not self.worker:
            self._select(entry[1])
            entry[1].focus_search()
