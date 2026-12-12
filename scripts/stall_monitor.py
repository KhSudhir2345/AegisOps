"""
Host stall detector for experiments on a VM.

A daemon thread sleeps 1 s at a time; if the wall clock advanced by much
more than that, the whole machine (VM) was frozen (e.g. host swapping or
power saving). Experiments overlapping a stall are not representative of
the system's behaviour and are marked invalid by the scorers.
"""

import json
import threading
import time
from datetime import datetime, timedelta, timezone


class StallMonitor:

    def __init__(self, path, threshold_seconds=5.0):
        self.path = path
        self.threshold = threshold_seconds
        self.stalls = []
        self._stop = threading.Event()

    def start(self):
        threading.Thread(target=self._run, daemon=True, name="stall-monitor").start()
        return self

    def stop(self):
        self._stop.set()

    def _run(self):
        last = time.time()
        while not self._stop.wait(1.0):
            now = time.time()
            gap = now - last - 1.0
            if gap >= self.threshold:
                end = datetime.fromtimestamp(now, timezone.utc)
                self.stalls.append({"start": (end - timedelta(seconds=gap)).isoformat(),
                                    "end": end.isoformat(), "seconds": round(gap, 1)})
                with open(self.path, "w") as f:
                    json.dump(self.stalls, f, indent=2)
            last = now


def kernel_stalls(since, until):
    """RCU stall reports from the kernel journal: [(start, end, seconds)]."""
    import re
    import subprocess
    out = subprocess.run(["journalctl", "-k", "-o", "short-iso", "--no-pager",
                          "--since", since.strftime("%Y-%m-%d %H:%M:%S"),
                          "--until", until.strftime("%Y-%m-%d %H:%M:%S")],
                         capture_output=True, text=True).stdout
    stalls = []
    for line in out.splitlines():
        m = re.match(r"(\S+) .*starved for (\d+) jiffies", line)
        if m:
            end = datetime.fromisoformat(m.group(1))
            seconds = int(m.group(2)) / 1000.0
            stalls.append({"start": (end - timedelta(seconds=seconds)).isoformat(),
                           "end": end.isoformat(), "seconds": round(seconds, 1), "source": "kernel"})
    return stalls
