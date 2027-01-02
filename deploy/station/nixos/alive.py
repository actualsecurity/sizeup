"""sizeup-alive.service: how did the last run of this PC end, and since when was it gone?

Once per start of the PC it says so in one line of its journal. After that it writes the time to a small file every minute, and
marks that file when the system is shut down. The file, not the journal, is the evidence: a power cut can damage a journal.
It names a cause only when something shows it: a crash trace the kernel left (systemd-pstore keeps them over the restart), or
the watchdog card's own note. Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

STATE = Path("/var/lib/sizeup-boot/alive.json")
TRACES = Path("/var/lib/systemd/pstore")
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
UPTIME = Path("/proc/uptime")
WATCHDOGS = Path("/sys/class/watchdog")
CARD_RESET = 0x20                      # WDIOF_CARDRESET: the card says it restarted the PC (not every card can)
EVERY_S = 60.0
PANIC = re.compile(r"Kernel panic - not syncing: ([^\r\n]{1,120})")


def load(path: Path = STATE) -> dict | None:
    """The last stamp; {} when there is none, None when it can't be read."""
    try:
        d = json.loads(path.read_text())
        return d if isinstance(d["boot"], str) and isinstance(d["at"], (int, float)) else None
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save(d: dict, path: Path = STATE) -> None:
    """On the disk before anything else happens: a power cut must find the old file or the new one."""
    tmp = path.with_name(path.name + ".new")
    with open(tmp, "w") as f:
        json.dump(d, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def traces(root: Path = TRACES) -> dict[str, Path]:
    """The crash traces on the disk, each under a name that no later one gets."""
    out = {}
    for p in sorted(root.rglob("dmesg*")):
        try:
            s = p.stat()
            if p.is_file():
                out[f"{p.relative_to(root)} {s.st_mtime_ns} {s.st_size}"] = p
        except OSError:
            pass
    return out


def crash(new: list[Path]) -> str:
    """What new crash traces show: "" when there are none."""
    for p in new:
        try:
            m = PANIC.search(p.read_text(errors="replace"))
        except OSError:
            continue
        if m:
            return f"kernel panic ({m[1].strip()})"
    return "the kernel left a crash trace" if new else ""


def watchdog(root: Path = WATCHDOGS) -> bool:
    for p in root.glob("watchdog*/bootstatus"):
        try:
            if int(p.read_text()) & CARD_RESET:
                return True
        except (OSError, ValueError):
            pass
    return False


def gone(seconds: float) -> str:
    if seconds < -120:
        return "how long it was gone is not known (the clock is behind)"
    m = max(0, round(seconds / 60))
    if m < 120:
        return f"gone about {m} min"
    return f"gone about {m // 60} h {m % 60} min" if m < 48 * 60 else f"gone about {m // 1440} days"


def report(last: dict | None, started: float, crashed: str, by_watchdog: bool) -> tuple[int, str]:
    """(journal priority, the line). last: load(); started: when this run of the PC began."""
    if last == {}:
        return 6, "no record of an earlier run"
    if last is None:
        return 4, "how the last run ended is not known: its record can't be read"
    alive = time.strftime("%Y-%m-%d %H:%M %Z", time.localtime(last["at"]))
    since = f"last alive {alive}, {gone(started - last['at'])}"
    if last.get("clean"):
        if crashed:
            # (while it was going down, or in a start after it that got no further)
            return 4, f"the last run was shut down properly, and a crash was recorded since: {crashed}; {since}"
        return 6, f"the last run was shut down properly; {since}"
    if crashed:
        why = crashed
    elif by_watchdog:
        why = "restarted by the hardware watchdog"
    else:
        why = "power lost, frozen or reset (nothing shows which)"
    return 4, f"the last run was NOT shut down: {why}; {since}"


def keep(stamp: dict, state: Path = STATE) -> None:
    """save(); on a full or read-only disk said and tried again next minute."""
    try:
        save(stamp, state)
    except OSError as e:
        print(f"<4>not stamped: {type(e).__name__}", file=sys.stderr, flush=True)


def start(boot: str, now: float, uptime: float, state: Path = STATE, root: Path = TRACES,
          watchdogs: Path = WATCHDOGS) -> dict:
    """Say how the last run ended (not again when only this service was restarted), and the first stamp of this one."""
    last = load(state)
    found = traces(root)
    if not last or last["boot"] != boot:
        seen = set(last.get("traces") or ()) if last else set()
        # with no record, old traces can't be told from new ones
        new = [p for k, p in found.items() if k not in seen] if last else []
        prio, line = report(last, now - uptime, crash(new), watchdog(watchdogs))
        print(f"<{prio}>{line}", flush=True)
    stamp = {"boot": boot, "at": now, "clean": False, "traces": list(found)}
    keep(stamp, state)
    return stamp


def shutting_down() -> bool:
    """The system is being shut down or restarted (and not only this service, at an update)."""
    for _ in range(3):                                # (no answer: the same stop signal hit systemctl too)
        try:
            r = subprocess.run(["systemctl", "is-system-running"], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return False
        if r.stdout.strip():
            return r.stdout.strip() == "stopping"
    return False


def main() -> int:
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    stamp = start(BOOT_ID.read_text().strip(), time.time(), float(UPTIME.read_text().split()[0]))
    while not stop.wait(EVERY_S):
        stamp["at"] = time.time()
        keep(stamp)
    stamp["at"], stamp["clean"] = time.time(), shutting_down()
    keep(stamp)
    return 0


if __name__ == "__main__":
    sys.exit(main())
