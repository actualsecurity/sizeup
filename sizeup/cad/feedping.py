"""A content-free ntfy ping when a NEW county-feed incident arrives (alerts topic, sizeup/notify.py ALERTS).

HARD RULE (the county's condition): nothing of the feed's event ever goes into a push. ping() takes NO argument and
this module never sees an incident: the title, the body and the click link are the constants below, so no field
(type, address, units, ids, times) can reach ntfy from here. Nothing is logged beyond "a feed ping went".

Rate limit: the first ping goes at once; more new incidents inside MIN_GAP_S collapse into ONE ping sent when the gap
ends (a burst never makes a string of pushes).
"""

from __future__ import annotations

import threading
import time
from typing import Callable

TITLE = "Incoming call"
BODY = "New CAD Times entry · open sizeup"        # the one place the text lives
TAGS = ("bell",)
PRIORITY = 4
MIN_GAP_S = 30.0


class FeedPing:
    def __init__(self, notifier=None, public_url: str = "", clock: Callable[[], float] = time.monotonic,
                 log: Callable[[str], None] = print, schedule: Callable | None = None, gap_s: float = MIN_GAP_S):
        self.notifier, self.public_url, self.clock, self.log = notifier, public_url, clock, log
        self.gap_s = gap_s
        self.schedule = schedule or self._timer       # schedule(delay_s, fn): tests pass their own
        self.last = float("-inf")
        self.waiting = False
        self._lock = threading.Lock()

    @staticmethod
    def _timer(delay: float, fn: Callable[[], None]) -> None:
        t = threading.Timer(delay, fn)
        t.daemon = True
        t.start()

    def ping(self) -> None:
        """A new feed incident was made. Never raises (a push never stands in the way of the incident)."""
        try:
            with self._lock:
                now = self.clock()
                wait = self.last + self.gap_s - now
                if wait > 0:
                    if not self.waiting:
                        self.schedule(wait, self._later)
                        self.waiting = True
                    return
                self.last = now
            self._send()
        except Exception as e:  # noqa: BLE001
            self.log(f"feed ping: not sent: {type(e).__name__}")

    def _later(self) -> None:
        try:
            with self._lock:
                self.waiting = False
                self.last = self.clock()
            self._send()
        except Exception as e:  # noqa: BLE001
            self.log(f"feed ping: not sent: {type(e).__name__}")

    def _send(self) -> None:
        n = self.notifier
        if n is None or not n.enabled:
            return
        click = f"{self.public_url.rstrip('/')}/cad" if self.public_url else ""
        self.log("feed ping: sent" if n.send(TITLE, BODY, PRIORITY, TAGS, click) else "feed ping: not queued")
