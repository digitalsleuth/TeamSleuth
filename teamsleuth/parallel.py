"""Parses the source folders, the large ones in separate processes."""

import logging
import multiprocessing
import os
import queue as queue_module
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from typing import Any

from teamsleuth import discover, firefox, idb, idbsqlite, ldb, log, reading, safari
from teamsleuth.aliases import Cancel
from teamsleuth.idb import Cancelled, IdbDump

MAX_WORKERS = 6
WHOLE_FOLDER = "(whole folder)"
MIN_BYTES = 8 * 1024 * 1024
MIN_PARALLEL_ITEMS = 2
POLL_SECONDS = 0.1
REPORT_EVERY = 0.1
state: dict[str, Any] = {"queue": None, "cancel": None}
Item = tuple[str, str, int]


def load_one(kind: str, path: str, report: Callable[[str, int, int], None], cancel: Cancel | None) -> IdbDump:
    """Parse one source folder; a folder that cannot be read gives a dump with a note."""
    try:
        if kind == discover.KIND_INDEXEDDB:
            loader = safari.load if safari.is_database_folder(path) else firefox.load if firefox.is_database_folder(path) else idbsqlite.load if idbsqlite.is_database_folder(path) else idb.load_indexeddb
            return loader(path, report, cancel)
        if kind == ldb.KIND_LOCAL and safari.is_storage_folder(path):
            return safari.load_local_storage(path, report, cancel)
        if kind == ldb.KIND_LOCAL and firefox.is_storage_folder(path):
            return firefox.load_local_storage(path, report, cancel)
        return ldb.load_leveldb(path, kind, report, cancel)
    except Cancelled:
        raise
    except Exception as failure:
        log.exception("The source %s could not be read; the others are still parsed", path)
        note = idb.STOPPED_NOTE.format(name=WHOLE_FOLDER, count=0, error=f"{type(failure).__name__}: {failure}")
        return idb.IdbDump(path=path, origin="", kind="indexeddb" if kind == discover.KIND_INDEXEDDB else kind, messages=[note])


class Capture(logging.Handler):
    def __init__(self) -> None:
        """Start with no captured lines."""
        super().__init__(logging.INFO)
        self.lines: list[tuple[int, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        """Keep the level and message of a log record."""
        self.lines.append((record.levelno, record.getMessage()))


def start_worker(events: Any, cancel: Any) -> None:
    """Set up a worker process with the queue and the cancel flag."""
    state["queue"], state["cancel"] = events, cancel
    log.setup()


def work(number: int, kind: str, path: str) -> tuple[IdbDump, list[tuple[int, str]], list[tuple[str, str]], Any]:
    """Parse one source in a worker process; give the dump, the log lines, the skips and the files read."""
    events, cancel = state["queue"], state["cancel"]
    capture = Capture()
    skips: list[tuple[str, str]] = []
    last = [0.0]
    log.logger.addHandler(capture)
    original = log.skipped
    log.skipped = lambda category, detail: skips.append((category, detail))

    def report(text: str, current: int, total: int) -> None:
        """Send progress to the main process, not too often."""
        now = time.monotonic()
        if now - last[0] >= REPORT_EVERY or current >= total:
            last[0] = now
            events.put((number, text, current, total))

    reading.forget()
    try:
        dump = load_one(kind, path, report, cancel.is_set)
        return dump, capture.lines, skips, reading.collected()
    finally:
        log.skipped = original
        log.logger.removeHandler(capture)


def replay(lines: list[tuple[int, str]], skips: list[tuple[str, str]]) -> None:
    """Write a worker's log lines and skips into this process's log."""
    for level, message in lines:
        log.logger.log(level, message)
    for category, detail in skips:
        log.skipped(category, detail)


def worker_count(items: Sequence[Item]) -> int:
    """Decide how many worker processes to use."""
    big = sum(1 for _, _, size in items if size >= MIN_BYTES)
    return min(big, os.cpu_count() or 1, MAX_WORKERS) if big >= MIN_PARALLEL_ITEMS else 0


def numbered(report: Callable[..., None], number: int) -> Callable[[str, int, int], None]:
    """Make a progress callback that tells which source the progress is for."""

    def send(text: str, current: int, total: int) -> None:
        """Pass progress on together with the source's number."""
        report(number, text, current, total)

    return send


def load_serial(items: Sequence[Item], report: Callable[..., None], cancel: Cancel | None) -> list[IdbDump]:
    """Parse the sources one after another in this process."""
    dumps: list[IdbDump] = []
    for number, (kind, path, _) in enumerate(items):
        dumps.append(load_one(kind, path, numbered(report, number), cancel))
    return dumps


def drain(events: Any, report: Callable[..., None]) -> None:
    """Pass on the progress messages that workers have sent."""
    while True:
        try:
            report(*events.get_nowait())
        except queue_module.Empty:
            return


def load_dumps(items: Sequence[Item], report: Callable[..., None], cancel: Cancel | None, parallel: bool = True) -> list[IdbDump]:
    """Parse all sources, the large ones in parallel when there are several."""
    workers = worker_count(items) if parallel else 0
    if not workers:
        return load_serial(items, report, cancel)
    big = sorted((number for number, (_, _, size) in enumerate(items) if size >= MIN_BYTES), key=lambda number: -items[number][2])
    small = [number for number in range(len(items)) if number not in big]
    log.info("Parsing %s large sources in %s processes", len(big), workers)
    context = multiprocessing.get_context("spawn")
    events, stop = context.Queue(), context.Event()
    results: dict[int, IdbDump] = {}
    try:
        with ProcessPoolExecutor(workers, mp_context=context, initializer=start_worker, initargs=(events, stop)) as pool:
            futures = {number: pool.submit(work, number, items[number][0], items[number][1]) for number in big}
            try:
                for number in small:
                    results[number] = load_one(items[number][0], items[number][1], numbered(report, number), cancel)
                while not all(future.done() for future in futures.values()):
                    drain(events, report)
                    if cancel and cancel():
                        raise Cancelled()
                    time.sleep(POLL_SECONDS)
                drain(events, report)
                for number in big:
                    dump, lines, skips, noted = futures[number].result()
                    replay(lines, skips)
                    reading.add(*noted)
                    results[number] = dump
            except BaseException:
                stop.set()
                for future in futures.values():
                    future.cancel()
                raise
    except (BrokenProcessPool, OSError, ImportError) as failure:
        log.warning("Parsing in several processes failed (%s: %s); parsing again in this process", type(failure).__name__, failure)
        return load_serial(items, report, cancel)
    return [results[number] for number in range(len(items))]
