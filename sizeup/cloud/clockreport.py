"""The station's clock report for the state post (#1071 S2): is the wall clock disciplined, against what, by how much,
and has it stepped backward lately (#788). Several stations match copies of one transmission by time, so the hub
needs to know which station's clock to trust.

    synced           True / False; None when it could not be read (then `reason` says why)
    source           chrony's reference (a name or address), else the method that answered ("timedatectl", "adjtimex")
    method           "chrony" | "timedatectl" | "adjtimex"
    offset_ms        the system clock's offset from its reference in ms (chrony's "System time"; adjtimex offset);
                     None when the method does not say
    stratum          chrony's stratum; None otherwise
    last_sync_age_s  seconds since chrony last updated the clock from its reference; None otherwise
    back_steps_1h    wall-clock backward steps seen in the last hour (see StepWatch)
    reason           only with synced None

Read from `chronyc -c tracking`, else `timedatectl show`, else adjtimex(2). Cheap: one short command at most every
CACHE_S, with a timeout. Never raises.
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import threading
import time
from collections import deque
from typing import Callable

TIMEOUT_S = 2.0
CACHE_S = 10.0
BACK_STEP_S = 0.5           # a backward jump beyond this (plus the boot clock's drift) is a step
DRIFT = 0.10                # the boot clock's drift per second that is never a step (#773, #788: 2-5 %)
MAX_GAP_S = 30.0            # samples further apart (a stall, a suspend) are not compared
HOUR_S = 3600.0


def run(argv: list[str], timeout: float = TIMEOUT_S) -> str:
    """argv's stdout; raises on a missing program, a timeout or a non-zero exit."""
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=True).stdout


def parse_chrony(text: str, now: float) -> dict:
    """`chronyc -c tracking`: ref id (hex), ref name, stratum, ref time (Unix s), system time offset (s), last offset,
    rms offset, frequency, residual freq, skew, root delay, root dispersion, update interval, leap status."""
    f = [x.strip() for x in text.strip().splitlines()[0].split(",")]
    if len(f) < 14:
        raise ValueError(f"chronyc tracking: {len(f)} fields")
    stratum, ref_time, offset = int(f[2]), float(f[3]), float(f[4])
    synced = f[13].lower() != "not synchronised" and stratum > 0 and int(f[0], 16) != 0 and ref_time > 0
    out = {"synced": synced, "method": "chrony", "source": f[1] or f[0] or None, "stratum": stratum if synced else None,
           "offset_ms": round(offset * 1000.0, 3) if synced else None,
           "last_sync_age_s": round(max(0.0, now - ref_time), 1) if synced else None}
    return out


def parse_timedatectl(text: str) -> dict:
    """`timedatectl show -p NTPSynchronized -p NTP --value`-style `Key=value` lines."""
    kv = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
    if "NTPSynchronized" not in kv:
        raise ValueError("timedatectl: no NTPSynchronized")
    return {"synced": kv["NTPSynchronized"].strip().lower() == "yes", "method": "timedatectl", "source": "timedatectl",
            "stratum": None, "offset_ms": None, "last_sync_age_s": None}


class _Timex(ctypes.Structure):          # struct timex, Linux 64-bit
    _fields_ = [("modes", ctypes.c_uint), ("offset", ctypes.c_long), ("freq", ctypes.c_long), ("maxerror", ctypes.c_long),
                ("esterror", ctypes.c_long), ("status", ctypes.c_int), ("constant", ctypes.c_long),
                ("precision", ctypes.c_long), ("tolerance", ctypes.c_long), ("time_s", ctypes.c_long),
                ("time_us", ctypes.c_long), ("tick", ctypes.c_long), ("ppsfreq", ctypes.c_long),
                ("jitter", ctypes.c_long), ("shift", ctypes.c_int), ("stabil", ctypes.c_long),
                ("jitcnt", ctypes.c_long), ("calcnt", ctypes.c_long), ("errcnt", ctypes.c_long),
                ("stbcnt", ctypes.c_long), ("tai", ctypes.c_int), ("pad", ctypes.c_int * 11)]
