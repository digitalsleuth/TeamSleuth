import traceback

from PyQt6.QtCore import QThread, pyqtSignal

from teamsleuth import cache, discover, parallel, teams
from teamsleuth.idb import Cancelled

PERCENT = 100
CANCELLED = "Cancelled"


class LoadWorker(QThread):
    progress = pyqtSignal(str, int, int)
    done = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, root, parent=None, parallel=True, extra=()):
        super().__init__(parent)
        self.root = root
        self.parallel = parallel
        self.extra = list(extra)

    def run(self):
        cancel = self.isInterruptionRequested
        try:
            self.progress.emit("Scanning for artifacts…", 0, 0)
            artifacts = discover.discover_all([self.root, *self.extra], cancel)
            queue = [item for item in artifacts if item.auto]
            caches = [item for item in artifacts if item.kind == discover.KIND_CACHE]
            maximum = (len(queue) + len(caches) + 1) * PERCENT
            fractions = [0.0] * len(queue)

            def report(number, text, current, total):
                fractions[number] = min(current / max(total, 1), 1.0)
                self.progress.emit(f"{queue[number].label}: {text}", int(PERCENT * sum(fractions)), maximum)

            dumps = parallel.load_dumps([(item.kind, item.path, item.size) for item in queue], report, cancel, self.parallel)
            entries = []
            for number, artifact in enumerate(caches, len(queue)):
                base = number * PERCENT

                def report(text, current, total, base=base):
                    self.progress.emit(text, base + int(PERCENT * current / max(total, 1)), maximum)

                self.progress.emit(f"Reading cache {artifact.rel}", base, maximum)
                entries.extend(cache.scan(artifact.path, report, cancel)[0])
            cache.apply_script_urls(entries, cache.script_urls(dumps))
            built = (len(queue) + len(caches)) * PERCENT
            case = teams.build_case(
                self.root,
                artifacts,
                dumps,
                lambda text, current, total: self.progress.emit(text, built + PERCENT * current // total, maximum),
                self.extra,
            )
            entries.sort(key=lambda row: row["_time"], reverse=True)
            case.cache_entries = entries
            self.done.emit(case)
        except Cancelled:
            self.failed.emit(CANCELLED)
        except Exception:
            self.failed.emit(traceback.format_exc())


class TaskWorker(QThread):
    progress = pyqtSignal(str, int, int)
    done = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, function, parent=None):
        super().__init__(parent)
        self.function = function

    def run(self):
        try:
            self.done.emit(self.function(self.progress.emit, self.isInterruptionRequested))
        except Cancelled:
            self.failed.emit(CANCELLED)
        except Exception:
            self.failed.emit(traceback.format_exc())
