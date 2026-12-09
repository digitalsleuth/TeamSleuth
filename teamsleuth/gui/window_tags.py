"""The part of the main window that manages tags, builds reports and exports tagged items to a new case."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox

from teamsleuth import audit, casefile, credentials, derive, log
from teamsleuth.gui import casereport, report as reports, views
from teamsleuth.gui.dialogs import CaseDialog, CaseReportDialog, DeriveDialog, ReportDetailsRow, ReportDialog
from teamsleuth.gui.pages import confirm_credentials
from teamsleuth.gui.results import collect_tagged
from teamsleuth.gui.tagging import ManageDialog, new_tag, swatch
from teamsleuth.origins import readable, report_fields
from teamsleuth.scheme import settings
from teamsleuth.util import norm_path
from teamsleuth.gui.windowconst import EXPORT_CASE_TITLE, LAST_CASE_DIR_KEY, REMEMBERED_FIELDS, REPORT_FILTERS, REPORT_KEY, REPORT_TITLE, MixinBase

if TYPE_CHECKING:
    from teamsleuth.aliases import Cancel, Progress
    from teamsleuth.teamsbase import TeamsCase


class TagsMixin(MixinBase):
    def _fill_tags_menu(self) -> None:
        """Fill the Tags menu with the tags and the actions on tagged items."""
        menu = self.tags_menu
        menu.clear()
        for name in self.tags.names:
            action = menu.addAction(f"{name.replace('&', '&&')}  ({self.tags.count(name):,})")
            action.setCheckable(True)
            action.setChecked(name in self.tags.selected)
            if self.tags.color(name):
                action.setIcon(swatch(self.tags.color(name)))
            action.triggered.connect(lambda on, name=name: self.tags.select(name, on))
        menu.addSeparator()
        match = menu.addAction("Items must have all the selected tags")
        match.setCheckable(True)
        match.setChecked(self.tags.match_all)
        match.triggered.connect(self.tags.set_match_all)
        show_all = menu.addAction("Show all items")
        show_all.setEnabled(bool(self.tags.selected))
        show_all.triggered.connect(self.tags.select_none)
        menu.addSeparator()
        menu.addAction("New tag…").triggered.connect(lambda: new_tag(self, self.tags))
        menu.addAction("Manage tags…").triggered.connect(lambda: ManageDialog(self, self.tags).exec())
        menu.addSeparator()
        export = menu.addAction("Export tagged items to a new case…")
        export.setEnabled(bool(self.case) and not self.worker)
        export.triggered.connect(lambda _=False: self._derive())
        report = menu.addAction("Create a report of tagged items…")
        report.setEnabled(bool(self.case) and not self.worker)
        report.triggered.connect(self._report)
        menu.addSeparator()
        narrow_action = menu.addAction("Remove tagged items from the case…")
        narrow_action.setEnabled(bool(self.case) and not self.worker and bool(self.tags.names))
        narrow_action.triggered.connect(lambda _=False: self._remove_tagged())

    def _report(self) -> None:
        """Ask for the options and file of a report of tagged items, and build it."""
        if not self.case or self.worker or not self.tags.names:
            return
        details_row = self._report_details_row()
        dialog = ReportDialog(self, self.tags, details_row)
        if not dialog.exec():
            return
        names, kind = set(dialog.names()), dialog.kind()
        path = self._ask_report_path("tagged items", kind)
        if not path:
            return
        self._keep_report_fields(details_row.fields)
        rows = collect_tagged(self.tags, self.scoped, lambda key: bool(names & self.tags.items[key]))
        case, store, case_path, details, hashes = self.case, self.tags, self.case_path, dialog.details.isChecked(), dialog.hashes.isChecked()
        self.run_task(
            "Building the report",
            lambda progress, cancel: reports.prepare(case, store, rows, details, hashes, case_path, progress, cancel, kind == "html"),
            lambda html: self._report_built(html, path, kind, len(rows), sorted(names)),
        )

    def _report_details_row(self) -> ReportDetailsRow:
        """Build the report details row, filled from the case and the remembered values."""
        meta = self.case.meta or {}
        fields = {name: meta.get(name) or settings().value(REPORT_KEY.format(name), "", type=str) for name in REMEMBERED_FIELDS}
        return ReportDetailsRow(self.case, {**report_fields(meta), **fields}, self._keep_report_fields)

    def _keep_report_fields(self, fields: Mapping[str, str]) -> None:
        """Remember the report details and store them in the case file."""
        for name in REMEMBERED_FIELDS:
            settings().setValue(REPORT_KEY.format(name), fields[name])
        old = self.case.meta or {}
        changed = {name: value for name, value in fields.items() if value != old.get(name, "")}
        if not changed:
            return
        self.case.meta = {**old, **fields}
        if self.case_path:
            try:
                casefile.write_meta(self.case_path, self.case.meta)
            except Exception as error:
                log.exception("Could not save the report details in %s", self.case_path)
                QMessageBox.warning(self, "Report details", f"The report details could not be saved in the case file. They are still used for reports until the case is closed.\n\n{error}")
        audit.record("Report details changed", "; ".join(f"{name}: “{readable(name, old.get(name, ''))}” → “{readable(name, value)}”" for name, value in changed.items()))
        self._refresh_overview()

    def _ask_report_path(self, what: str, kind: str) -> str:
        """Ask where to save a report, or give an empty text."""
        stem = f"{(self.case.meta or {}).get('name') or Path(self.case.root).name or 'Teams'} {what}"
        folder = Path(self.case_path).parent if self.case_path else Path(settings().value(LAST_CASE_DIR_KEY, "", type=str) or ".")
        path, _ = QFileDialog.getSaveFileName(self, "Save the report", str(folder / f"{stem}.{kind}"), REPORT_FILTERS[kind])
        return norm_path(path) if path else ""

    def _write_report(self, html: str, path: str, kind: str, title: str) -> bool:
        """Save a built report as HTML or PDF; tell whether it was saved."""
        if (held := credentials.held_in_text(html, self.case)) and not confirm_credentials(self, "The report", held):
            self.status.setText("The report was not saved")
            return False
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            views.write_pdf(path, title, html) if kind == "pdf" else Path(path).write_text(html, encoding="utf-8", newline="\n")
        except OSError as error:
            log.exception("The report could not be saved to %s", path)
            QMessageBox.warning(self, "Report", f"The report could not be saved:\n{error}")
            return False
        finally:
            QApplication.restoreOverrideCursor()
        return True

    def _case_report(self) -> None:
        """Ask for the options and file of a case report, and build it."""
        if not self.case or self.worker:
            return
        details_row = self._report_details_row()
        dialog = CaseReportDialog(self, self.tags, details_row)
        if not dialog.exec():
            return
        options, kind, names = casereport.Options(**dialog.choices()), dialog.kind(), set(dialog.names())
        path = self._ask_report_path("case report", kind)
        if not path:
            return
        self._keep_report_fields(details_row.fields)
        rows = collect_tagged(self.tags, self.scoped, lambda key: bool(names & self.tags.items[key]))
        case, store, case_path = self.case, self.tags, self.case_path
        added = f", with {len(rows):,} item(s) tagged {', '.join(sorted(names))}" if options.tagged else ""
        self.run_task(
            "Building the case report",
            lambda progress, cancel: casereport.prepare(case, store, options, case_path, progress, cancel, kind == "html", rows, names),
            lambda html: self._case_report_built(html, path, kind, added),
        )

    def _case_report_built(self, html: str, path: str, kind: str, added: str) -> None:
        """Save a built case report and say where it is."""
        if not self._write_report(html, path, kind, casereport.TITLE):
            return
        log.info("Saved the case report to %s", path)
        audit.record("Case report saved", f"{kind.upper()} to {path}{added}")
        views.show_saved(self, "Report saved", f"The case report was saved to:\n\n{path}", Path(path).parent, path)

    def _report_built(self, html: str, path: str, kind: str, count: int, names: Sequence[str]) -> None:
        """Save a built report of tagged items and say where it is."""
        if not self._write_report(html, path, kind, REPORT_TITLE):
            return
        log.info("Saved a report of %s tagged items to %s", f"{count:,}", path)
        audit.record("Report saved", f"{count:,} item(s) tagged {', '.join(names)} as {kind.upper()} to {path}")
        views.show_saved(self, "Report saved", f"The report of {count:,} tagged {'item' if count == 1 else 'items'} was saved to:\n\n{path}", Path(path).parent, path)

    def _derive(self) -> None:
        """Ask what to export, then save the tagged items as a new case in the background."""
        if not self.case or self.worker or not self.tags.names:
            return
        dialog = DeriveDialog(self, self.tags, self.case)
        if not dialog.exec():
            return
        chosen: derive.Plan
        chosen, names, tag_data, sizes = dialog.plan, dialog.names(), self.tags.to_data(), dialog.sizes  # type: ignore[assignment]
        old = self.case.meta or {}
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        note = f"Exported only items tagged {', '.join(names)} ({'all' if dialog.match_all() else 'any'}) from the case “{old.get('name') or self.case.root}” on {stamp}: {derive.describe(chosen, sizes)}."
        meta = {**old, "name": f"{old.get('name') or Path(self.case.root).name or 'Teams'} (tagged items)", "notes": f"{old.get('notes', '')}\n\n{note}".strip()}
        ask = CaseDialog(self, EXPORT_CASE_TITLE, meta, ask_file=True, directory=settings().value(LAST_CASE_DIR_KEY, "", type=str))
        ask._suggest(meta["name"])
        if not ask.exec():
            return
        meta, _, path = ask.values()
        meta = {**report_fields(old), **meta}
        if path == self.case_path:
            QMessageBox.warning(self, EXPORT_CASE_TITLE, "Choose a different file: the new case cannot replace the case that is open.")
            return
        if (held := derive.keeps_credentials(self.case, chosen)) and not confirm_credentials(self, "The new case file", held):
            return
        self._remember_case(path)
        case = self.case
        self.run_task(
            f"Building {Path(path).name}",
            lambda progress, cancel: build_derived(case, chosen, tag_data, path, meta, progress, cancel),
            lambda _: self._derived_saved(path, derive.describe(chosen, sizes)),
        )

    def _derived_saved(self, path: str, summary: str) -> None:
        """Record the new case in the audit trail and offer to show or open it."""
        log.info("Created the new case %s from the open case; items exported: %s", path, summary)
        audit.record("Tagged items exported to a new case", f"{path}; items exported: {summary}")
        try:
            audit.append(path, [audit.entry("Case created", f"from {self.case_path or self.case.root}; items exported: {summary}")])
        except (sqlite3.Error, OSError) as failure:
            log.warning("The audit trail of %s could not be started: %s", path, failure)
        box = QMessageBox(
            QMessageBox.Icon.Information,
            "Case saved",
            f"The new case was saved to:\n\n{path}\n\nItems exported: {summary}.\n\nThe case that is open was not changed.",
            QMessageBox.StandardButton.Close,
            self,
        )
        box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        show = box.addButton("Show in folder", QMessageBox.ButtonRole.ActionRole)
        open_it = box.addButton("Open the new case", QMessageBox.ButtonRole.AcceptRole)
        box.exec()
        if box.clickedButton() is show:
            views.open_folder(path)
        elif box.clickedButton() is open_it:
            self.open_case(path)

    def _tags_changed(self) -> None:
        """Show or hide the Tags menu and save the tags."""
        self.tags_menu.menuAction().setVisible(bool(self.tags.names))
        self._write_tags()

    def _tag_filter_changed(self) -> None:
        """Show the tag filter in the status bar."""
        selected = [name for name in self.tags.names if name in self.tags.selected]
        mode = "all of" if self.tags.match_all and len(selected) > 1 else "any of"
        self.tag_note.setText(f"Tag filter: {mode} {', '.join(selected)}   " if selected else "")

    def _write_tags(self) -> None:
        """Save the tags in the case file, or later if a task is running."""
        if not self.case_path:
            return
        if self.worker:
            self.tags_dirty = True
            return
        self.tags_dirty = False
        try:
            casefile.write_tags(self.case_path, self.tags.to_data())
        except (OSError, sqlite3.Error) as error:
            log.warning("Could not save the tags to %s: %s", self.case_path, error)
            self.status.setText(f"Could not save the tags to the case file: {error}")
            if not self.tags_warned:
                self.tags_warned = True
                QMessageBox.warning(self, "Tags", f"The tags could not be saved to the case file:\n{error}\n\nThey stay in memory until the case is closed.")

    def _searches_changed(self) -> None:
        """Save the saved searches in the case file, or later if a task is running."""
        if not self.case_path:
            return
        if self.worker:
            self.searches_dirty = True
            return
        self.searches_dirty = False
        try:
            casefile.write_searches(self.case_path, self.case.searches)
        except (OSError, sqlite3.Error) as error:
            log.warning("Could not save the saved searches to %s: %s", self.case_path, error)
            self.status.setText(f"Could not save the saved searches to the case file: {error}")


def build_derived(case: TeamsCase, chosen: derive.Plan, tag_data: dict[str, Any], path: str, meta: dict[str, Any], progress: Progress, cancel: Cancel) -> int:
    """Build the case of the chosen tagged items and save it."""
    progress("Building the new case", 0, 0)
    derived, tags = derive.apply(case, chosen, tag_data)
    return casefile.save_case(path, derived, meta, (), progress, cancel, tags, compress=case.compressed)