STA_NANO = 0x2000
TIME_ERROR = 5


def adjtimex() -> dict:
    """adjtimex(2) read-only (modes 0): synced unless the kernel says TIME_ERROR; the offset in ms."""
    if not sys.platform.startswith("linux"):
        raise OSError("adjtimex: not Linux")
    t = _Timex()
    state = ctypes.CDLL(None, use_errno=True).adjtimex(ctypes.byref(t))
    if state < 0:
        raise OSError(ctypes.get_errno(), "adjtimex")
    ms = t.offset / (1e6 if t.status & STA_NANO else 1e3)
    return {"synced": state != TIME_ERROR, "method": "adjtimex", "source": "adjtimex", "stratum": None,
            "offset_ms": round(ms, 3), "last_sync_age_s": None}


def read_clock(now: float | None = None, runner: Callable[[list[str]], str] = run,
               kernel: Callable[[], dict] = adjtimex) -> dict:
    """The clock report without the step count: chrony, else timedatectl, else adjtimex; {"synced": None, "reason"}
    when none answers. Never raises."""
    now = time.time() if now is None else now
    why = []
    for name, get in (("chrony", lambda: parse_chrony(runner(["chronyc", "-c", "tracking"]), now)),
                      ("timedatectl", lambda: parse_timedatectl(runner(["timedatectl", "show", "-p", "NTPSynchronized"]))),
                      ("adjtimex", kernel)):
        try:
            return get()
        except Exception as e:  # a report: never in the way of the post
            why.append(f"{name}: {type(e).__name__}"[:60])
    return {"synced": None, "reason": "; ".join(why)[:200]}


class StepWatch:
    """Backward steps of the wall clock, seen between samples: (wall delta) - (boot-clock delta) below -BACK_STEP_S
    (less the boot clock's drift) is one step back. The wall clock's own corrections here are about 2 s (#788), which
    wall_steps (beyond 5 s) never counts."""

    def __init__(self, wall: Callable[[], float] = time.time, boot: Callable[[], float] | None = None) -> None:
        from sizeup.cloud.wallclock import boot_clock
        self._wall, self._boot = wall, boot or boot_clock
        self._last: tuple[float, float] | None = None
        self._steps: deque[float] = deque()
        self._lock = threading.Lock()

    def sample(self) -> int:
        """Look now; the count of backward steps in the last hour."""
        w, b = self._wall(), self._boot()
        with self._lock:
            if self._last is not None:
                gap = b - self._last[1]
                moved = (w - self._last[0]) - gap
                if 0 < gap <= MAX_GAP_S and moved < -(BACK_STEP_S + DRIFT * gap):
                    self._steps.append(w)
            self._last = (w, b)
            while self._steps and w - self._steps[0] > HOUR_S:
                self._steps.popleft()
            return len(self._steps)


class ClockReport:
    """What the state post carries as `clock`: read at most every CACHE_S, the step count every call."""

    def __init__(self, reader: Callable[[], dict] = read_clock, watch: StepWatch | None = None) -> None:
        self._read, self.watch = reader, watch or StepWatch()
        self._at = 0.0
        self._cached: dict | None = None

    def get(self) -> dict:
        try:
            steps = self.watch.sample()
        except Exception:
            steps = None
        mono = time.monotonic()
        if self._cached is None or mono - self._at >= CACHE_S:
            try:
                self._cached = self._read()
            except Exception as e:
                self._cached = {"synced": None, "reason": f"{type(e).__name__}"[:60]}
            self._at = mono
        out = dict(self._cached)
        if out.get("last_sync_age_s") is not None:      # the age moves on between reads
            out["last_sync_age_s"] = round(out["last_sync_age_s"] + (mono - self._at), 1)
        if steps is not None:
            out["back_steps_1h"] = steps
        return out
