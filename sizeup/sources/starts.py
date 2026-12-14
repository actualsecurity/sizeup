"""Station restarts and the incident adapters' log-ons (#1112). Standard library only.

An adapter may log on to its source when it starts, and its source (or the adapter itself) allows only so many log-ons
an hour. A station that restarts again and again (an enrolment mix-up, a crash loop) would spend one each time and leave
the primary feed stopped for up to an hour. So the station keeps the times its adapters were started, across restarts
(StartLog: a small file beside the outbox, written atomically), and holds the adapters' first start after a restart
while the recent starts crowd the budget:

    budget       (count, window_s): the adapter's own `logon_budget` when it has one (an optional attribute, e.g.
                 logon_budget = (count, window_s) on its class; the tightest of all adapters is kept in the file for the
                 next start, which comes before any adapter is made), else BUDGET
    free         the first FREE starts in a window are never held: a boot, and a couple of restarts
    spacing      a start after those waits window / count after the one before it
    cap          and at most count - KEEP starts in any window (KEEP left to the adapter's own log-ons, e.g. a session
                 that expires), when that still leaves FREE

A file that can't be read (corrupt, another shape) is ignored: nothing held, said once in the log. A start time later
than now (the wall clock stepped back) counts as now; one more than a window ahead is dropped. So a clock stepped back
stretches a hold by as much as the step, never past a window (hold_until's cap).

`python -m sizeup.sources.starts warn PATH` prints the warning `sizeup-station` gives before a command that restarts
the station (nothing when no adapter was ever started here).
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
from pathlib import Path
from typing import Callable, Iterable

FILE = "source_starts.json"     # beside the outbox (state/outbox.sqlite)
BUDGET = (6, 3600.0)            # starts per window when no adapter says (generic, not any one source's): deploys
                                # 12 min apart or more are never held
FREE = 3                        # starts in a window never held: a boot and a couple of restarts (deploys)
KEEP = 1                        # of a budget, this many left to the adapter's own log-ons (when FREE still fits)
LOW = 1                         # this many left, or fewer: "low"
KEPT_MAX = 50                   # start times kept in the file
WINDOW_MAX_S = 7 * 86400.0      # a budget's window longer than this: not believed


def budget_of(obj) -> tuple[int, float] | None:
    """An adapter's `logon_budget` as (count, window_s), or None when it has none or it isn't one."""
    try:
        return check_budget(getattr(obj, "logon_budget", None))
    except Exception:  # noqa: BLE001 - an attribute that raises says nothing
        return None


def check_budget(b) -> tuple[int, float] | None:
    """(count, window_s) when b is one (a count of 1 or more, a window of seconds up to WINDOW_MAX_S), else None."""
    try:
        if not isinstance(b, (tuple, list)) or len(b) != 2:
            return None
        n, w = b
        if not isinstance(n, int) or isinstance(n, bool) or n < 1:
            return None
        if not isinstance(w, (int, float)) or isinstance(w, bool) or not math.isfinite(w) or not 0 < w <= WINDOW_MAX_S:
            return None
        return n, float(w)
    except (TypeError, ValueError):
        return None


def tightest(budgets: Iterable[tuple[int, float] | None]) -> tuple[int, float] | None:
    """The budget allowing the fewest starts per second (ties: the smaller count)."""
    got = [b for b in budgets if b is not None]
    return min(got, key=lambda b: (b[0] / b[1], b[0])) if got else None


def allowed(n: int) -> int:
    """Starts a window takes of a budget of n: n - KEEP, unless that would be under FREE (then n)."""
    return n - KEEP if n - KEEP >= FREE else n


class StartLog:
    """The adapters' start times on the wall clock, kept in `path` (None: in memory only)."""

    def __init__(self, path: str | Path | None, log: Callable[[str], None] = print, clock: Callable[[], float] = time.time):
        self.path = Path(path) if path else None
        self.log, self.clock = log, clock
        self.starts: list[float] = []
        self.learned: tuple[int, float] | None = None   # the adapters' own budget, from their last start
        self._load()

    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            starts = d["starts"]
            if not isinstance(starts, list) or not all(
                    isinstance(t, (int, float)) and not isinstance(t, bool) and math.isfinite(t) and t > 0 for t in starts):
                raise ValueError("starts")
            b = d.get("budget")
            learned = check_budget(b)
            if b is not None and learned is None:
                raise ValueError("budget")
        except Exception as e:  # noqa: BLE001 - never in the way of a start: nothing held
            self.log(f"incident sources: {self.path.name} not read ({type(e).__name__}): ignored, no start held")
            return
        self.starts = sorted(float(t) for t in starts)[-KEPT_MAX:]
        self.learned = learned

    def budget(self) -> tuple[int, float]:
        return self.learned or BUDGET

    def recent(self, now: float | None = None) -> list[float]:
        """The starts within the window, oldest first. One later than now counts as now: after the wall clock stepped
        back that stretches a hold by the step, at most to a window from now (hold_until), never past it."""
        now = self.clock() if now is None else now
        _, w = self.budget()
        return sorted(min(t, now) for t in self.starts if now - w < t <= now + w)

    def hold_until(self, now: float | None = None) -> float:
        """When a start made now may go ahead (0.0: at once). Never more than a window from now."""
        now = self.clock() if now is None else now
        n, w = self.budget()
        r = self.recent(now)
        cap = allowed(n)
        lift = 0.0
        if len(r) >= min(FREE, cap):
            lift = r[-1] + w / n                         # spacing
        if len(r) >= cap:
            lift = max(lift, r[-cap] + w)                # the cap
        return min(lift, now + w) if lift > now else 0.0

    def left(self, now: float | None = None) -> int:
        """Starts the budget has left in this window."""
        return max(0, allowed(self.budget()[0]) - len(self.recent(now)))

    def status(self, now: float | None = None) -> dict | None:
        """{left, of, window_s, low, next_hold}: what Health and the warnings say. None when no adapter ever started."""
        if not self.starts:
            return None
        now = self.clock() if now is None else now
        n, w = self.budget()
        left = self.left(now)
        hold = self.hold_until(now)
        return {"left": left, "of": allowed(n), "window_s": w, "low": left <= LOW, "next_hold": hold or None}

    def record(self, at: float | None = None) -> float:
        at = self.clock() if at is None else float(at)
        self.starts = sorted(self.starts + [at])[-KEPT_MAX:]
        self.save()
        return at

    def forget(self, at: float) -> None:
        """A start that loaded no adapter (none installed): it spent nothing."""
        if at in self.starts:
            self.starts.remove(at)
            self.save()

    def learn(self, adapters: Iterable) -> None:
        """The adapters' own logon_budget (the tightest), kept for the next start."""
        b = tightest(budget_of(a) for a in adapters)
        if b != self.learned:
            self.learned = b
            self.save()

    def save(self) -> None:
        """Atomically (a temporary file, then a rename); a failure is logged by type, never raised."""
        if self.path is None:
            return
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps({"v": 1, "starts": self.starts,
                                       "budget": list(self.learned) if self.learned else None}), encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception as e:  # noqa: BLE001
            self.log(f"incident sources: {self.path.name} not written: {type(e).__name__}")
            try:
                tmp.unlink()
            except OSError:
                pass


def hhmm(t: float) -> str:
    """t in the console's time zone (sizeup/tz.py), "14:05"."""
    from sizeup import tz
    return tz.hhmm(t)


def budget_text(st: dict | None) -> str:
    """ "2/3 log-ons left (60 min)": the budget as Health and the warnings say it ("" when not known)."""
    if not st:
        return ""
    return f"{st['left']}/{st['of']} log-ons left ({st['window_s'] / 60:g} min)"


def warning(log: StartLog, now: float | None = None) -> str:
    """The line before a command that restarts the station ("" when no adapter ever started here)."""
    st = log.status(now)
    if st is None:
        return ""
    line = f"Note: a restart spends an incident-adapter log-on: {budget_text(st)}"
    if st["next_hold"]:
        line += f"; its start would be held until about {hhmm(st['next_hold'])}"
    return line


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != "warn":
        print("python -m sizeup.sources.starts warn PATH", file=sys.stderr)
        return 2
    line = warning(StartLog(argv[1], log=lambda _line: None))
    if line:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
