"""The part of the main window that opens folders of Teams data and adds folders to a case."""

from __future__ import annotations

import time
import traceback
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox

from teamsleuth import __appname__, addfolder, audit, casefile, credentials, log, profiles, sources, verify
from teamsleuth.gui import views
from teamsleuth.gui.dialogs import EmbedDialog, UsersDialog, VerifyDialog
from teamsleuth.gui.pages import confirm_credentials
from teamsleuth.gui.workers import LoadWorker
from teamsleuth.schema import WHOLE_ASKED, WHOLE_FOLDERS, plain, schema_warnings
from teamsleuth.scheme import settings
from teamsleuth.util import full_folder, tail_path
from teamsleuth.gui.windowconst import ADD_TITLE, LAST_FOLDER_KEY, NO_DATA_LISTED, NO_DATA_NOTHING_ELSE, NO_DATA_TEXT, NO_DATA_TITLE, MixinBase

if TYPE_CHECKING:
    from teamsleuth.teamsbase import TeamsCase


class FoldersMixin(MixinBase):
    def choose_folder(self, _checked: bool = False, whole: bool = False) -> None:
        """Ask for a folder of Teams data and open it."""
        start = settings().value(LAST_FOLDER_KEY, "", type=str)
        folder = QFileDialog.getExistingDirectory(self, "Select the extracted Teams data folder", start)
        if folder:
            self.open_folder(folder, whole=whole)

    def choose_users(self, folder: str) -> tuple[list[str], str, list[str]] | None:
        """Ask which user folders to search, or give None if the user cancels."""
        users = profiles.user_profiles(folder)
        if not users and not profiles.is_drive_root(folder):
            return [folder], "", [folder] if profiles.is_user_folder(folder) else []
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            notes = [profiles.quick_look(user["path"]) for user in users]
        finally:
            QApplication.restoreOverrideCursor()
        dialog = UsersDialog(self, folder, users, notes)
        if not dialog.exec():
            return None
        chosen = dialog.chosen()
        names = ", ".join(user["name"] for user in users) or "none found"
        if chosen is None:
            return [folder], f"Everything under {folder} was searched. User folders there: {names}.", [user["path"] for user in users]
        left = [user["name"] for user in users if user not in chosen]
        picked = [user["path"] for user in chosen]
        note = f"Only these user folders under {folder} were searched: {', '.join(user['name'] for user in chosen)}. Not searched: {', '.join(left) or 'no other user folders'}, and everything outside the user folders."
        return picked, f"{note} {WHOLE_FOLDERS}", picked

    def open_folder(self, folder: str, case_target: tuple[Any, str] | None = None, extra: Sequence[str] = (), whole: bool = False) -> None:
        """Parse a folder, and others with it, in the background."""
        if self.worker:
            return
        folder = full_folder(folder)
        choice = ([folder], WHOLE_ASKED.format(folder), []) if whole else self.choose_users(folder)
        if choice is None:
            return
        store = settings()
        store.setValue(LAST_FOLDER_KEY, folder)
        store.sync()
        (folder, *more), selection, reported = choice
        extra = [*more, *(full_folder(item) for item in extra)]
        self._reset()
        self.pending = case_target
        self.started = time.time()
        log.info("Parsing the folder %s%s", folder, f" together with {len(extra)} more: {'; '.join(extra)}" if extra else "")
        self.setWindowTitle(f"{__appname__} — {folder}" + (f" (+{len(extra)} more)" if extra else ""))
        self.worker: Any = LoadWorker(folder, self, self.parallel_action.isChecked(), extra, selection, report=reported)
        self.worker.progress.connect(self._progress)
        self.worker.done.connect(self._loaded)
        self.worker.failed.connect(self._failed)
        self._busy(True)
        self.worker.start()

    def choose_added_folder(self) -> None:
        """Ask for a folder to add to the open case."""
        if not self.case or self.worker:
            return
        folder = QFileDialog.getExistingDirectory(self, "Select the Teams data folder to add to this case", settings().value(LAST_FOLDER_KEY, "", type=str))
        if folder:
            self.add_folder(folder)

    def add_folder(self, folder: str) -> None:
        """Check the case file, then parse a folder to add to the case."""
        if not self.case or self.worker:
            return
        folder = full_folder(folder)
        choice: Any = self.choose_users(folder)
        if choice is None:
            return
        choice = choice[:2]
        problem = addfolder.overlap(self.case, choice[0])
        if problem:
            QMessageBox.warning(self, ADD_TITLE, problem)
            return
        store = settings()
        store.setValue(LAST_FOLDER_KEY, folder)
        store.sync()
        if not self.case_path:
            self._parse_added(*choice)
            return
        path = self.case_path
        self.run_task("Checking the case file", lambda progress, cancel: verify.run(path, progress, cancel), lambda report: self._checked_for_adding(report, choice))
        self._lock(True)

    def _checked_for_adding(self, report: verify.Report, choice: Sequence[Any]) -> None:
        """Go on with adding the folder if the case file passed its checks."""
        if report.passed:
            self._parse_added(*choice)
            return
        log.warning("Folder not added: the case file did not pass its checks:\n%s", report.text())
        QMessageBox.warning(self, ADD_TITLE, "The case file did not pass its checks, so nothing was added to it.")
        VerifyDialog(self, report).exec()

    def _parse_added(self, folders: list[str], selection: str) -> None:
        """Parse the folders to add in the background."""
        self.started = time.time()
        log.info("Parsing a folder to add to the case: %s", "; ".join(folders))
        self.worker = LoadWorker(folders[0], self, self.parallel_action.isChecked(), folders[1:], selection, addfolder.artifact_labels(self.case, folders))
        self.worker.progress.connect(self._progress)
        self.worker.done.connect(lambda part: self._added_parsed(part, folders))
        self.worker.failed.connect(self._failed)
        self._busy(True)
        self._lock(True)
        self.worker.start()

    def _added_parsed(self, part: TeamsCase, folders: list[str]) -> None:
        """Merge the parsed folders into the case and save it."""
        self._finish()
        log.info("Parsed %s in %.0f s: %s artifacts, %s messages", "; ".join(folders), time.time() - self.started, f"{len(part.artifacts):,}", f"{len(part.messages):,}")
        for dump in part.dumps:
            for note in dump.messages:
                log.skipped("Note while reading a source", f"{tail_path(dump.path, 3)}: {note}")
        log.summarize()
        problem = addfolder.problem_with(self.case, part)
        if problem:
            log.warning("Folder not added: %s", problem)
            QMessageBox.warning(self, ADD_TITLE, problem)
            return
        try:
            merged = addfolder.merge(self.case, part, folders)
        except Exception:
            self._failed(traceback.format_exc())
            return
        tags, path = self.tags.to_data(), self.case_path
        if not path:
            moves = addfolder.moved_text(tags, merged.moved)
            if moves:
                audit.record(addfolder.MOVED_ACTION, moves)
            audit.record(audit.FOLDER_ADDED, merged.describe())
            self._show_added(merged, casefile.move_tags(tags, merged.moved), "")
            return
        dialog = EmbedDialog(self, merged.artifacts, path, "; ".join(merged.folders))
        if not dialog.exec() or ((held := credentials.in_case(merged.case)) and not confirm_credentials(self, "The updated case file", held)):
            self.status.setText("The folder was not added")
            return
        kinds = dialog.kinds()
        sources.detach()
        self.run_task(
            "Adding the folder to the case",
            lambda progress, cancel: addfolder.save(path, merged, kinds, tags, progress, cancel),
            lambda kept: self._show_added(merged, casefile.move_tags(tags, merged.moved), kept),
            lambda: sources.attach(path),
        )
        self._lock(True)

    def _show_added(self, merged: addfolder.Merged, tags: dict[str, Any], kept: str) -> None:
        """Show the case with the folder added, and say where it was saved."""
        path = self.case_path
        self._clear_view()
        self.case = merged.case
        if path:
            self.case.meta = {**merged.case.meta, "path": path}
            sources.attach(path)
        self.tags.load(tags)
        self._show_case(self.case)
        log.info("%s", merged.describe())
        for warning in schema_warnings(self.case):
            log.warning("Schema warning: %s", plain(warning))
        views.show_saved(
            self,
            ADD_TITLE,
            f"{merged.describe()}.\n\n"
            + (f"The case file was updated. A copy of it as it was before is kept here:\n{kept}" if kept else "The case has not been saved yet. Use File → Save case as… to save it."),
            Path(kept).parent if kept else None,
        )

    def _loaded(self, case: TeamsCase) -> None:
        """Show a parsed case, and save it if a case file was waiting for it."""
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
        for warning in schema_warnings(case):
            log.warning("Schema warning: %s", plain(warning))
        audit.record("Folder parsed", f"{case.root}: {len(case.artifacts):,} artifacts, {len(case.messages):,} messages")
        try:
            self._show_case(case)
        except Exception:
            self._failed(traceback.format_exc())
            return
        if empty := case.info.get(profiles.EMPTY_KEY):
            QMessageBox.warning(self, NO_DATA_TITLE, NO_DATA_TEXT.format(folders="\n".join(empty.split("; "))) + (NO_DATA_LISTED if len(case.accounts) > 1 else NO_DATA_NOTHING_ELSE))
        if target:
            self._save_case(target[1], target[0])
