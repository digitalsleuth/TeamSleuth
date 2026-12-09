"""The part of the main window that runs background tasks and reports their progress and failures."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PyQt6.QtWidgets import QMessageBox

from teamsleuth import audit, log
from teamsleuth.aliases import Cancel, Progress
from teamsleuth.gui import views
from teamsleuth.gui.dialogs import LogDialog
from teamsleuth.gui.windowconst import MixinBase
from teamsleuth.gui.workers import CANCELLED, TaskWorker


class TasksMixin(MixinBase):
    def show_log(self) -> None:
        """Show the log."""
        LogDialog(self).exec()

    def show_problem(self, headline: str, details: str) -> None:
        """Show an error with its details and buttons that open the log."""
        location = log.path()
        box = QMessageBox(QMessageBox.Icon.Critical, "Error", headline, parent=self)
        box.setInformativeText(
            f"The details were saved to the log file next to the case:\n{location}"
            if location
            else "The details were written to the log. It is saved next to the case file as soon as there is one (File → Save case as…); until then, use Help → View log… to read or copy it."
        )
        box.setDetailedText(details)
        view = box.addButton("View log", QMessageBox.ButtonRole.ActionRole)
        folder = box.addButton("Show log folder", QMessageBox.ButtonRole.ActionRole) if location else None
        box.addButton(QMessageBox.StandardButton.Close)
        self.problem_open = True
        box.exec()
        self.problem_open = False
        if box.clickedButton() is view:
            self.show_log()
        elif folder is not None and box.clickedButton() is folder:
            views.open_folder(location)

    def _lock(self, locked: bool) -> None:
        """Disable or enable the page and the menus."""
        self.centralWidget().setEnabled(not locked)
        self.menuBar().setEnabled(not locked)

    def run_task(self, text: str, function: Callable[[Progress, Cancel], Any], on_done: Callable[[Any], Any], on_failed: Callable[[], Any] | None = None) -> None:
        """Run a function in the background, then call on_done with its result."""
        if self.worker:
            QMessageBox.information(self, "Busy", "Another operation is still running.")
            return
        self.worker: Any = TaskWorker(function, self)
        self.worker.progress.connect(self._progress)
        self.worker.done.connect(lambda result: (self._finish(), on_done(result)))  # type: ignore[func-returns-value]
        if on_failed:
            self.worker.failed.connect(lambda _: on_failed())
        self.worker.failed.connect(self._failed)
        self.status.setText(text)
        self._busy(True)
        self.worker.start()

    def _busy(self, busy: bool) -> None:
        """Show or hide the progress bar and block or allow the actions that start work."""
        audit.pause() if busy else audit.resume()
        on_page = busy and self.stack.currentWidget() is self.loading
        self.progress.setVisible(busy and not on_page)
        self.cancel.setVisible(busy and not on_page)
        for action in self.loaders:
            action.setEnabled(not busy)
        for button in self.start.buttons:
            button.setEnabled(not busy)
        if busy:
            self.progress.setRange(0, 0)

    def _cancel(self) -> None:
        """Ask the running task to stop."""
        if self.worker:
            self.worker.requestInterruption()
            self.status.setText("Cancelling…")

    def _progress(self, text: str, value: int, maximum: int) -> None:
        """Show the progress of the running task."""
        self.status.setText(text)
        self.progress.setRange(0, maximum)
        self.progress.setValue(value)
        self.loading.progress(text, value, maximum)

    def _finish(self) -> None:
        """Clean up after a task and save what was changed meanwhile."""
        worker, self.worker = self.worker, None
        if worker:
            worker.wait()
            worker.deleteLater()
        self._busy(False)
        self._lock(False)
        self.status.setText("Ready")
        if self.tags_dirty:
            self._write_tags()
        if self.searches_dirty:
            self._searches_changed()

    def _failed(self, message: str) -> None:
        """Report a task that failed or was cancelled."""
        self._finish()
        self.pending = None
        if self.stack.currentWidget() is self.loading:
            self.stack.setCurrentWidget(self.start)
            self._compact()
        if message == CANCELLED:
            log.info("Cancelled by the user")
            self.status.setText("Cancelled")
            return
        log.error("The operation failed:\n%s", message)
        self.status.setText("Failed")
        self.show_problem("The operation failed.", message)
