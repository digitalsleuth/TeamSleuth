"""The dialogs that ask for the details of a case, its folders and users, the source files to embed, and the data sources to remove."""

from __future__ import annotations

import html
import os
import re
import stat
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import QEvent, QItemSelectionModel, Qt
from PyQt6.QtWidgets import QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QGridLayout, QHBoxLayout, QLabel, QLayout, QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from teamsleuth import casefile, discover, ldb
from teamsleuth.scheme import BAD_COLOR, text_colour
from teamsleuth.util import full_folder, human_size, norm_path, tail_path

from teamsleuth.gui.arrowicons import ICON_SIZE, upright_chevron
from teamsleuth.gui.dialogview import LOG_HEIGHT
from teamsleuth.gui.fonts import scaled

if TYPE_CHECKING:
    from teamsleuth.discover import Artifact

NOTES_HEIGHT = 90
CASE_DIALOG_WIDTH = 560
LIST_HEIGHT = 120
FOLDERS_HINT = (
    "Add the extracted folder to parse, and optionally more for the same case, for example another computer's or another user's profile. "
    "<b>The folder at the top of the list decides whose point of view the conversations are shown from</b>; select a folder and use the arrows to change the order."
)
UP_TIP = "Move the selected folder(s) up"
DOWN_TIP = "Move the selected folder(s) down"
USERS_HEADING = "<b>{folder}</b> contains {count} user folder(s). Tick the users whose Teams data you want, or search everything in the folder."
DRIVE_HEADING = "<b>{folder}</b> is a whole drive, and no user folders were found on it."
USERS_HINT = "<b>The whole folder of each ticked user is searched.</b> The note beside each name comes from a quick look in the usual places and is only a hint."
EVERYTHING_HINT = "Searching everything also covers data outside the user folders. On a large drive it can take a long time; you can cancel."
UNSAFE_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
FILE_HINT = "The Communication, Evidence and Source data tables then show only the items read from the file you pick, and the list on the left shows how many each has. An item that is also stored in other files is still included."
FILE_FOLDER_PARTS = 3
FILE_DIALOG_WIDTH = 760
EMBED_GROUPS = (
    ("IndexedDB, Local / Session Storage and LevelDB files", (discover.KIND_INDEXEDDB, ldb.KIND_LOCAL, ldb.KIND_SESSION, ldb.KIND_SERVICE_WORKER, ldb.KIND_GENERIC), True),
    ("SQLite databases, JSON and text files", (discover.KIND_SQLITE, discover.KIND_JSON, discover.KIND_TEXT), True),
    ("Log files — to read and search log text", (discover.KIND_LOG,), True),
    ("Other files — hex view and IndexedDB blob previews", (discover.KIND_OTHER,), True),
    ("Web cache — to view cached bodies (images, JSON, files)", (discover.KIND_CACHE,), False),
)
ADD_TITLE = "Add a folder to the case"
ADD_WHERE = "Ready to add: {added}<br><br>It will be added to:<br><b>{path}</b><br>A copy of the case file as it is now will be kept beside it. Items, tags and notes already in the case are kept."
ADD_EMBED = "Tick the new source files to also embed (compressed, with a SHA-256 for each). Files already embedded in the case stay as they are."
REMOVE_TITLE = "Remove a data source"
REMOVE_HEADING = "Tick the data source(s) to remove. At least one must stay. Single items cannot be removed."
REMOVE_FILES = (
    "A <b>new case file</b> is made without them: their items, raw records, embedded files, people details, and the tags and notes on their items are left out. "
    "Your current case file, its log and any earlier copies are <b>not changed or deleted</b>."
)
REMOVE_KEPT = (
    "<b>Carried over as they are, and able to mention what you remove:</b> the whole audit trail (which can hold folder paths, note text and search terms), "
    "case and report details, tag names, saved searches, and notes on other items."
)
PACK_TIP = (
    "Stores the records and tables compressed, which roughly halves the file and costs a little time when saving and opening.\n"
    "The tables can then no longer be read directly in an SQLite viewer, and versions of this program older than this option cannot open the case."
)
NOT_A_FOLDER = "{} is not a folder."
NO_PERMISSION = "{} cannot be opened with the permissions this program has now. It may need to be run as administrator."


def folder_trouble(path: str | Path) -> str:
    """Say why a path cannot be used as a folder, or give an empty text if it can."""
    try:
        return "" if stat.S_ISDIR(os.stat(path).st_mode) else NOT_A_FOLDER.format(path)
    except PermissionError:
        return NO_PERMISSION.format(path)
    except (OSError, ValueError):
        return NOT_A_FOLDER.format(path)


