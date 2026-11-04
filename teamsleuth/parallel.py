import logging
import multiprocessing
import os
import queue as queue_module
import time
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool

from teamsleuth import discover, idb, ldb, log
from teamsleuth.idb import Cancelled

MAX_WORKERS = 6
MIN_BYTES = 8 * 1024 * 1024
MIN_PARALLEL_ITEMS = 2
POLL_SECONDS = 0.1
REPORT_EVERY = 0.1
state = {"queue": None, "cancel": None}


def load_one(kind, path, report, cancel):
    if kind == discover.KIND_INDEXEDDB:
        return idb.load_indexeddb(path, report, cancel)
    return ldb.load_leveldb(path, kind, report, cancel)


class Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.INFO)
        self.lines = []

    def emit(self, record):
        self.lines.append((record.levelno, record.getMessage()))


def start_worker(events, cancel):
    state["queue"], state["cancel"] = events, cancel
    log.setup()


def work(number, kind, path):
    events, cancel = state["queue"], state["cancel"]
    capture, skips, last = Capture(), [], [0.0]
    log.logger.addHandler(capture)
    original = log.skipped
    log.skipped = lambda category, detail: skips.append((category, detail))

    def report(text, current, total):
        now = time.monotonic()
        if now - last[0] >= REPORT_EVERY or current >= total:
            last[0] = now
            events.put((number, text, current, total))

    try:
        return load_one(kind, path, report, cancel.is_set), capture.lines, skips
    finally:
        log.skipped = original
        log.logger.removeHandler(capture)


def replay(lines, skips):
    for level, message in lines:
        log.logger.log(level, message)
    for category, detail in skips:
        log.skipped(category, detail)


def worker_count(items):
    big = sum(1 for _, _, size in items if size >= MIN_BYTES)
    return min(big, os.cpu_count() or 1, MAX_WORKERS) if big >= MIN_PARALLEL_ITEMS else 0


def load_serial(items, report, cancel):
    dumps = []
    for number, (kind, path, _) in enumerate(items):
        dumps.append(load_one(kind, path, lambda text, current, total, number=number: report(number, text, current, total), cancel))
    return dumps


def drain(events, report):
    while True:
        try:
            report(*events.get_nowait())
        except queue_module.Empty:
            return


def load_dumps(items, report, cancel, parallel=True):
    workers = worker_count(items) if parallel else 0
    if not workers:
        return load_serial(items, report, cancel)
    big = sorted((number for number, (_, _, size) in enumerate(items) if size >= MIN_BYTES), key=lambda number: -items[number][2])
    small = [number for number in range(len(items)) if number not in big]
    log.info("Parsing %s large sources in %s processes", len(big), workers)
    context = multiprocessing.get_context("spawn")
    events, stop = context.Queue(), context.Event()
    results = {}
    try:
        with ProcessPoolExecutor(workers, mp_context=context, initializer=start_worker, initargs=(events, stop)) as pool:
            futures = {number: pool.submit(work, number, items[number][0], items[number][1]) for number in big}
            try:
                for number in small:
                    results[number] = load_one(items[number][0], items[number][1], lambda text, current, total, number=number: report(number, text, current, total), cancel)
                while not all(future.done() for future in futures.values()):
                    drain(events, report)
                    if cancel and cancel():
                        raise Cancelled()
                    time.sleep(POLL_SECONDS)
                drain(events, report)
                for number in big:
                    dump, lines, skips = futures[number].result()
                    replay(lines, skips)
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
