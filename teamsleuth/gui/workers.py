"""Background threads that load a case from folders and run long tasks without freezing the window."""

from __future__ import annotations

import traceback
from collections import Counter
from collections.abc import Callable, Iterable
from typing import Any

from PyQt6.QtCore import QObject, QThread, pyqtSignal

from teamsleuth import cache, credentials, discover, linked, log, parallel, profiles, reading, teams, tokens
from teamsleuth.aliases import Cancel, Progress, Rows
from teamsleuth.idb import Cancelled
from teamsleuth.schema import SCOPE_KEY, SEARCH_KEY, SELECTION_KEY
from teamsleuth.util import norm_path

PERCENT = 100
CANCELLED = "Cancelled"


class LoadWorker(QThread):
    progress = pyqtSignal(str, int, int)
    done = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(
        self,
        root: str,
        parent: QObject | None = None,
        parallel: bool = True,
        extra: Iterable[str] = (),
        selection: str = "",
        labels: Any = None,
        report: Iterable[str] = (),
    ) -> None:
        """Keep what to load; the loading itself happens in run."""
        super().__init__(parent)
        self.labels = labels
        self.report = list(report)
        self.root = root
        self.parallel = parallel
        self.extra = list(extra)
        self.selection = selection

    def run(self) -> None:
        """Find and read the data, build the case and send it to the window, or send the failure."""
        cancel = self.isInterruptionRequested
        reading.forget()
        try:
            self.progress.emit("Scanning for artifacts…", 0, 0)
            tally: Counter[str] = Counter()
            roots = [self.root, *self.extra]
            artifacts = discover.discover_all(roots, cancel, tally, lambda text: self.progress.emit(text, 0, 0), self.labels)
            queue = [item for item in artifacts if item.auto]
            caches = [item for item in artifacts if item.kind == discover.KIND_CACHE]
            maximum = (len(queue) + len(caches) + 1) * PERCENT
            fractions = [0.0] * len(queue)

            def report(number: int, text: str, current: int, total: int) -> None:
                """Send the progress of one dump to the window."""
                fractions[number] = min(current / max(total, 1), 1.0)
                self.progress.emit(f"{queue[number].label}: {text}", int(PERCENT * sum(fractions)), maximum)

            dumps = parallel.load_dumps([(item.kind, item.path, item.size) for item in queue], report, cancel, self.parallel)
            entries: Rows = []
            for number, artifact in enumerate(caches, len(queue)):
                base = number * PERCENT

                def cache_report(text: str, current: int, total: int, base: int = base) -> None:
                    """Send the progress of one cache folder to the window."""
                    self.progress.emit(text, base + int(PERCENT * current / max(total, 1)), maximum)

                self.progress.emit(f"Reading cache {artifact.rel}", base, maximum)
                try:
                    entries.extend(cache.scan(artifact.path, cache_report, cancel)[0])
                except Cancelled:
                    raise
                except Exception:
                    log.exception("The cache folder %s could not be read; the others are still read", artifact.path)
                    tally["failed_caches"] += 1
            cache.apply_script_urls(entries, cache.script_urls(dumps))
            discover.add_matched_blob_stores(artifacts, dumps, roots, tally)
            further, unchecked = linked.read(dumps, roots, lambda text: self.progress.emit(text, 0, 0), cancel)
            dumps = [*dumps, *further]
            built = (len(queue) + len(caches)) * PERCENT
            empty = profiles.empty_folders(self.report, [item.path for item in artifacts] + [dump.path for dump in dumps])
            case = teams.build_case(
                self.root,
                artifacts,
                dumps,
                lambda text, current, total: self.progress.emit(text, built + PERCENT * current // total, maximum),
                self.extra,
                empty,
            )
            if empty:
                case.info[profiles.EMPTY_KEY] = "; ".join(f"{profiles.user_name(folder)} ({norm_path(folder)}): {profiles.why_empty(folder)}" for folder in empty)
            entries.sort(key=lambda row: row["_time"], reverse=True)
            owner = case.accounts and profiles.source_function([dump.path for dump in dumps], [self.root, *self.extra], empty if dumps else ())
            if owner:
                for entry in entries:
                    entry[profiles.PROFILE] = owner((entry.get("body") or {}).get("path") or entry["source"])
            case.cache_entries = entries
            credentials.set_note(case)
            tokens.fill(case)
            if said := linked.note(dumps, teams.title_map(case.conversations)):
                case.info[linked.INFO_KEY] = said
                log.info("%s", said)
            scope = " ".join(filter(None, [discover.scope_note(tally), linked.UNCHECKED.format(count=unchecked) if unchecked else ""]))
            for key, note in ((SCOPE_KEY, scope), (SEARCH_KEY, discover.search_note(tally))):
                if note:
                    case.info[key] = note
                    log.info("%s", note)
            if self.selection:
                case.info[SELECTION_KEY] = self.selection
                log.info("%s", self.selection)
            case.file_problems = reading.problems()
            self.done.emit(case)
        except Cancelled:
            self.failed.emit(CANCELLED)
        except Exception:
            self.failed.emit(traceback.format_exc())


class TaskWorker(QThread):
    progress = pyqtSignal(str, int, int)
    done = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, function: Callable[[Progress, Cancel], Any], parent: QObject | None = None) -> None:
        """Keep the function to run."""
        super().__init__(parent)
        self.function = function

    def run(self) -> None:
        """Run the function, sending its result to the window, or the failure."""
        try:
            self.done.emit(self.function(self.progress.emit, self.isInterruptionRequested))
        except Cancelled:
            self.failed.emit(CANCELLED)
        except Exception:
            self.failed.emit(traceback.format_exc())
