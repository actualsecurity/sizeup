"""Where the time goes: one log line per startup / takeover / drain (GitHub #264).

    t = Phases("takeover")
    ... t.mark("plan") ... t.mark("catch-up") ...
    log(t.line())     # "takeover: plan 3.1 s · catch-up 0.4 s · ... (total 9.7 s)"

A phase is the time since the previous mark (or since the start). Marking the same name again adds to it.
"""

from __future__ import annotations

import threading
import time
from typing import Callable


class Phases:
    def __init__(self, what: str, clock: Callable[[], float] = time.monotonic):
        self.what, self.clock = what, clock
        self.t0 = self.last = clock()
        self.parts: dict[str, float] = {}

    def mark(self, name: str) -> float:
        """The time since the previous mark, put down as `name`."""
        now = self.clock()
        d = now - self.last
        self.parts[name] = self.parts.get(name, 0.0) + d
        self.last = now
        return d

    def skip(self) -> None:
        """Leave out the time since the previous mark (waiting on something else: not ours to count)."""
        self.last = self.clock()

    def total(self) -> float:
        return self.last - self.t0

    def line(self, extra: str = "") -> str:
        parts = " · ".join(f"{n} {s:.1f} s" for n, s in self.parts.items())
        return f"{self.what} timing: {parts or 'nothing'} (total {self.total():.1f} s{'; ' + extra if extra else ''})"


# -- the parts of a state build (sizeup/web/server.py Broadcaster), for its "slow build" line ----------------------------

_tl = threading.local()


def lap(part: str) -> None:
    """The time since the last lap goes to this part of the build under way on this thread (build_parts); else nothing."""
    p = getattr(_tl, "build", None)
    if p is not None:
        p.mark(part)


def build_parts(on: bool = True) -> Phases | None:
    """lap() counts on this thread from now (on) or no more."""
    _tl.build = Phases("build") if on else None
    return _tl.build


class SlowBuilds:
    """One log line for a state build of SLOW_S or more, its wait for the one before it included; at most one every EVERY_S
    (more= those not said since). Durations and the parts' fixed names only: nothing of a call."""
    SLOW_S = 0.5
    EVERY_S = 20.0
    TOP_N = 5

    def __init__(self, what: str, log: Callable[[str], None], clock: Callable[[], float] = time.monotonic):
        self.what, self.log, self.clock = what, log, clock
        self.t0 = clock()
        self._said: float | None = None
        self._more = 0

    def note(self, wait: float, build: float, cpu: float, parts: dict[str, float]) -> None:
        """(one build at a time: Broadcaster's lock is held)"""
        if wait + build < self.SLOW_S:
            return
        now = self.clock()
        if self._said is not None and now - self._said < self.EVERY_S:
            self._more += 1
            return
        top = sorted(((s, n) for n, s in parts.items() if s >= 0.05), reverse=True)[:self.TOP_N]
        more, self._said, self._more = self._more, now, 0
        self.log(f"slow build: {self.what} up={now - self.t0:.1f}s wait={wait:.1f} build={build:.1f} cpu={cpu:.1f} "
                 f"top[{' '.join(f'{n}={s:.1f}' for s, n in top)}]" + (f" more={more}" if more else ""))
