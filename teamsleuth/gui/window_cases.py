"""The part of the main window that creates, opens, saves, compares, verifies and exports cases."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QFileDialog, QMessageBox

from teamsleuth import __appname__, audit, casefile, compare, credentials, log, reading, sources, verify
from teamsleuth.export import export_case
from teamsleuth.gui import views
from teamsleuth.gui.comparepage import ComparisonPage
from teamsleuth.gui.dialogs import CaseDialog, EmbedDialog, VerifyDialog
from teamsleuth.gui.pages import confirm_credentials
from teamsleuth.origins import report_fields
from teamsleuth.schema import PROBLEMS_HEADING
from teamsleuth.scheme import settings
from teamsleuth.util import human_size, norm_path
from teamsleuth.gui.windowconst import CASE_FILTER, CASE_SUFFIXES, LAST_CASE_DIR_KEY, LAST_FOLDER_KEY, NAV_TITLES, NOT_EMBEDDED_STATUS, RECENT_KEY, RECENT_LIMIT, SAVED_WITHOUT, MixinBase

if TYPE_CHECKING:
    from teamsleuth.aliases import Rows
    from teamsleuth.teamsbase import TeamsCase


class CasesMixin(MixinBase):
    def new_case(self) -> None:
        """Ask for the details of a new case and the folder to parse, then parse it."""
        if self.worker:
            return
        store = settings()
        dialog = CaseDialog(
            self,
            "New case",
            ask_folder=True,
            ask_file=True,
            browse_from=store.value(LAST_FOLDER_KEY, "", type=str),
            directory=store.value(LAST_CASE_DIR_KEY, "", type=str),
        )
        if dialog.exec():
            meta, folder, file = dialog.values()
            self.open_folder(folder, (meta, file), dialog.extra_folders())

    def choose_case(self) -> None:
        """Ask for a case file and open it."""
        path, _ = QFileDialog.getOpenFileName(self, "Open case", settings().value(LAST_CASE_DIR_KEY, "", type=str), CASE_FILTER)
        if path:
            self.open_case(path)

    def _recent(self) -> list[str]:
        """List the recently opened case files."""
        try:
            paths = json.loads(settings().value(RECENT_KEY, "[]", type=str))
        except ValueError:
            return []
        return [path for path in paths if isinstance(path, str)] if isinstance(paths, list) else []

    def _remember_case(self, path: str) -> None:
        """Put a case file first in the recent list."""
        store = settings()
        store.setValue(LAST_CASE_DIR_KEY, str(Path(path).parent))
        recent = [path] + [item for item in self._recent() if os.path.normcase(item) != os.path.normcase(path)]
        store.setValue(RECENT_KEY, json.dumps(recent[:RECENT_LIMIT]))
        store.sync()

    def _fill_recent(self) -> None:
        """Fill the Recent cases menu."""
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

    def open_path(self, path: str | Path) -> None:
        """Open a dropped folder or case file."""
        if os.path.isdir(path):
            self.open_folder(str(path))
        elif os.path.isfile(path) and Path(path).suffix.lower() in CASE_SUFFIXES:
            self.open_case(str(path))

    def _title(self) -> str:
        """Give the window title for the open case."""
        name = self.case.meta.get("name") if self.case and self.case.meta else ""
        return f"{__appname__} — {name} ({self.case_path})" if name and self.case_path else f"{__appname__} — {name or self.case.root}"

    def open_case(self, path: str, then: Callable[[], Any] | None = None) -> None:
        """Open a case file in the background, then call a function."""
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
        self.run_task("Opening case", lambda progress, cancel: casefile.load_case(path, progress, cancel), lambda case: self._case_opened(case, path, then))

    def _case_opened(self, case: TeamsCase, path: str, then: Callable[[], Any] | None = None) -> None:
        """Show a case that was opened from a file."""
        try:
            sources.attach(path)
            self.tags.load(case.tags)
            self.case, self.case_path = case, path
            self._show_case(case)
            log.info("Opened the case: %s conversations, %s messages, %s raw records, %s source files embedded", f"{len(case.conversations):,}", f"{len(case.messages):,}", f"{sum(len(dump.records) for dump in case.dumps):,}", f"{sources.summary()[0]:,}")
        except Exception:
            self._failed(traceback.format_exc())
            return
        if then:
            then()

    def save_case_as(self) -> None:
        """Save the case to a new file, or copy the case file."""
        if not self.case or self.worker:
            return
        store = settings()
        if self.case_path:
            target, _ = QFileDialog.getSaveFileName(self, "Save a copy of the case", self.case_path, CASE_FILTER)
            if target and norm_path(target) != self.case_path and (not (held := credentials.in_case(self.case)) or confirm_credentials(self, "The copy of the case", held)):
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
            self._save_case(file, {**report_fields(self.case.meta), **meta})

    def _copy_saved(self, source: str, target: str) -> None:
        """Record a copy of the case file in the audit trail and say where it is."""
        audit.record("Copy of the case saved", target)
        try:
            audit.append(target, [audit.entry("Case copied", f"from {source}")])
        except (sqlite3.Error, OSError) as failure:
            log.warning("The audit trail of %s could not be extended: %s", target, failure)
        self._saved("Saved a copy of the case to:", target)

    def _saved(self, text: str, path: str) -> None:
        """Say where a case was saved, with a button that shows the folder."""
        box = QMessageBox(QMessageBox.Icon.Information, "Case saved", f"{text}\n\n{path}", QMessageBox.StandardButton.Ok, self)
        box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        show = box.addButton("Show in folder", QMessageBox.ButtonRole.ActionRole)
        box.exec()
        if box.clickedButton() is show:
            views.open_folder(path)

    def _save_case(self, path: str, meta: dict[str, Any]) -> None:
        """Save the case to a new file in the background."""
        path = norm_path(os.path.abspath(path))
        dialog = EmbedDialog(self, self.case.artifacts, path)
        if not dialog.exec() or ((held := credentials.in_case(self.case)) and not confirm_credentials(self, "The case file", held)):
            self.status.setText("Case not saved — use File → Save case as… to save it")
            return
        case, kinds, tags, compress = self.case, dialog.kinds(), self.tags.to_data(), dialog.compress()
        self._remember_case(path)
        self.run_task(
            f"Saving case {Path(path).name}",
            lambda progress, cancel: casefile.save_case(path, case, meta, kinds, progress, cancel, tags, case.searches, compress),
            lambda count: self._case_saved(path, meta, count),
        )

    def _case_saved(self, path: str, meta: dict[str, Any], count: int) -> None:
        """Attach the saved case file and update the window."""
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
        self._refresh_overview()
        left_out = sum(item["problem"] == reading.NOT_EMBEDDED for item in self.case.file_problems)
        said = NOT_EMBEDDED_STATUS.format(left_out) if left_out else ""
        self.status.setText(f"Saved case to {path} ({human_size(Path(path).stat().st_size)}, {count:,} source files embedded){said}")
        self._saved(SAVED_WITHOUT.format(left_out, PROBLEMS_HEADING) if left_out else "The case was saved to:", path)

    def edit_details(self) -> None:
        """Edit the details stored in the case file."""
        if not self.case_path or self.worker:
            return
        dialog = CaseDialog(self, "Case details", self.case.meta)
        if dialog.exec():
            meta = dialog.values()[0]
            try:
                casefile.write_meta(self.case_path, {**self.case.meta, **meta})
            except Exception as error:
                log.exception("Could not update the details of %s", self.case_path)
                QMessageBox.warning(self, "Case details", f"Could not update the case file:\n{error}")
                return
            changes = [f"{key}: “{self.case.meta.get(key, '')}” → “{value}”" if key != "notes" else "notes edited" for key, value in meta.items() if value != self.case.meta.get(key, "")]
            if changes:
                audit.record("Case details edited", "; ".join(changes))
            self.case.meta = {**self.case.meta, **meta}
            self.setWindowTitle(self._title())
            self._refresh_overview()

    def export_all(self) -> None:
        """Export every table of the case to a folder."""
        if not self.case:
            return
        folder = QFileDialog.getExistingDirectory(self, "Choose an empty folder for the export")
        if not folder:
            return
        folder = norm_path(folder)
        if (held := credentials.in_case(self.case)) and not confirm_credentials(self, "The export", held):
            return
        answer = QMessageBox.question(self, "Export", "Also compute the SHA-256 of every source file? This can take a while.")
        hashed = answer == QMessageBox.StandardButton.Yes
        self.run_task(
            "Exporting",
            lambda progress, cancel: export_case(self.case, folder, hashed, progress),
            lambda written: (
                log.info("Exported %s files to %s", len(written), folder),
                audit.record("All tables exported", f"{len(written):,} file(s) to {folder}{'; SHA-256 of the source files included' if hashed else ''}"),  # type: ignore[func-returns-value]
                QMessageBox.information(self, "Export complete", f"Wrote {len(written)} files to:\n{folder}"),
            ),
        )

    def compare_case(self) -> None:
        """Compare the open case with a baseline case file."""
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

    def _compared(self, path: str, changes: Rows) -> None:
        """Show the differences from the baseline on their own page."""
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
        self._apply_sources([page])
        self._add("comparison", page, f"{NAV_TITLES['comparison']} ({len(changes):,})")
        self._build_nav()
        self._select(page)

    def verify_case(self) -> None:
        """Verify the case file in the background."""
        if not self.case_path or self.worker:
            return
        path = self.case_path
        self.run_task("Verifying the case", lambda progress, cancel: verify.run(path, progress, cancel), self._verified)

    def _verified(self, report: verify.Report) -> None:
        """Record the verification and show its result."""
        log.info("Verification of %s:\n%s", report.path, report.text())
        audit.record("Case verified", f"{'every check passed' if report.passed else 'AT LEAST ONE CHECK FAILED'}; file SHA-256 {report.file_sha256}")
        VerifyDialog(self, report).exec()
