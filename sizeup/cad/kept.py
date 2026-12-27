"""A value that is slow to work out, kept for requests that must answer at once (Settings, sizeup/cad/settings.py).

get() starts working it out on a thread of its own (one at a time), waits a moment for it and returns what is known:
the new value, the last one while the work runs on, or None before the first. A failed run keeps the last value and
says so. Nothing is ever worked out on the caller's thread.
"""
from __future__ import annotations

import threading
import time

WAIT_S = 0.2          # a request's wait for a run that is quick (most are: what is under it has its own cache)


class Kept:
    def __init__(self, work, name: str, log, wait_s: float = WAIT_S, clock=time.time):
        self.work, self.name, self.log, self.wait_s, self.clock = work, name, log, wait_s, clock
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._got: tuple = (None, 0.0, "")          # (the value, when it was worked out, why the last run failed)

    def _run(self) -> None:
        try:
            value = self.work()
        except Exception as e:  # noqa: BLE001 - the last value stays; the type only (a message may hold data)
            self.log(f"{self.name}: not worked out: {type(e).__name__}")
            self._got = (self._got[0], self._got[1], type(e).__name__)
        else:
            self._got = (value, self.clock(), "")

    def get(self) -> tuple:
        """(value or None, when it was worked out, the last run's error or "", still running)."""
        with self._lock:
            t = self._thread
            if t is None or not t.is_alive():
                t = self._thread = threading.Thread(target=self._run, name=f"kept-{self.name}", daemon=True)
                t.start()
        t.join(self.wait_s)
        value, at, error = self._got
        return value, at, error, t.is_alive()
