"""The station's clock report for the state post (#1071 S2): is the wall clock disciplined, against what, by how much,
and has it stepped backward lately (#788). Several stations match copies of one transmission by time, so the hub
needs to know which station's clock to trust.

    synced           True when the clock is DISCIPLINED (synchronised and steered), False when not, None when it could
                     not be read (then `reason` says why)
    steered          False when chronyd runs with -x or the station is in a container / WSL2 (the clock is watched, not
                     steered: Hyper-V's own time sync rules there); then `synced` is False with source and offset still
                     filled in. True otherwise
    source           chrony's reference (a name or address), else the method that answered ("timedatectl", "adjtimex")
    method           "chrony" | "timedatectl" | "adjtimex"
    offset_ms        the system clock's offset from its reference in ms (chrony's "System time"; adjtimex offset);
                     None when the method does not say
    stratum          chrony's stratum; None otherwise
    last_sync_age_s  seconds since chrony last updated the clock from its reference; None otherwise
    back_steps_1h    wall-clock backward steps (over ~1 s) seen in the last hour (see StepWatch)
    back_s_1h        seconds the wall clock fell behind the boot clock in the last hour, summed over every backward
                     move between posts (#788: about 170 s/h, in steps of 0.2-0.3 s that back_steps_1h never sees)
    reason           only with synced None

Read from `chronyc -c tracking`, else `timedatectl show`, else adjtimex(2), by a small background thread every CACHE_S
(timeouts of 1 s; a chronyc timeout skips timedatectl). The state post only reads the cached value: a wedged chronyd or
timedated never delays a post. Never raises.
"""
from __future__ import annotations

import ctypes
import glob
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from collections import deque
from typing import Callable

TIMEOUT_S = 1.0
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


def chronyd_no_steer() -> bool:
    """True when a running chronyd has -x (it never steers the system clock): its command line in /proc."""
    for path in glob.glob("/proc/[0-9]*/comm"):
        try:
            if Path(path).read_text().strip() != "chronyd":
                continue
            argv = Path(path).with_name("cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if any(a == b"-x" or (a.startswith(b"-") and not a.startswith(b"--") and b"x" in a[1:]) for a in argv[1:]):
            return True
    return False


def in_container(runner: Callable[[list[str]], str] = run) -> bool:
    """WSL2 or a container (systemd-detect-virt --container): the host's clock rules there."""
    try:
        if "microsoft" in Path("/proc/sys/kernel/osrelease").read_text().lower():
            return True
    except OSError:
        pass
    try:
        runner(["systemd-detect-virt", "--container", "--quiet"])
        return True                     # exit 0: a container
    except Exception:
        return False


def read_clock(now: float | None = None, runner: Callable[[list[str]], str] = run,
               kernel: Callable[[], dict] = adjtimex, no_steer: Callable[[], bool] = chronyd_no_steer,
               container: Callable[[], bool] | None = None) -> dict:
    """The clock report without the step counts: chrony, else timedatectl, else adjtimex; {"synced": None, "reason"}
    when none answers. Then `steered`: False under chronyd -x or in a container, and `synced` False with it. Never
    raises."""
    now = time.time() if now is None else now
    why = []
    skip_tdc = False
    out = None
    for name, get in (("chrony", lambda: parse_chrony(runner(["chronyc", "-c", "tracking"]), now)),
                      ("timedatectl", lambda: parse_timedatectl(runner(["timedatectl", "show", "-p", "NTPSynchronized"]))),
                      ("adjtimex", kernel)):
        if name == "timedatectl" and skip_tdc:
            why.append("timedatectl: skipped")
            continue
        try:
            out = get()
            break
        except Exception as e:  # a report: never in the way of the post
            why.append(f"{name}: {type(e).__name__}"[:60])
            skip_tdc = skip_tdc or (name == "chrony" and isinstance(e, subprocess.TimeoutExpired))
    if out is None:
        return {"synced": None, "reason": "; ".join(why)[:200]}
    try:
        steered = not ((no_steer() if out.get("method") == "chrony" else False)
                       or (container or in_container)())
    except Exception:
        steered = True
    out["steered"] = steered
    if not steered:
        out["synced"] = False           # watched, not disciplined
    return out


class StepWatch:
    """Backward moves of the wall clock against the boot clock, seen between samples: moved = (wall delta) - (boot-clock
    delta). Below -BACK_STEP_S (less the boot clock's drift) it is one step back (back_steps_1h); every negative move
    adds to back_s_1h, the hour's total. The wall clock's own corrections here are about 2 s (#788) or, steadily,
    0.2-0.3 s each, which wall_steps (beyond 5 s) never counts and the step threshold misses; the sum shows them
    (about 170 s/h)."""

    def __init__(self, wall: Callable[[], float] = time.time, boot: Callable[[], float] | None = None) -> None:
        from sizeup.cloud.wallclock import boot_clock
        self._wall, self._boot = wall, boot or boot_clock
        self._last: tuple[float, float] | None = None
        self._steps: deque[float] = deque()
        self._backs: deque[tuple[float, float]] = deque()
        self._back_sum = 0.0
        self._lock = threading.Lock()

    @property
    def back_s(self) -> float:
        return round(max(0.0, self._back_sum), 2)

    def sample(self) -> int:
        """Look now; the count of backward steps in the last hour (back_s has the total)."""
        w, b = self._wall(), self._boot()
        with self._lock:
            if self._last is not None:
                gap = b - self._last[1]
                moved = (w - self._last[0]) - gap
                if 0 < gap <= MAX_GAP_S:
                    if moved < -(BACK_STEP_S + DRIFT * gap):
                        self._steps.append(w)
                    if moved < 0:
                        self._backs.append((w, -moved))
                        self._back_sum += -moved
            self._last = (w, b)
            while self._steps and w - self._steps[0] > HOUR_S:
                self._steps.popleft()
            while self._backs and w - self._backs[0][0] > HOUR_S:
                self._back_sum -= self._backs.popleft()[1]
            return len(self._steps)


class ClockReport:
    """What the state post carries as `clock`. get() never runs a command: the step count is sampled there (cheap) and
    the reading comes from a daemon thread that refreshes it every CACHE_S (started by the first get())."""

    def __init__(self, reader: Callable[[], dict] = read_clock, watch: StepWatch | None = None,
                 every: float = CACHE_S) -> None:
        self._read, self.watch, self._every = reader, watch or StepWatch(), every
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._cached: dict = {"synced": None, "reason": "starting"}
        self._at = time.monotonic()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                c = self._read()
            except Exception as e:
                c = {"synced": None, "reason": f"{type(e).__name__}"[:60]}
            with self._lock:
                self._cached, self._at = c, time.monotonic()
            self._stop.wait(self._every)

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="clock-report", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def get(self) -> dict:
        self.start()
        try:
            steps, back = self.watch.sample(), self.watch.back_s
        except Exception:
            steps = back = None
        with self._lock:
            out, at = dict(self._cached), self._at
        if out.get("last_sync_age_s") is not None:      # the age moves on between reads
            out["last_sync_age_s"] = round(out["last_sync_age_s"] + (time.monotonic() - at), 1)
        if steps is not None:
            out["back_steps_1h"], out["back_s_1h"] = steps, back
        return out
