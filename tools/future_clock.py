#!/usr/bin/env python3
"""Run a command on a future date, to find date bombs months ahead (#1744).

    python tools/future_clock.py run DATE [--] COMMAND...   COMMAND with the wall clock starting at DATE
    python tools/future_clock.py dates                      the dates .github/workflows/future-dates.yml runs, from today
    python tools/future_clock.py report DIR                 the issue's text from that run's junit reports

DATE is a name from `dates` (new-year, leap-day, spring-forward, fall-back, new-years-eve) or a New York time such as
2028-02-29T12:00. The clock keeps running from there. `run` compiles tools/future_clock.c and preloads it, so Python,
SQLite and child processes read the same clock; before the command it checks that they do, and stops if not.

For example, the whole of one test file at the turn of the year:
    python tools/future_clock.py run new-years-eve -- python -m pytest -q tests/test_cad.py

Not covered: statically linked programs (Litestream) and children started without this environment keep today's clock;
macOS drops the preload in its protected programs (/bin/sh and what they start); GitHub's own services and any network
peer are on today's. Monotonic clocks are left alone.
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
NY = ZoneInfo("America/New_York")
PRELOAD = "DYLD_INSERT_LIBRARIES" if sys.platform == "darwin" else "LD_PRELOAD"


def _sunday(year: int, month: int, nth: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(6 - first.weekday()) % 7 + 7 * (nth - 1))


def _next(today: date, make) -> datetime:
    """The first of make(this year), make(next year), ... on a day after today (make may give None: no such day)."""
    for year in range(today.year, today.year + 9):
        when = make(year)
        if when is not None and when.date() > today:
            return when
    raise ValueError("no such date")


def dates(today: date) -> dict[str, datetime]:
    """Name -> the New York time a run starts at. Just before a change, so the run goes through it."""
    def at(day: date, hour: int, minute: int = 0) -> datetime:
        return datetime(day.year, day.month, day.day, hour, minute, tzinfo=NY)

    def leap(year: int) -> datetime | None:
        try:
            return datetime(year, 2, 29, 12, tzinfo=NY)
        except ValueError:
            return None

    return {
        "new-year": at(date(today.year + 1, 1, 4), 12),
        "leap-day": _next(today, leap),
        "spring-forward": _next(today, lambda y: at(_sunday(y, 3, 2), 1, 58)),     # 02:00 does not exist
        "fall-back": _next(today, lambda y: at(_sunday(y, 11, 1), 1, 58)),         # the first 01:58 of the two
        "new-years-eve": _next(today, lambda y: at(date(y, 12, 31), 23, 58)),
    }


def when(name: str, today: date) -> datetime:
    known = dates(today)
    if name in known:
        return known[name]
    t = datetime.fromisoformat(name)
    return t if t.tzinfo else t.replace(tzinfo=NY)


def build(into: Path) -> Path:
    ready = os.environ.get("SIZEUP_CLOCK_LIB")     # built before (a CI container without a compiler: ui.yml)
    if ready:
        return Path(ready).resolve()
    lib = into / ("future_clock.dylib" if sys.platform == "darwin" else "future_clock.so")
    flag = "-dynamiclib" if sys.platform == "darwin" else "-shared"
    subprocess.run([os.environ.get("CC", "cc"), flag, "-fPIC", "-O2", "-Wall", "-fno-delete-null-pointer-checks", "-o", str(lib),
                    str(HERE / "future_clock.c")], check=True)
    return lib


def environment(lib: Path, start: datetime, now: float | None = None) -> dict[str, str]:
    before = os.environ.get(PRELOAD, "")
    # (inside a shifted run, time.time() is already ahead by that run's shift: its library stays, the number changes)
    shift = _shift_to(start, _shifted_already(), now)
    preload = before if "future_clock" in before else f"{lib}:{before}" if before else str(lib)
    return {**os.environ, PRELOAD: preload, "SIZEUP_CLOCK_SHIFT": str(shift)}


def _shift_to(start: datetime, already: int, now: float | None = None) -> int:
    return math.ceil(start.timestamp() - (time.time() if now is None else now)) + already


_PROBE = """
import json, os, sqlite3, subprocess, sys, tempfile, time
from datetime import datetime
child = subprocess.run([sys.executable, "-c", "import time; print(time.time())"], capture_output=True, text=True)
with tempfile.NamedTemporaryFile() as f:
    mtime = os.stat(f.name).st_mtime
    os.utime(f.name, (1000000000, 1000000000))
    kept = os.stat(f.name).st_mtime
