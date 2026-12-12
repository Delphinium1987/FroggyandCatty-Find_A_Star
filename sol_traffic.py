"""Admission, observable rate-limit backoff and timing for Sol matrix requests."""

import random
import re
import threading
import time
from email.utils import parsedate_to_datetime
from math import isfinite


DEFAULT_CONCURRENCY = 2
MAX_CONCURRENCY = 20


def concurrency(value):
    if type(value) is not int or not 1 <= value <= MAX_CONCURRENCY:
        raise ValueError("Use 1–20 concurrent Sol requests")
    return value


def hard_limit(message):
    text = str(message).lower()
    return any(
        word in text
        for word in (
            "insufficient_quota",
            "usage limit",
            "usage_limit_reached",
            "quota exceeded",
            "quota_exceeded",
            "unauthorized",
            "authentication failed",
            "invalid_api_key",
        )
    )


def rate_limited(message):
    text = str(message).lower()
    return not hard_limit(text) and bool(
        re.search(
            r"\b429\b|too\s*many\s*requests|rate[ _-]?limit(?:ed|ing|_exceeded|_error| reached)?\b",
            text,
        )
    )


def retry_after(message, fields=None):
    fields = {str(k).lower().replace("-", "_"): v for k, v in (fields or {}).items()}
    for key, scale in (("retry_after_ms", 0.001), ("retry_after_seconds", 1), ("retry_after", 1)):
        try:
            value = float(fields[key]) * scale
        except (KeyError, TypeError, ValueError):
            continue
        if value >= 0 and isfinite(value):
            return value
    date_hint = fields.get("retry_after")
    header = re.search(r"Retry-After:\s*([A-Z][a-z]{2},[^\r\n]*?GMT)", str(message), re.I)
    if header or isinstance(date_hint, str):
        try:
            when = parsedate_to_datetime(header[1] if header else date_hint)
            if when.tzinfo is not None:
                return max(0.0, when.timestamp() - time.time())
        except (TypeError, ValueError, OverflowError):
            pass
    prefix = re.search(r"(?:retry[- ]after\s*[:=]?|(?:retry|try again) in)\s*", str(message), re.I)
    if not prefix:
        return None
    remaining = str(message)[prefix.end() :]
    total = None
    while remaining:
        part = re.match(
            r"(\d+(?:\.\d+)?)\s*(milliseconds?|ms|seconds?|s|minutes?|m|hours?|h|days?|d)?",
            remaining,
            re.I,
        )
        if not part:
            break
        unit = (part[2] or "s").lower()
        if unit == "ms" or unit.startswith("milli"):
            scale = 0.001
        else:
            scale = {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit[0]]
        total = (total or 0) + float(part[1]) * scale
        if not part[2]:
            break
        remaining = remaining[part.end() :].lstrip()
    return total if total is None or isfinite(total) else None


class RateLimited(RuntimeError):
    def __init__(self, message, *, delay=None):
        super().__init__(message)
        self.delay = delay


class Traffic:
    """One shared cooldown per review pool. Already dispatched calls can finish independently."""

    def __init__(self, slots):
        self.slots = concurrency(slots)
        self._lock = threading.Condition()
        self._cooldown = 0.0
        self._terminal = None
        self.active = self.peak = self.attempts = self.retries = self.limits = 0
        self.cli_limit_signals = 0

    def resize(self, slots):
        with self._lock:
            self.slots = concurrency(slots)
            self._lock.notify_all()

    def snapshot(self):
        with self._lock:
            return {
                "sol_slots": self.slots,
                "sol_active": self.active,
                "sol_peak": self.peak,
                "sol_attempts": self.attempts,
                "sol_retries": self.retries,
                "sol_rate_limits": self.limits,
                "sol_cli_limit_signals": self.cli_limit_signals,
            }

    def _admit(self, retrying):
        while True:
            with self._lock:
                if self._terminal is not None:
                    raise RuntimeError(self._terminal)
                if self.active >= self.slots:
                    self._lock.wait()
                    continue
                wait = self._cooldown - time.monotonic()
                if wait <= 0:
                    self.active += 1
                    self.peak = max(self.peak, self.active)
                    self.attempts += 1
                    self.retries += int(retrying)
                    return
            time.sleep(min(wait, 30))

    def run(self, operation, *, on_attempt=None):
        """Return the validated response; record each CLI invocation, including failed ones."""
        for index in range(4):
            telemetry = {}
            self._admit(index > 0)
            start = time.time()
            status, delay = "ok", 0.0
            try:
                return operation(telemetry)
            except (RuntimeError, OSError, ValueError) as exc:
                limited = isinstance(exc, RateLimited) or rate_limited(exc)
                status = "rate_limited" if limited else "error"
                if limited:
                    hint = exc.delay if isinstance(exc, RateLimited) else retry_after(exc)
                    delay = max(hint or 0.0, 2 ** (index + 1) + random.uniform(0, 0.5))
                    with self._lock:
                        self.limits += 1
                        self._cooldown = max(self._cooldown, time.monotonic() + delay)
                if hard_limit(exc):
                    with self._lock:
                        self._terminal = str(exc)
                    raise
                if index == 3:
                    raise
                if not limited:
                    delay = 2 ** (index + 1)
            except BaseException:
                status = "interrupted"
                raise
            finally:
                end = time.time()
                with self._lock:
                    self.active -= 1
                    self.cli_limit_signals += int(telemetry.get("rate_limit_signals", 0))
                    self._lock.notify_all()
                if on_attempt is not None:
                    on_attempt(
                        {
                            "attempt": index + 1,
                            "start": start,
                            "end": end,
                            "status": status,
                            "retry_delay_seconds": delay,
                            **telemetry,
                        }
                    )
            if status != "rate_limited":
                time.sleep(delay)
