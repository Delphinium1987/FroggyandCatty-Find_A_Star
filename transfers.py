"""One bounded PS1 download pool shared by all fields in this invocation."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from threading import Condition
import time
from datetime import datetime, timezone
from urllib.error import HTTPError

from sol_traffic import retry_after

DEFAULT = 6
MAX_DOWNLOADS = 16
_pool = None
_slots = None


def limit(value):
    if type(value) is not int or not 1 <= value <= MAX_DOWNLOADS:
        raise ValueError("Use 1–16 simultaneous archive requests")
    return value


class DownloadWindow:
    """Adjust admissions without cancelling active HTTP reads or replacing the executor."""

    def __init__(self, count):
        self.condition = Condition()
        self.count = limit(count)
        self.active = self.waiting = 0
        self.cooldown = 0.0
        self._reset()

    def _reset(self):
        self.start = self.last = time.monotonic()
        self.started_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        self.busy = 0.0
        self.peak = self.active
        self.requests = self.cutouts = self.bytes = self.errors = self.throttles = (
            self.unavailable
        ) = 0

    def _integrate(self):
        now = time.monotonic()
        self.busy += (now - self.last) * min(self.active, self.count)
        self.last = now

    def _snapshot(self):
        self._integrate()
        elapsed = self.last - self.start
        return {
            "download_slots": self.count,
            "download_active": self.active,
            "download_waiting": self.waiting,
            "download_peak": self.peak,
            "archive_window_started": self.started_at,
            "archive_window_seconds": round(elapsed, 2),
            "archive_requests_finished": self.requests,
            "archive_cutouts_received": self.cutouts,
            "archive_bytes": self.bytes,
            "archive_errors": self.errors,
            "archive_429": self.throttles,
            "archive_503": self.unavailable,
            "archive_slot_utilization": round(self.busy / max(elapsed * self.count, 1e-9), 4),
            "archive_cooldown_seconds": round(max(0.0, self.cooldown - time.monotonic()), 2),
        }

    def snapshot(self):
        with self.condition:
            return self._snapshot()

    def resize(self, count):
        limit(count)
        with self.condition:
            if self.count == count:
                return None
            previous = self._snapshot()
            self.count = count
            self._reset()
            self.condition.notify_all()
            return previous

    @contextmanager
    def slot(self, endpoint):
        with self.condition:
            self.waiting += 1
            try:
                while self.active >= self.count or self.cooldown > time.monotonic():
                    delay = self.cooldown - time.monotonic()
                    self.condition.wait(timeout=min(30, delay) if delay > 0 else None)
                self._integrate()
                self.active += 1
                self.peak = max(self.peak, self.active)
            finally:
                self.waiting -= 1
        receipt = {"bytes": 0}
        error = None
        try:
            yield receipt
        except BaseException as exc:
            error = exc
            raise
        finally:
            with self.condition:
                self._integrate()
                self.active -= 1
                self.requests += 1
                if error is None:
                    self.bytes += receipt["bytes"]
                    self.cutouts += int(endpoint == "fitscut.cgi")
                else:
                    self.errors += 1
                    if isinstance(error, HTTPError) and error.code in (429, 503):
                        self.throttles += int(error.code == 429)
                        self.unavailable += int(error.code == 503)
                        delay = retry_after("", dict(error.headers or {}))
                        self.cooldown = max(
                            self.cooldown, time.monotonic() + max(2.0, delay or 0.0)
                        )
                self.condition.notify_all()


@contextmanager
def session(count=DEFAULT):
    global _pool, _slots
    limit(count)
    if _pool is not None:
        raise RuntimeError("Download session already active")
    with ThreadPoolExecutor(max_workers=MAX_DOWNLOADS, thread_name_prefix="ps1-transfer") as pool:
        _pool, _slots = pool, DownloadWindow(count)
        try:
            yield _slots
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
            _pool = _slots = None


def http_slot(endpoint=None):
    return _slots.slot(endpoint) if _slots is not None else nullcontext()


def ordered(fn, items):
    if _pool is None:
        yield from map(fn, items)
        return
    futures = [_pool.submit(fn, item) for item in items]
    try:
        for job in futures:
            yield job.result()
    finally:
        for job in futures:
            job.cancel()
