"""The dialogs that pick items by their tags: narrowing a case, exporting tagged items, and choosing tags."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QCheckBox, QComboBox, QDialog, QDialogButtonBox, QLabel, QListWidget, QListWidgetItem, QVBoxLayout, QWidget

from teamsleuth import derive, narrow
from teamsleuth.gui.tagging import NAME_ROLE

from teamsleuth.gui.dialogcase import LIST_HEIGHT
from teamsleuth.gui.dialogreport import DERIVE_DIALOG_WIDTH
from teamsleuth.gui.fonts import scaled

if TYPE_CHECKING:
    from teamsleuth.gui.tagging import TagStore
    from teamsleuth.teamsbase import TeamsCase


NARROW_EXTRA_WIDTH = 120
MATCH_MODES =("Items with any of the ticked tags", "Items with all of the ticked tags")
EXPORT_INTRO = "Writes a new case file that contains only the items that carry the ticked tags. The case that is open now is not changed."
EXPORT_NOTE = "No source files are embedded in the new case, so views that read the original files (hex view, cached bodies, log text) are empty for the recipient."
NARROW_TITLE = "Remove items from the case"
NARROW_INTRO = (
    "The items below are taken out of <b>this case</b>, to narrow it to what matters to the investigation. "
    "The evidence they were read from is <b>not touched</b>: the folders and files on disk stay exactly as they are."
)
NARROW_REPEATS = "Also remove other rows that only repeat the removed items (timeline, reactions, notifications, links, files, …)"
NARROW_RECORDS = "Also remove raw records that mention the removed items, when no item that stays is built from them"
NARROW_CACHE = "Also remove cached web pages that name a removed conversation, or a removed message with its conversation"
NARROW_LOGS = "Also remove the log files that name them (a whole file goes, with every other line in it, and the log events made from it)"
NARROW_UNREAD = "{count:,} cached page(s) or log file(s) could not be read now, so they were not looked in and may name removed items."
NARROW_EMBEDDED ="Remove the embedded source files from the case file (they hold the removed items too, and a case with none cannot show them)"
NARROW_COPY = "Keep a copy of the case file as it is now, beside it (it still holds everything)"
NARROW_UNSAVED = "This case has not been saved yet, so the removal changes only the case that is open. Save it afterwards to keep the narrowed case."
NARROW_LEFT = (
    "<b>Still mentioning removed items, and kept:</b> {rows}. These repeat the text or the IDs of removed items. "
    "Pick them too if they should go as well."
)
NARROW_SHARED = "{count:,} raw record(s) are also used by items that stay, so they are kept: they hold the removed items as well."
NARROW_LOST = "{count:,} item(s) that stay lose their link to a raw record that is removed."
NARROW_EMBEDDED_KEPT = "<b>The embedded source files are kept</b> and still hold the removed items. A case file shared as it is will show them."
NARROW_BUTTON = "Remove from the case"


class NarrowDialog(QDialog):
    def __init__(self, parent: QWidget | None, analysis: narrow.Analysis, saved: bool, embedded: bool) -> None:
        """Build the dialog that shows what removing the picked items takes out of the case."""
        super().__init__(parent)
        self.setWindowTitle(NARROW_TITLE)
        self.setMinimumWidth(scaled(DERIVE_DIALOG_WIDTH + NARROW_EXTRA_WIDTH))
        self.narrowing: narrow.Narrowing | None
        self.analysis, self.narrowing, self.saved, self.embedded = analysis, None, saved, embedded
        self.preview = QLabel()
        self.preview.setTextFormat(Qt.TextFormat.RichText)
        self.preview.setWordWrap(True)
        self.left = QLabel()
        self.left.setTextFormat(Qt.TextFormat.RichText)
        self.left.setWordWrap(True)
        self.repeats = QCheckBox(NARROW_REPEATS)
        self.repeats.setChecked(True)
        self.records = QCheckBox(NARROW_RECORDS)
        self.records.setChecked(True)
        self.cache = QCheckBox(NARROW_CACHE)
        self.cache.setChecked(True)
        self.logs = QCheckBox(NARROW_LOGS)
        self.files = QCheckBox(NARROW_EMBEDDED)
        self.files.setChecked(True)
        self.copy = QCheckBox(NARROW_COPY)
        self.copy.setChecked(True)
        self.cache.setVisible(bool(analysis.cache_hits))
        self.logs.setVisible(bool(analysis.log_hits))
        self.files.setVisible(saved and embedded)
        self.copy.setVisible(saved)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText(NARROW_BUTTON)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        intro = QLabel(NARROW_INTRO)
        intro.setWordWrap(True)
        layout.addWidget(intro)
        layout.addWidget(self.preview)
        for box in (self.repeats, self.records, self.cache, self.logs, self.files, self.copy):
            layout.addWidget(box)
            box.toggled.connect(self._update)
        if not saved:
            unsaved = QLabel(NARROW_UNSAVED)
            unsaved.setWordWrap(True)
            layout.addWidget(unsaved)
        layout.addWidget(self.left)
        layout.addWidget(self.buttons)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setAutoDefault(False)
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setDefault(True)
        self._update()

    def drop_embedded(self) -> bool:
        """Tell whether the embedded source files should be removed from the case file."""
        return self.saved and self.embedded and self.files.isChecked()

    def keep_copy(self) -> bool:
        """Tell whether to keep a copy of the case file as it is."""
        return self.saved and self.copy.isChecked()

    def _update(self, *_: object) -> None:
        """Work out and show what the removal would take out."""
        self.narrowing =narrow.decide(self.analysis, self.repeats.isChecked(), self.records.isChecked(), self.cache.isChecked(), self.logs.isChecked())
        rows = "".join(f"<tr><td>{title}</td><td align='right'>{picked:,}</td><td align='right'>{also:,}</td></tr>" for title, picked, also in self.narrowing.lines())
        self.preview.setText(
            f"<table cellpadding='3'><tr><th align='left'>Removed</th><th>Picked</th><th>Go with them</th></tr>{rows}</table>" if rows else "Nothing in the case matches what was picked."
        )
        left = ", ".join(f"{derive.TITLES[scope]} ({len(indices):,})" for scope, indices in self.narrowing.left_rows.items())
        records = len(self.narrowing.left_records)
        if records:
            left = ", ".join(filter(None, [left, f"Raw records ({records:,})"]))
        lines = [NARROW_LEFT.format(rows=left)] if left else []
        if self.narrowing.shared:
            lines.append(NARROW_SHARED.format(count=len(self.narrowing.shared)))
        if self.narrowing.lost_links:
            lines.append(NARROW_LOST.format(count=self.narrowing.lost_links))
        if self.analysis.unread:
            lines.append(NARROW_UNREAD.format(count=self.analysis.unread))
        if self.saved and self.embedded and not self.files.isChecked():
            lines.append(NARROW_EMBEDDED_KEPT)
        self.left.setText("<br><br>".join(lines))
        self.left.setVisible(bool(lines))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(self.narrowing.total()))
        self.adjustSize()


class TagPickDialog(QDialog):
    def __init__(self, parent: QWidget | None, store: TagStore, title: str, intro: str, button: str) -> None:
        """Build the dialog with a list of tags to tick and a choice of how they match."""
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(scaled(DERIVE_DIALOG_WIDTH))
        self.store = store
        self.tag_list = QListWidget()
        self.tag_list.setFixedHeight(scaled(LIST_HEIGHT))
        for name in store.names:
            item = QListWidgetItem(f"{name}  ({store.count(name):,} {'item' if store.count(name) == 1 else 'items'})")
            item.setData(NAME_ROLE, name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if name in store.selected else Qt.CheckState.Unchecked)
            self.tag_list.addItem(item)
        self.match = QComboBox()
        self.match.addItems(MATCH_MODES)
        self.match.setCurrentIndex(int(store.match_all))
        self.count = QLabel()
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText(button)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        label = QLabel(intro)
        label.setWordWrap(True)
        layout.addWidget(label)
        layout.addWidget(self.tag_list)
        layout.addWidget(self.match)
        layout.addWidget(self.count)
        layout.addWidget(self.buttons)
        self.tag_list.itemChanged.connect(self._update)
        self.match.currentIndexChanged.connect(self._update)
        self._update()

    def names(self) -> list[str]:
        """Give the ticked tags."""
        items = [self.tag_list.item(number) for number in range(self.tag_list.count())]
        return [item.data(NAME_ROLE) for item in items if item.checkState() == Qt.CheckState.Checked]

    def match_all(self) -> bool:
        """Tell whether an item must carry all the ticked tags."""
        return self.match.currentIndex() == 1

    def keys(self) -> set[str]:
        """Give the keys of the items that match the ticked tags."""
        return derive.matching_keys(self.store.items, self.names(), self.match_all())

    def _update(self, *_: object) -> None:
        """Show how many items match."""
        found = len(self.keys())
        self.count.setText(f"{found:,} {'item carries' if found == 1 else 'items carry'} the ticked tags." if found else "No items carry the ticked tags.")
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(found))


class DeriveDialog(QDialog):
    def __init__(self, parent: QWidget | None, store: TagStore, case: TeamsCase) -> None:
        """Build the dialog that shows what exporting the tagged items puts in a new case."""
        super().__init__(parent)
        self.setWindowTitle("Export tagged items to a new case")
        self.setMinimumWidth(scaled(DERIVE_DIALOG_WIDTH))
        self.store, self.case = store, case
        self.sizes = derive.sizes(case)
        self.plan: derive.Plan | None = None
        self.tag_list = QListWidget()
        self.tag_list.setFixedHeight(scaled(LIST_HEIGHT))
        for name in store.names:
            item = QListWidgetItem(f"{name}  ({store.count(name):,} {'item' if store.count(name) == 1 else 'items'})")
            item.setData(NAME_ROLE, name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if name in store.selected else Qt.CheckState.Unchecked)
            self.tag_list.addItem(item)
        self.match = QComboBox()
        self.match.addItems(MATCH_MODES)
        self.match.setCurrentIndex(int(store.match_all))
        self.messages = QCheckBox("Also include the messages of the exported conversations")
        self.records = QCheckBox("Include the raw records the exported items were built from (they can hold other items too)")
        self.preview = QLabel()
        self.preview.setTextFormat(Qt.TextFormat.RichText)
        self.preview.setWordWrap(True)
        self.notes = QLabel(EXPORT_NOTE)
        self.notes.setWordWrap(True)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Choose where to save…")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        intro_label = QLabel(EXPORT_INTRO)
        intro_label.setWordWrap(True)
        layout.addWidget(intro_label)
        layout.addWidget(self.tag_list)
        layout.addWidget(self.match)
        layout.addWidget(self.messages)
        layout.addWidget(self.records)
        layout.addWidget(self.preview)
        layout.addWidget(self.notes)
        layout.addWidget(self.buttons)
        self.tag_list.itemChanged.connect(self._update)
        self.match.currentIndexChanged.connect(self._update)
        self.messages.toggled.connect(self._update)
        self.records.toggled.connect(self._update)
        self._update()

    def names(self) -> list[str]:
        """Give the ticked tags."""
        items = [self.tag_list.item(number) for number in range(self.tag_list.count())]
        return [item.data(NAME_ROLE) for item in items if item.checkState() == Qt.CheckState.Checked]

    def match_all(self) -> bool:
        """Tell whether an item must carry all the ticked tags."""
        return self.match.currentIndex() == 1

    def _update(self, *_: object) -> None:
        """Work out and show what would be exported."""
        names = self.names()
        keys = derive.matching_keys(self.store.items, names, self.match_all())
        self.plan = derive.plan(self.case, keys, self.messages.isChecked(), self.records.isChecked())
        lines = self.plan.lines(self.sizes)
        rows = "".join(f"<tr><td>{title}</td><td align='right'>{picked:,}</td><td align='right'>{extra:,}</td></tr>" for title, picked, extra in lines)
        self.preview.setText(
            f"<table cellpadding='3'><tr><th align='left'>Exported</th><th>Tagged</th><th>Also included</th></tr>{rows}</table>"
            if lines
            else "No items carry the ticked tags."
        )
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(self.plan.total()))
