"""Bounded, process-based FITS screening shared by campaign and manual reviews."""

import multiprocessing
import os
from collections import deque
from concurrent.futures import ProcessPoolExecutor

import store


MAX_WORKERS = 20
DEFAULT_WORKERS = min(4, os.cpu_count() or 1)


def worker_count(value):
    if type(value) is not int or not 1 <= value <= MAX_WORKERS:
        raise ValueError(f"Use 1–{MAX_WORKERS} FITS screening workers")
    return value


def _init_worker(data, activity):
    global _activity
    store.DATA = data
    _activity = activity


def _prepare(gid):
    import motion

    with _activity.get_lock():
        _activity[0] += 1
        _activity[1] = max(_activity[1], _activity[0])
    try:
        motion.prepare(gid)
    finally:
        with _activity.get_lock():
            _activity[0] -= 1


class ScreenPool:
    """Only group IDs cross the process boundary. Workers persist results under the group lease."""

    def __init__(self, workers):
        self.slots = worker_count(workers)
        context = multiprocessing.get_context("spawn")
        self.activity = context.Array("i", 2)  # currently executing, observed peak
        self.executor = ProcessPoolExecutor(
            max_workers=MAX_WORKERS, mp_context=context, initializer=_init_worker,
            initargs=(store.DATA, self.activity),
        )
        self.jobs = {}
        self.waiting = deque()
        self.draining = False

    @property
    def pending(self):
        return len(self.jobs) + len(self.waiting)

    def _dispatch(self):
        while not self.draining and self.waiting and len(self.jobs) < self.slots:
            future = self.executor.submit(_prepare, self.waiting[0])
            self.jobs[future] = self.waiting.popleft()

    def resize(self, workers):
        self.slots = worker_count(workers)
        self._dispatch()

    def submit(self, gid):
        self.waiting.append(gid)
        self._dispatch()

    def collect(self, future):
        gid = self.jobs.pop(future)
        try:
            future.result()
        except Exception as exc:
            raise RuntimeError(f"FITS screening failed for {gid}: {exc}") from exc
        self._dispatch()
        return store.group(gid)

    def snapshot(self):
        active, peak = self.activity[:]
        pending = len(self.waiting) + sum(not job.done() for job in self.jobs)
        return {"screen_slots": self.slots, "screen_active": active, "screen_peak": peak,
                "screen_waiting": max(0, pending - active)}

    def close(self):
        self.executor.shutdown(wait=True, cancel_futures=True)
        self.jobs.clear()
        self.waiting.clear()
        self.activity[0] = 0
