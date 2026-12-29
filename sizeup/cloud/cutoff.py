"""When a station was cut off from this hub, and whether something it heard then can be dated (#1594).

A page that waited out an outage is no new dispatch; a page just heard always is one, whatever the station's clock says.
So late() gives a time only when all of this holds, and None (it alerts, as any page) otherwise:

    cut off     no state post came for over GAP_S (they come every 5 s at most apart), or this hub had just started, and
                the page was heard in that time (or up to BEFORE_S before it: it was still being read when the link went)
    offset      a state post came since, within FRESH_S: the station's clock is compared now, not as it was before
    clock       the station's clock made no step and the station did not boot since the link went (`boot_id`,
                `wall_steps`: sizeup/cloud/wallclock.py): it was heard after the last change. Clock and time of that change
                are kept across a restart of the hub (load / save: "<boot_id>:<wall_steps>|<when>")

One station: two that post here in turn read as a clock that changes, so nothing is late (TODO multi-station)."""
from __future__ import annotations

import math
import threading
from collections import deque
from typing import Callable

GAP_S = 60.0
FRESH_S = 15.0                  # (a clock put right shows with the next post: until then an old offset would date a new page)
BEFORE_S = 600.0
GAPS_KEPT = 50


class CutOff:
    def __init__(self, load: Callable[[], str] = lambda: "", save: Callable[[str], None] = lambda clock: None):
        self._load, self._save = load, save
        self._lock = threading.Lock()
        self._last: float | None = None                  # the last state post (this hub's clock)
        self._offset: float | None = None                # this hub's clock - the station's, at that post
        self._clock = ""                                 # "boot_id:wall_steps", "": the station can't tell
        self._changed = -math.inf                        # when a post last showed another clock than the one before
        self._gaps: deque[tuple[float, float]] = deque(maxlen=GAPS_KEPT)      # (from, to); from -inf: before this hub

    def posted(self, now: float, at, boot_id, steps) -> None:
        """A state post came."""
        def number(x) -> bool:
            return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
        clock = f"{boot_id[:64]}:{steps}" if isinstance(boot_id, str) and boot_id and isinstance(steps, int) and number(steps) else ""
        with self._lock:
            first = self._last is None
            was = self._clock
            if first:                                    # (kept without a time: not sure, as another clock)
                was, _, at_was = self._load().rpartition("|")
                try:
                    self._changed = float(at_was)
                except ValueError:
                    was = ""
                if not math.isfinite(self._changed):
                    was = ""
            if not clock or clock != was:
                self._changed = now
            if first or now - self._last > GAP_S:
                self._gaps.append((-math.inf if first else self._last, now))
            self._last, self._clock = now, clock
            self._offset = now - float(at) if number(at) else None
        if clock and clock != was:
            self._save(f"{clock}|{now:.3f}")

    def late(self, heard: float, now: float) -> float | None:
        """When this was heard on this hub's clock, if it was while the station was cut off; None: not so, or not sure."""
        with self._lock:
            if self._last is None or self._offset is None or now - self._last > FRESH_S:
                return None
            heard += self._offset
            gap = next((g for g in reversed(self._gaps) if g[0] - BEFORE_S <= heard <= g[1]), None)
            return heard if gap is not None and heard > self._changed else None      # (since the clock last changed)