def reachable(path: str | Path) -> bool:
    """Tell whether a path is a folder that exists."""
    return bool(path) and os.path.isdir(path)


class PathRow(QWidget):
    def __init__(self, chooser: Callable[[str], str], parent: QWidget | None = None) -> None:
        """Build a row with a text box for a path and a Browse button that runs the chooser."""
        super().__init__(parent)
        self.chooser = chooser
        self.edit = QLineEdit()
        button = QPushButton("Browse…")
        button.clicked.connect(self._browse)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.edit, 1)
        layout.addWidget(button)

    def _browse(self) -> None:
        """Let the user choose a path and show it."""
        chosen = self.chooser(self.edit.text())
        if chosen:
            self.edit.setText(norm_path(chosen))


class CaseDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None,
        title: str,
        meta: Mapping[str, str] | None = None,
        ask_folder: bool = False,
        ask_file: bool = False,
        folder: str = "",
        directory: str = "",
        browse_from: str = "",
    ) -> None:
        """Build the dialog for the case details, with a source folder and a case file if asked."""
        super().__init__(parent)
        meta = meta or {}
        self.setWindowTitle(title)
        self.setMinimumWidth(scaled(CASE_DIALOG_WIDTH))
        self.directory = directory if reachable(directory) else ""
        self.name = QLineEdit(meta.get("name", ""))
        self.number = QLineEdit(meta.get("number", ""))
        self.examiner = QLineEdit(meta.get("examiner", ""))
        self.notes = QPlainTextEdit(meta.get("notes", ""))
        self.notes.setFixedHeight(scaled(NOTES_HEIGHT))
        form = QGridLayout()
        form.setColumnStretch(1, 1)

        def add_row(text: str, field: QWidget | QLayout) -> None:
            """Put a field on the next row of the form, with its label level with the field's first line."""
            row = form.rowCount() if form.count() else 0
            if text:
                label = QLabel(text)
                label.setMinimumHeight(self.name.sizeHint().height())
                form.addWidget(label, row, 0, Qt.AlignmentFlag.AlignTop)
            if isinstance(field, QLayout):
                form.addLayout(field, row, 1)
            else:
                form.addWidget(field, row, 1)

        add_row("Case name", self.name)
        add_row("Case number", self.number)
        add_row("Examiner", self.examiner)
        add_row("Notes", self.notes)
        self.folders: QListWidget | None
        self.file: PathRow | None
        self.folders = self.file = None
        if ask_folder:
            self.browse_from = browse_from
            self.folders = QListWidget()
            self.folders.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
            self.folders.setFixedHeight(scaled(LIST_HEIGHT))
            if reachable(folder):
                self.folders.addItem(norm_path(folder))
            add, self.remove_button = QPushButton("Add folder…"), QPushButton("Remove")
            self.up_button, self.down_button = QPushButton(), QPushButton()
            add.clicked.connect(self._add_folder)
            self.remove_button.clicked.connect(self._remove_folder)
            self.up_button.clicked.connect(lambda _=False: self._move(-1))
            self.down_button.clicked.connect(lambda _=False: self._move(1))
            self.up_button.setToolTip(UP_TIP)
            self.down_button.setToolTip(DOWN_TIP)
            self._draw_arrows()
            side = QVBoxLayout()
            for widget in (add, self.remove_button, self.up_button, self.down_button):
                side.addWidget(widget)
            side.addStretch(1)
            listed = QHBoxLayout()
            listed.addWidget(self.folders, 1)
            listed.addLayout(side)
            add_row("Source folders", listed)
            self.folders_hint = QLabel(FOLDERS_HINT)
            self.folders_hint.setWordWrap(True)
            self.folders_hint.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            add_row("", self.folders_hint)
            self.folders.itemSelectionChanged.connect(self._update_buttons)
            self._update_buttons()
        if ask_file:
            self.file = PathRow(lambda start: QFileDialog.getSaveFileName(self, "Save case file", start or directory, f"Teams case (*{casefile.EXTENSION})")[0])
            self.file_edited = False
            self.file.edit.textEdited.connect(lambda _: setattr(self, "file_edited", True))
            self.name.textChanged.connect(self._suggest)
            add_row("Case file", self.file)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.buttons)
        for edit in (self.name, self.file.edit if self.file else self.name):
            edit.textChanged.connect(self._validate)
        self._validate()
        self._fit(CASE_DIALOG_WIDTH)

    def _fit(self, width: int) -> None:
        """Make the dialog as tall as its wrapped text needs at a width, and no taller."""
        layout = self.layout()
        if layout is not None and layout.hasHeightForWidth():
            self.resize(width, layout.totalHeightForWidth(width))

    def _draw_arrows(self) -> None:
        """Draw the up and down arrows in the colours of the palette."""
        for button, up in ((self.up_button, True), (self.down_button, False)):
            button.setIcon(upright_chevron(up, self.palette()))
            button.setIconSize(ICON_SIZE)

    def changeEvent(self, event: QEvent | None) -> None:
        """Draw the arrows again when the palette changes."""
        super().changeEvent(event)
        if event is not None and event.type() == QEvent.Type.PaletteChange and self.folders is not None:
            self._draw_arrows()

    def _update_buttons(self) -> None:
        """Enable Remove and the arrows only when they can do something with the selected folders."""
        rows = sorted(self.folders.row(item) for item in self.folders.selectedItems())
        self.remove_button.setEnabled(bool(rows))
        self.up_button.setEnabled(bool(rows) and rows[0] > 0)
        self.down_button.setEnabled(bool(rows) and rows[-1] < self.folders.count() - 1)

    def _move(self, step: int) -> None:
        """Move the selected folders one place up (-1) or down (1), keeping them selected."""
        rows = sorted((self.folders.row(item) for item in self.folders.selectedItems()), reverse=step > 0)
        if not rows or not 0 <= rows[0] + step < self.folders.count():
            return
        for row in rows:
            self.folders.insertItem(row + step, self.folders.takeItem(row))
        self.folders.clearSelection()
        for row in rows:
            self.folders.item(row + step).setSelected(True)
        self.folders.setCurrentRow(rows[-1] + step, QItemSelectionModel.SelectionFlag.NoUpdate)
        self._validate()
        self._update_buttons()

    def _suggest(self, text: str) -> None:
        """Suggest a case file name from the case name, until the user edits the file name."""
        if not self.file_edited:
            stem = UNSAFE_NAME.sub("_", text).strip(" ._")
            self.file.edit.setText(norm_path(Path(self.directory) / f"{stem}{casefile.EXTENSION}") if stem else "")

    def _add_folder(self) -> None:
        """Ask for a folder to put in the case and add it to the end of the list."""
        listed = self.folder_list()
        start = listed[-1] if listed else (self.browse_from if reachable(self.browse_from) else "")
        chosen = QFileDialog.getExistingDirectory(self, "Add a folder to the case", start)
        if chosen:
            self.folders.addItem(norm_path(chosen))
            self._validate()
            self._update_buttons()

    def _remove_folder(self) -> None:
        """Take the selected folders out of the list."""
        for item in self.folders.selectedItems():
            self.folders.takeItem(self.folders.row(item))
        self._validate()
        self._update_buttons()

    def folder_list(self) -> list[str]:
        """Give every listed folder, in order."""
        return [self.folders.item(number).text() for number in range(self.folders.count())] if self.folders is not None else []

    def extra_folders(self) -> list[str]:
        """Give the folders after the first."""
        return self.folder_list()[1:]

    def folder_problem(self) -> str:
        """Say what is wrong with the folders, or give an empty text if nothing is."""
        roots = [Path(full_folder(path.strip())) for path in self.folder_list() if path.strip()]
        for number, root in enumerate(roots):
            if trouble := folder_trouble(root):
                return trouble
            for other in roots[:number]:
                if os.path.normcase(root) == os.path.normcase(other):
                    return f"{root} is listed twice."
                if root.is_relative_to(other) or other.is_relative_to(root):
                    return f"{root} and {other} overlap, so the same files would be read twice."
        return ""

    def _validate(self) -> None:
        """Show any problem with the folders and enable OK only when everything needed is filled in."""
        if self.folders is not None:
            problem = self.folder_problem()
            changed = self.folders_hint.text() != (problem or FOLDERS_HINT)
            self.folders_hint.setText(problem or FOLDERS_HINT)
            self.folders_hint.setStyleSheet(f"color: {text_colour(BAD_COLOR, self.palette())}" if problem else "")
            if changed and self.isVisible():
                self._fit(self.width())
        ready = bool(self.name.text().strip())
        ready = ready and (self.folders is None or (bool(self.folder_list()) and not self.folder_problem()))
        ready = ready and (not self.file or bool(self.file.edit.text().strip()))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(ready)

    def values(self) -> tuple[dict[str, str], str, str]:
        """Give the case details, the first source folder and the case file."""
        meta = {
            "name": self.name.text().strip(),
            "number": self.number.text().strip(),
            "examiner": self.examiner.text().strip(),
            "notes": self.notes.toPlainText().strip(),
        }
        file = self.file.edit.text().strip() if self.file else ""
        if file and not file.lower().endswith(casefile.EXTENSION):
            file += casefile.EXTENSION
        listed = self.folder_list()
        return meta, full_folder(listed[0].strip()) if listed else "", norm_path(file) if file else ""


