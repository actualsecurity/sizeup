"""A radio reader thread's processing errors: counted and logged, never the end of the thread.

A reader thread (rtl_fm's pipe: radio/fm.py, radio/am.py; trunk-recorder's output and log: radio/recorder.py; the
P25 calls: radio/p25.py; AIS-catcher's and readsb's output: radio/aisd.py, radio/adsbd.py) processes what it reads
inline. A bug in that processing used to end the thread: the channel went dead until the station restarted (a squelch
save mid-transmission: an IndexError in NoiseSquelch._segment). Only a real EOF or a stop ends a reader now; an error
is caught where it happens and given to ReaderErrors.hit():

  logged     the first of each kind (its type and where it was raised) with its traceback (its frames: never the
             error's text, sizeup/logerr.py); after that at most one
             line every LOG_EVERY_S with how many there were since
  counted    in the reader's status (errors, error), and
  faulted    FAULT_N or more in FAULT_WINDOW_S: the status's "faulted" (Health: "<channel> processing errors"),
             clear again once they stop. Nothing is retried: the reader goes back to its pipe (no busy loop).
"""

from __future__ import annotations

import threading
import time
import traceback
from collections import deque
from pathlib import Path
from typing import Callable

from sizeup.logerr import kind as errkind

LOG_EVERY_S = 300.0         # after the first of a kind: one line at most this often, with the count
FAULT_N = 5                 # this many errors ...
FAULT_WINDOW_S = 60.0       # ... in this long: faulted
KINDS_MAX = 20              # kinds logged with a traceback (a storm of new ones: the periodic line only)


class ReaderErrors:
    """One reader's processing errors. hit() never raises."""

    def __init__(self, name: str, log: Callable[[str], None], clock: Callable[[], float] = time.monotonic):
        self.name, self.log, self.clock = name, log, clock
        self.count = 0
        self.last = ""                       # "IndexError (fm.py:1047)": its type and where, never its text
        self._recent: deque[float] = deque()
        self._kinds: set[tuple[str, str]] = set()
        self._said_at: float | None = None   # the last line logged
        self._unsaid = 0                     # errors since it
        self._faulted = False
        self._lock = threading.Lock()        # (status() reads it from other threads)

    def hit(self, e: BaseException, what: str = "processing error") -> None:
        try:
            with self._lock:
                self._hit(e, what)
        except Exception:  # noqa: BLE001 - the guard itself never raises
            pass

    def _hit(self, e: BaseException, what: str) -> None:
        now = self.clock()
        tb = traceback.extract_tb(e.__traceback__)
        at = f"{Path(tb[-1].filename).name}:{tb[-1].lineno}" if tb else "?"
        self.count += 1
        self.last = f"{errkind(e)} ({at})"[:300]
        self._recent.append(now)
        key = (type(e).__name__, at)
        if key not in self._kinds and len(self._kinds) < KINDS_MAX:
            self._kinds.add(key)
            lines = ("Traceback (most recent call last):\n" + "".join(traceback.format_tb(e.__traceback__))
                     + errkind(e))                      # (where it was raised: never the error's text)
            self._say(f"{self.name}: {what}: {self.last}; the reader goes on (each kind logged once, then a count "
                      f"at most every {LOG_EVERY_S / 60:.0f} min)\n{lines}")
            self._said_at, self._unsaid = now, 0
        elif self._said_at is None or now - self._said_at >= LOG_EVERY_S:
            self._say(f"{self.name}: {what}: {self.last} ({self._unsaid + 1} since the last line, {self.count} in all)")
            self._said_at, self._unsaid = now, 0
        else:
            self._unsaid += 1
        if self._judge() and not self._faulted:
            self._faulted = True
            self._say(f"{self.name}: faulted: {len(self._recent)} processing errors in the last "
                      f"{FAULT_WINDOW_S:.0f} s (the reader goes on)")

    def _say(self, msg: str) -> None:
        try:
            self.log(msg)
        except Exception:  # noqa: BLE001
            pass

    @property
    def faulted(self) -> bool:
        """FAULT_N or more errors in the last FAULT_WINDOW_S."""
        with self._lock:
            return self._judge()

    def _judge(self) -> bool:
        now = self.clock()
        while self._recent and now - self._recent[0] > FAULT_WINDOW_S:
            self._recent.popleft()
        if self._faulted and len(self._recent) < FAULT_N:
            self._faulted = False
            self._say(f"{self.name}: no longer faulted ({self.count} processing errors in all)")
        return len(self._recent) >= FAULT_N

    def status(self) -> dict:
        """For the reader's status row: {} until the first error."""
        if not self.count:
            return {}
        return {"errors": self.count, "error": self.last, "faulted": self.faulted}
