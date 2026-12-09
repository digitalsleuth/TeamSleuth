"""The part of the main window that removes a whole data source from the case."""

from __future__ import annotations

import os
from collections.abc import Collection
from pathlib import Path

from PyQt6.QtWidgets import QFileDialog, QMessageBox

from teamsleuth import audit, casefile, credentials, log, profiles, removesource, verify
from teamsleuth.gui import views
from teamsleuth.gui.dialogs import EmbedDialog, REMOVE_TITLE, RemoveSourceDialog, VerifyDialog
from teamsleuth.gui.pages import confirm_credentials
from teamsleuth.scheme import settings
from teamsleuth.util import norm_path
from teamsleuth.gui.windowconst import CASE_FILTER, CASE_SUFFIXES, LAST_CASE_DIR_KEY, MixinBase


class RemovalMixin(MixinBase):
    def choose_removal(self) -> None:
        """Ask which data source to remove, and start removing it."""
        if not self.case or self.worker or len(self.case.accounts) < 2:
            return
        if profiles.merged_sources(self.case):
            QMessageBox.warning(self, REMOVE_TITLE, removesource.MERGED_PROBLEM)
            return
        dialog = RemoveSourceDialog(self, removesource.summaries(self.case))
        if not dialog.exec():
            return
        names = dialog.chosen()
        if not self.case_path:
            self._plan_removal(names)
            return
        path = self.case_path
        self.run_task("Checking the case file", lambda progress, cancel: verify.run(path, progress, cancel), lambda report: self._checked_for_removal(report, names))
        self._lock(True)

    def _checked_for_removal(self, report: verify.Report, names: Collection[str]) -> None:
        """Go on with the removal if the case file passed its checks."""
        if report.passed:
            self._plan_removal(names)
            return
        log.warning("Nothing removed: the case file did not pass its checks:\n%s", report.text())
        QMessageBox.warning(self, REMOVE_TITLE, "The case file did not pass its checks, so no new case was made from it.")
        VerifyDialog(self, report).exec()

    def _plan_removal(self, names: Collection[str]) -> None:
        """Work out, in the background, the case without the data sources."""
        case = self.case
        self.run_task("Preparing the case without the data source", lambda progress, cancel: removesource.plan(case, names, cancel), self._removal_planned)
        self._lock(True)

    def _ask_new_case_path(self) -> str:
        """Ask for a new file to save the smaller case in, or give an empty text."""
        suggested = removesource.suggested_path(self.case_path or Path(settings().value(LAST_CASE_DIR_KEY, "", type=str) or ".") / f"Teams{casefile.EXTENSION}")
        while True:
            path, _ = QFileDialog.getSaveFileName(self, "Save the case without the data source as a new file", suggested, CASE_FILTER)
            if not path:
                return ""
            path = norm_path(os.path.abspath(path if path.lower().endswith(CASE_SUFFIXES) else f"{path}{casefile.EXTENSION}"))
            found = removesource.in_the_way(path)
            if not found:
                return path
            QMessageBox.warning(self, REMOVE_TITLE, f"Choose a new name. This file already exists and will not be overwritten or added to:\n\n{found}")

    def _removal_planned(self, removal: removesource.Removal) -> None:
        """Ask where to save the smaller case and what to embed, then save it in the background."""
        previous = self.case_path
        path = self._ask_new_case_path()
        kinds: Collection[str] = set()
        if path and not previous:
            dialog = EmbedDialog(self, removal.case.artifacts, path)
            if dialog.exec():
                kinds, removal.case.compressed = dialog.kinds(), dialog.compress()
            else:
                path = ""
        if not path or ((held := credentials.in_case(removal.case)) and not confirm_credentials(self, "The new case file", held)):
            self.status.setText("Nothing was removed")
            return
        tags, waiting = self.tags.to_data(), [] if previous else list(audit.pending)
        self.run_task(
            "Saving the case without the data source",
            lambda progress, cancel: removesource.save(previous, path, removal, kinds, tags, waiting, progress, cancel),
            lambda _: self._removed(previous, path, removal),
        )
        self._lock(True)

    def _removed(self, previous: str | None, path: str, removal: removesource.Removal) -> None:
        """Open the smaller case and say what was and was not changed."""
        left = removesource.earlier_files(previous) if previous else []
        text = (
            f"The new case was saved without {len(removal.names)} data source(s) and is now open:\n{path}\n\n"
            + (f"These earlier files were not changed or deleted. They can still contain what was removed:\n{chr(10).join(left)}\n\n" if left else "")
            + "Reports, exports and other copies saved earlier can contain it too. The new case’s audit trail was carried over in full and can mention it."
        )
        log.forget()
        self.open_case(path, lambda: views.show_saved(self, REMOVE_TITLE, text, Path(path).parent))