class UsersDialog(QDialog):
    def __init__(self, parent: QWidget | None, folder: str, users: Sequence[Mapping[str, Any]], notes: Iterable[str] = ()) -> None:
        """Build the dialog that asks which users of a folder to parse."""
        super().__init__(parent)
        self.setWindowTitle("What should be parsed?")
        self.setMinimumWidth(scaled(CASE_DIALOG_WIDTH))
        self.users = users
        self.everything = False
        layout = QVBoxLayout(self)
        heading = QLabel(USERS_HEADING.format(folder=html.escape(folder), count=len(users)) if users else DRIVE_HEADING.format(folder=html.escape(folder)))
        heading.setWordWrap(True)
        layout.addWidget(heading)
        self.listing = QListWidget()
        for user, note in zip(users, notes):
            item = QListWidgetItem(f"{user['name']}  —  {note}")
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            item.setToolTip(user["path"])
            self.listing.addItem(item)
        self.selected_button = QPushButton("Parse selected users")
        if users:
            layout.addWidget(self.listing, 1)
            picks = QHBoxLayout()
            for label, state in (("Select all", Qt.CheckState.Checked), ("Clear", Qt.CheckState.Unchecked)):
                button = QPushButton(label)
                button.clicked.connect(lambda _=False, state=state: self._check_all(state))
                picks.addWidget(button)
            picks.addStretch(1)
            layout.addLayout(picks)
        for text in (USERS_HINT if users else "", EVERYTHING_HINT):
            if text:
                hint = QLabel(text)
                hint.setWordWrap(True)
                layout.addWidget(hint)
        self.all_button = QPushButton("Search everything in this folder")
        cancel = QPushButton("Cancel")
        self.all_button.clicked.connect(self._take_everything)
        self.selected_button.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.addWidget(self.all_button)
        buttons.addStretch(1)
        if users:
            buttons.addWidget(self.selected_button)
            self.selected_button.setDefault(True)
        buttons.addWidget(cancel)
        layout.addLayout(buttons)
        self.listing.itemChanged.connect(lambda _: self._update())
        self._update()

    def _check_all(self, state: Qt.CheckState) -> None:
        """Tick or untick every user."""
        for number in range(self.listing.count()):
            self.listing.item(number).setCheckState(state)

    def _update(self) -> None:
        """Enable the button for the ticked users only when one is ticked."""
        self.selected_button.setEnabled(bool(self.checked()))

    def _take_everything(self) -> None:
        """Choose to search everything in the folder."""
        self.everything = True
        self.accept()

    def checked(self) -> list[Mapping[str, Any]]:
        """Give the ticked users."""
        return [self.users[number] for number in range(self.listing.count()) if self.listing.item(number).checkState() == Qt.CheckState.Checked]

    def chosen(self) -> list[Mapping[str, Any]] | None:
        """Give the ticked users, or None when everything is to be searched."""
        return None if self.everything else self.checked()