m = time.monotonic()
time.sleep(0.05)
print(json.dumps({"time": time.time(), "datetime": datetime.now().timestamp(), "child": float(child.stdout),
    "sqlite": float(sqlite3.connect(":memory:").execute("select (julianday('now') - 2440587.5) * 86400").fetchone()[0]),
    "file": mtime, "utime": kept, "slept": time.monotonic() - m}))
"""


def _shifted_already() -> int:
    """The shift this process itself runs under (a `run` inside a `run`), else 0."""
    return int(os.environ.get("SIZEUP_CLOCK_SHIFT", "0")) if "future_clock" in os.environ.get(PRELOAD, "") else 0


def check(env: dict[str, str]) -> None:
    """The clock really moved (else the run would pass on today's date and prove nothing)."""
    r = subprocess.run([sys.executable, "-c", _PROBE], env=env, capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise SystemExit(f"future_clock: the check failed:\n{r.stderr}")
    seen = json.loads(r.stdout)
    want = time.time() - _shifted_already() + int(env["SIZEUP_CLOCK_SHIFT"])
    wrong = [k for k in ("time", "datetime", "child", "sqlite", "file") if abs(seen[k] - want) > 30]
    if seen["utime"] != 1000000000:
        wrong.append("utime")
    if not 0.04 < seen["slept"] < 30:
        wrong.append("monotonic")
    if wrong:
        raise SystemExit(f"future_clock: the clock is wrong for {', '.join(wrong)}: {seen}, wanted about {want}")


def browsers() -> None:
    """Which of Playwright's browsers read the same clock as Python (run under `run`): a warning for one that doesn't,
    whose browser tests would then fail on the difference rather than on a date."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        for kind, args in ((p.chromium, ["--disable-audio-output"]), (p.webkit, [])):
            b = kind.launch(args=args)
            apart = b.new_page().evaluate("Date.now()") / 1000 - time.time()
            b.close()
            print(f"{kind.name}: {apart:+.0f} s from Python's clock")
            if abs(apart) > 30:
                print(f"::warning::{kind.name} is not on the moved clock: its browser tests are not to be trusted here")


def failures(directory: Path) -> dict[str, list[str]]:
    """Date name -> failed tests, from junit reports at DIRECTORY/<date>_<part>/*.xml."""
    found: dict[str, set[str]] = {}
    for report in sorted(directory.glob("*/*.xml")):
        name = report.parent.name.split("_")[0]
        for case in ET.parse(report).iter("testcase"):
            if case.find("failure") is not None or case.find("error") is not None:
                test = case.get("file") or case.get("classname", "")
                found.setdefault(name, set()).add(f"{test}::{case.get('name', '')}")
    return {k: sorted(v) for k, v in found.items()}


def report(directory: Path, starts: dict[str, str], failed_parts: str, url: str) -> str:
    """The issue's text: dates and test names only (never a test's output: the repo is public)."""
    found = failures(directory)
    lines = ["The test suite failed on a future date. Fix it before that day comes: a test sets its own clock, or "
             "takes the value from what it made.", "", f"Run: {url}", ""]
    for name, tests in found.items():
        lines += [f"## {name} ({starts.get(name, '?')} New York)", ""]
        lines += [f"- `{t}`" for t in tests[:50]]
        if len(tests) > 50:
            lines.append(f"- and {len(tests) - 50} more")
        lines.append("")
    if failed_parts:
        lines += [f"Jobs that failed (a crash or a timeout leaves no test name): {failed_parts}", ""]
    lines += ["To run one here: `python tools/future_clock.py run DATE -- python -m pytest -q <file>` "
              "(DATE: a heading's name, or its time as 2028-02-29T12:00)."]
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    today = datetime.now(NY).date()
    if argv == ["dates"]:
        print(json.dumps({k: v.strftime("%Y-%m-%dT%H:%M") for k, v in dates(today).items()}))
        return 0
    if argv == ["browsers"]:
        browsers()
        return 0
    if len(argv) == 2 and argv[0] == "report":
        print(report(Path(argv[1]), json.loads(os.environ.get("STARTS") or "{}"), os.environ.get("FAILED_JOBS", ""),
                     os.environ.get("RUN_URL", "")), end="")
        return 0
    if len(argv) >= 3 and argv[0] == "run":
        command = argv[3:] if argv[2] == "--" else argv[2:]
        start = when(argv[1], today)
        with tempfile.TemporaryDirectory(prefix="future-clock-") as tmp:
            env = environment(build(Path(tmp)), start)
            check(env)
            print(f"future_clock: the clock starts at {start.isoformat()}", file=sys.stderr, flush=True)
            # (the shift is fixed again after the compile and the check, so the run starts at the date asked for)
            env["SIZEUP_CLOCK_SHIFT"] = str(_shift_to(start, _shifted_already()))
            return subprocess.run(command, env=env).returncode
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
