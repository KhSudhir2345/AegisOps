"""
Freeze guard: detects when the machine running the engine was itself frozen
(e.g. a VM paused by its host, a very long GC/swap pause).

While the engine is frozen nothing is observed, and right after it resumes a
burst of delayed requests arrives with huge response times. Judging those
windows would create incidents about the observer, not about the services,
so windows overlapping a freeze (plus a grace period for the burst) are
recorded with detection skipped and kept out of the baselines.
"""

import threading
import time
from datetime import datetime, timedelta, timezone


class StallGuard:

    def __init__(self, threshold_seconds=5.0, grace_seconds=20.0, keep=200):
        self.threshold = threshold_seconds
        self.grace = timedelta(seconds=grace_seconds)
        self.keep = keep
        self.stalls = []          # [(start, end)] UTC datetimes
        self._lock = threading.Lock()
        self._stop = threading.Event()

    def start(self):
        threading.Thread(target=self._run, daemon=True, name="stall-guard").start()
        return self

    def stop(self):
        self._stop.set()

    def record(self, start, end):
        with self._lock:
            self.stalls.append((start, end))
            del self.stalls[:-self.keep]

    def _run(self):
        last = time.time()
        while not self._stop.wait(1.0):
            now = time.time()
            gap = now - last - 1.0
            if gap >= self.threshold:
                end = datetime.fromtimestamp(now, timezone.utc)
                self.record(end - timedelta(seconds=gap), end)
            last = now

    def overlapping(self, window_start, window_end):
        """Freezes that overlap [window_start, window_end] (+ grace after each freeze)."""
        with self._lock:
            return [(s, e) for s, e in self.stalls if s < window_end and e + self.grace > window_start]