class RemoveSourceDialog(QDialog):
    def __init__(self, parent: QWidget | None, sources: Sequence[tuple[str, str, int, int]]) -> None:
        """Build the dialog that asks which data sources to remove; each source is a name, folder, message count and raw record count."""
        super().__init__(parent)
        self.setWindowTitle(REMOVE_TITLE)
        self.setMinimumWidth(scaled(CASE_DIALOG_WIDTH))
        self.names = [name for name, *_ in sources]
        layout = QVBoxLayout(self)
        heading = QLabel(REMOVE_HEADING)
        heading.setWordWrap(True)
        layout.addWidget(heading)
        self.listing = QListWidget()
        for name, folder, messages, raw in sources:
            item = QListWidgetItem(f"{name}  —  {messages:,} messages, {raw:,} raw records")
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            item.setToolTip(folder)
            self.listing.addItem(item)
        layout.addWidget(self.listing, 1)
        for text in (REMOVE_FILES, REMOVE_KEPT):
            note = QLabel(text)
            note.setWordWrap(True)
            layout.addWidget(note)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Continue")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.listing.itemChanged.connect(lambda _: self._update())
        self._update()

    def _update(self) -> None:
        """Enable OK only when some, but not all, of the sources are ticked."""
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(0 < len(self.chosen()) < len(self.names))

    def chosen(self) -> list[str]:
        """Give the names of the ticked sources."""
        return [name for number, name in enumerate(self.names) if self.listing.item(number).checkState() == Qt.CheckState.Checked]


