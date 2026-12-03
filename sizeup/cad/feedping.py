"""An ntfy pre-alert when a NEW county-feed incident arrives (alerts topic, sizeup/notify.py ALERTS).

HARD RULE: type and address only, never comments, caller, units or ids (admin decision 2026-12-03). ping() takes exactly
two strings, the incident's type and its address (with its unit / apartment), picked by the caller; nothing else of the
feed's event can reach a push from here. Each is stripped of control characters and cut to MAX_LEN. A missing part is
the generic text. Nothing of either is ever logged ("feed pre-alert: sent").

Rate limit: each new incident gets its own push; more than MAX_PER_WINDOW inside WINDOW_S are held back and sent as ONE
"+N more incoming" summary when the window ends.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Callable

TITLE = "Incoming page"
NO_TYPE = "New call"
NO_ADDRESS = "address not given"
MORE = "+{n} more incoming"
TAGS = ("bell",)
PRIORITY = 4
MAX_LEN = 200
MAX_ADDRESS = 120           # an address is short; anything longer is not one
MAX_PER_WINDOW = 6
WINDOW_S = 60.0


def clean(s, limit: int = MAX_LEN) -> str:
    """One line of printable text, at most MAX_LEN characters ("" for none)."""
    if not isinstance(s, str):
        return ""
    return " ".join("".join(c if c.isprintable() else " " for c in s).split())[:limit].strip()


class FeedPing:
    def __init__(self, notifier=None, public_url: str = "", clock: Callable[[], float] = time.monotonic,
                 log: Callable[[str], None] = print, schedule: Callable | None = None,
                 window_s: float = WINDOW_S, cap: int = MAX_PER_WINDOW):
        self.notifier, self.public_url, self.clock, self.log = notifier, public_url, clock, log
        self.window_s, self.cap = window_s, cap
        self.schedule = schedule or self._timer       # schedule(delay_s, fn): tests pass their own
        self.sent: deque[float] = deque()             # when each push in the window went
        self.held = 0
        self.waiting = False
        self._lock = threading.Lock()

    @staticmethod
    def _timer(delay: float, fn: Callable[[], None]) -> None:
        t = threading.Timer(delay, fn)
        t.daemon = True
        t.start()

    def _trim(self, now: float) -> None:
        while self.sent and now - self.sent[0] >= self.window_s:
            self.sent.popleft()

    def ping(self, type_: str = "", address: str = "") -> None:
        """A new feed incident was made: its type and address, nothing else. Never raises."""
        try:
            title, body = TITLE, f"{clean(type_) or NO_TYPE} · {clean(address, MAX_ADDRESS) or NO_ADDRESS}"
            with self._lock:
                now = self.clock()
                self._trim(now)
                if len(self.sent) >= self.cap:
                    self.held += 1
                    if not self.waiting:
                        self.schedule(max(self.sent[0] + self.window_s - now, 0.0), self._later)
                        self.waiting = True              # only once the timer is set (a failed schedule: not stuck)
                    return
                self.sent.append(now)
            self._send(title, body)
        except Exception as e:  # noqa: BLE001
            self.log(f"feed pre-alert: not sent: {type(e).__name__}")

    def _later(self) -> None:
        try:
            with self._lock:
                self.waiting = False
                n, self.held = self.held, 0
                if n:
                    self.sent.append(self.clock())
            if n:
                self._send(TITLE, MORE.format(n=n))
        except Exception as e:  # noqa: BLE001
            self.log(f"feed pre-alert: not sent: {type(e).__name__}")

    def _send(self, title: str, body: str) -> None:
        n = self.notifier
        if n is None or not n.enabled:
            return
        click = f"{self.public_url.rstrip('/')}/cad" if self.public_url else ""
        self.log("feed pre-alert: sent" if n.send(title, body, PRIORITY, TAGS, click) else "feed pre-alert: not queued")
