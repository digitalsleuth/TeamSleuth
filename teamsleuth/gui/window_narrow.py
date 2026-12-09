"""The part of the main window that removes chosen items from the case."""

from __future__ import annotations

from collections.abc import Collection
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PyQt6.QtWidgets import QMenu, QMessageBox

from teamsleuth import audit, casefile, log, narrow, sources, verify
from teamsleuth.aliases import Cancel, Progress
from teamsleuth.gui import views
from teamsleuth.gui.dialogs import NARROW_TAGS_BUTTON, NARROW_TAGS_INTRO, NARROW_TITLE, NarrowDialog, TagPickDialog, VerifyDialog
from teamsleuth.gui.windowconst import MixinBase

if TYPE_CHECKING:
    from teamsleuth.gui.pages import TablePage
    from teamsleuth.teamsbase import TeamsCase


class NarrowMixin(MixinBase):
    def _removal_menu(self, page: TablePage, menu: QMenu, row: Any) -> None:
        """Add the entry that removes the selected items to a row menu."""
        keys = page.selected_keys(row)
        if not keys:
            return
        menu.addSeparator()
        action = menu.addAction("Remove this item from the case…" if len(keys) == 1 else f"Remove {len(keys):,} selected items from the case…")
        action.setEnabled(not self.worker)
        action.triggered.connect(lambda _=False: self._remove_items(keys))

    def _remove_tagged(self) -> None:
        """Remove the items under the tags the user picks."""
        if not self.case or self.worker or not self.tags.names:
            return
        dialog = TagPickDialog(self, self.tags, NARROW_TITLE, NARROW_TAGS_INTRO, NARROW_TAGS_BUTTON)
        if dialog.exec():
            self._remove_items(sorted(dialog.keys()))

    def _remove_items(self, keys: Collection[str]) -> None:
        """Check the saved case file, then work out what goes with the items."""
        if not self.case or self.worker or not keys:
            return
        path = self.case_path
        if not path:
            self._analyze_removal(keys)
            return
        self.run_task("Checking the case file", lambda progress, cancel: verify.run(path, progress, cancel), lambda report: self._checked_for_narrowing(report, keys))
        self._lock(True)

    def _checked_for_narrowing(self, report: verify.Report, keys: Collection[str]) -> None:
        """Go on with the removal if the case file passed its checks."""
        if report.passed:
            self._analyze_removal(keys)
            return
        log.warning("Nothing removed: the case file did not pass its checks:\n%s", report.text())
        QMessageBox.warning(self, NARROW_TITLE, "The case file did not pass its checks, so nothing was removed from it.")
        VerifyDialog(self, report).exec()

    def _analyze_removal(self, keys: Collection[str]) -> None:
        """Work out, in the background, what goes with the items."""
        case = self.case
        self.run_task("Finding what goes with the items", lambda progress, cancel: narrow.analyze(case, keys, progress, cancel), self._removal_analyzed)
        self._lock(True)

    def _removal_analyzed(self, analysis: narrow.Analysis) -> None:
        """Ask how to remove the items, then remove them and save the case in the background."""
        path = self.case_path
        embedded = bool(path) and int(casefile.read_meta(path).get("embedded_files") or 0) > 0
        dialog = NarrowDialog(self, analysis, bool(path), embedded)
        if not dialog.exec():
            self.status.setText("Nothing was removed")
            return
        narrowing: narrow.Narrowing
        narrowing, drop, keep, tag_data, case = dialog.narrowing, dialog.drop_embedded(), dialog.keep_copy(), self.tags.to_data(), self.case  # type: ignore[assignment]

        def work(progress: Progress, cancel: Cancel) -> tuple[TeamsCase, dict[str, Any], str]:
            """Build the narrowed case and save it."""
            derived, tags = narrow.apply(case, narrowing, tag_data)
            return derived, tags, narrow.save(path, derived, tags, narrowing, drop, keep, progress, cancel) if path else ""

        if path:
            sources.detach()
        self.run_task("Removing the items from the case", work, lambda result: self._items_removed(narrowing, *result), (lambda: sources.attach(path)) if path else None)
        self._lock(True)

    def _items_removed(self, narrowing: narrow.Narrowing, derived: TeamsCase, tags: dict[str, Any], kept: str) -> None:
        """Show the narrowed case and say what was removed."""
        path = self.case_path
        self._clear_view()
        self.case = derived
        if path:
            self.case.meta = {**derived.meta, "path": path}
            sources.attach(path)
        else:
            audit.record(audit.ITEMS_REMOVED, f"{narrowing.summary()} removed from a case that had not been saved")
        self.tags.load(tags)
        self._show_case(self.case)
        log.info("Removed from the case: %s", narrowing.summary())
        rows, records = narrowing.left_count()
        text = f"Removed from the case: {narrowing.summary()}.\n\nThe evidence the case was made from was not touched."
        if rows or records:
            text += f"\n\n{rows:,} other row(s) and {records:,} raw record(s) still mention removed items and were kept."
        text += (
            f"\n\nThe case file was updated. A copy of it as it was before is kept here:\n{kept}"
            if kept
            else "\n\nThe case file was updated without keeping a copy of it as it was."
            if path
            else "\n\nThe case has not been saved yet. Use File → Save case as… to save it."
        )
        views.show_saved(self, NARROW_TITLE, text, Path(kept).parent if kept else None)