class SourceFileDialog(QDialog):
    def __init__(self, parent: QWidget | None, entries: Sequence[tuple[str, str, int, bool | None]]) -> None:
        """Build the dialog that asks for one source file; each entry is a folder, name, raw record count and whether the manifest lists it."""
        super().__init__(parent)
        self.setWindowTitle("Show results from one source file")
        self.resize(FILE_DIALOG_WIDTH, LOG_HEIGHT)
        self.entries = entries
        layout = QVBoxLayout(self)
        hint = QLabel(FILE_HINT)
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Type part of a file or folder name…")
        self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)
        self.listing = QListWidget()
        for source, name, count, in_use in entries:
            item = QListWidgetItem(f"{name}  —  {tail_path(source, FILE_FOLDER_PARTS)}  —  {count:,} raw record{'' if count == 1 else 's'}{'' if in_use is not False else '  (not listed in the MANIFEST)'}")
            item.setToolTip(norm_path(Path(source) / name))
            self.listing.addItem(item)
        layout.addWidget(self.listing, 1)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.search.textChanged.connect(self._narrow)
        self.listing.currentRowChanged.connect(lambda _: self._update())
        self.listing.itemDoubleClicked.connect(lambda _: self.accept())
        self._update()

    def _narrow(self, text: str) -> None:
        """Hide the files that do not contain the typed text."""
        for number in range(self.listing.count()):
            item = self.listing.item(number)
            item.setHidden(text.lower() not in item.toolTip().lower())
        self._update()

    def _update(self) -> None:
        """Enable OK only when a visible file is selected."""
        item = self.listing.currentItem()
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(item is not None and not item.isHidden())

    def chosen(self) -> tuple[str, str]:
        """Give the folder and name of the selected file."""
        source, name, _, _ = self.entries[self.listing.currentRow()]
        return source, name


class EmbedDialog(QDialog):
    def __init__(self, parent: QWidget | None, artifacts: Sequence[Artifact], path: str, added: str = "") -> None:
        """Build the dialog that asks which kinds of source files to embed in the case file."""
        super().__init__(parent)
        self.setWindowTitle(ADD_TITLE if added else "Embed source files")
        self.setMinimumWidth(scaled(CASE_DIALOG_WIDTH))
        where = QLabel(ADD_WHERE.format(added=html.escape(added), path=html.escape(path)) if added else f"The case will be saved to:<br><b>{html.escape(path)}</b>")
        where.setWordWrap(True)
        where.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        intro = QLabel(
            ADD_EMBED
            if added
            else "The parsed data is always saved in the case file. Tick the source files to also embed "
            "(compressed, with a SHA-256 for each) so those views keep working when the original folder is not available."
        )
        intro.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.addWidget(where)
        layout.addWidget(intro)
        self.boxes: list[Any] = []
        for label, kinds, default in EMBED_GROUPS:
            size = sum(item.size for item in artifacts if item.kind in kinds)
            if not size:
                continue
            box: Any = QCheckBox(f"{label}  ({human_size(size)})")
            box.setChecked(default)
            box.toggled.connect(self._total)
            box.sizes = size
            box.kinds = kinds
            self.boxes.append(box)
            layout.addWidget(box)
        self.total = QLabel()
        layout.addWidget(self.total)
        self.pack = QCheckBox("Compress the parsed data (about half the size)")
        self.pack.setToolTip(PACK_TIP)
        layout.addWidget(self.pack)
        self.pack.setVisible(not added)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Add to case" if added else "Save case")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancel" if added else "Not now")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._total()

    def _total(self) -> None:
        """Show the size of the ticked source files."""
        self.total.setText(f"Source data to embed: {human_size(sum(box.sizes for box in self.boxes if box.isChecked()))} before compression")

    def kinds(self) -> set[str]:
        """Give the kinds of files that are ticked."""
        return {kind for box in self.boxes if box.isChecked() for kind in box.kinds}

    def compress(self) -> bool:
        """Tell whether to compress the parsed data."""
        return self.pack.isChecked()
