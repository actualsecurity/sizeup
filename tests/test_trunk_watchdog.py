"""GitHub #547: trunk-recorder stayed up and "ok" for 22 h while recording nothing, nothing restarted it, its own output
never reached the journal, and an absent dongle or a stalled rtl_fm said nothing (or the wrong thing).

The trunk-recorder service's watchdog (sizeup/radio/trunkrecd.py Watchdog): a fake trunk-recorder (FakePopen, from
tests/test_trunk_recorder_unit.py) that stops producing call files, call files made in a tmp capture directory with
their times set, its output fed as trunk-recorder writes it (tests/fixtures/trunk-recorder-sample.log's shape). Its lines
into the journal (Shipper). The FM receivers' absent / back / stall lines (sizeup/radio/fm.py) with a fake rtl_fm.
No radio hardware, no systemd."""

from __future__ import annotations

import json
import os
import stat
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from sizeup.config import ConfigError, load
from sizeup.radio import fm, trunkrecd
from sizeup.radio.fm import Channel, NfmReceiver
from tests.test_page import PAGING, hiss
from tests.test_trunk_recorder_unit import ask, supervisor

FIX = Path(__file__).parent / "fixtures"
T0 = 1_763_100_000.0               # a Friday afternoon (any time: the watchdog goes by the system's own call rate)
MIN = 60.0
HEAD = "[2026-11-14 15:55:01.123456] ({level})   [westchester]\t"


class Rig:
    """The county's supervisor running a fake trunk-recorder whose capture directory is tmp_path/cap."""

    def __init__(self, tmp_path, watch: str = ""):
        self.s, self.pop, self.logs = supervisor(tmp_path)
        work = tmp_path / "tr"
        c = json.loads((work / "config.json").read_text())
        self.cap = tmp_path / "cap"
        c["captureDir"] = str(self.cap)
        (work / "config.json").write_text(json.dumps(c, indent=2))
        conf = tmp_path / "config.toml"
        conf.write_text(conf.read_text() + watch)
        self.n = 0
        ask(tmp_path)

    def call(self, t: float, keep: bool = False) -> None:
        """A call trunk-recorder recorded at t: its "Concluding Recorded Call" line, then its WAV and JSON in
        captureDir/<system>/<y>/<m>/<d>/, which sizeup takes away seconds later (app.py _drop_recorder_files; keep:
        a bench without sizeup's clip store, where they stay)."""
        self.s.watchdog.line(HEAD.format(level="info") + "\x1b[0;34m2C\x1b[0m\tTG: \x1b[35m      9999\x1b[0m\t"
                             "Freq: 476.075000 MHz\t\x1b[33mConcluding Recorded Call\x1b[0m - Last Update: 4s\t"
                             "Recorder last write:4.51275\tCall Elapsed: 8", t)
        d = self.cap / "westchester" / "2026" / "11" / "14"
        new = [p for p in (d, *d.parents) if p != self.cap and self.cap in p.parents and not p.exists()]
        d.mkdir(parents=True, exist_ok=True)
        self.n += 1
        for ext in (".wav", ".json"):
            p = d / f"9999-{int(t)}_{self.n}{ext}"
            p.write_text("{}" if ext == ".json" else "")
            os.utime(p, (t, t))
            if not keep:
                p.unlink()
        for p in [d, *new]:                                   # (the directories changed at t, as on the station)
            os.utime(p, (t, t))

    def step(self, t: float, mono: float | None = None) -> dict:
        """One step at wall time t (the monotonic clock reads t too unless said: a wall clock step)."""
        return self.s.step(t, t if mono is None else mono)

    @property
    def starts(self) -> int:
        return len(self.pop.started)

    def watchdog_lines(self) -> list[str]:
        return [x for x in self.logs if x.startswith("p25: watchdog: ")]


def run(r: Rig, t0: float, t1: float, every: float = 30.0, calls_every: float | None = None, keep=False) -> None:
    """Step the service from t0 to t1 (and a call every calls_every, when given)."""
    t, next_call = t0, t0
    while t < t1:
        if calls_every is not None and t >= next_call:
            r.call(t, keep)
            next_call += calls_every
        r.step(t)
        t += every


# -- calls stop -----------------------------------------------------------------------------------------------------------

def test_a_busy_system_that_stops_writing_calls_is_restarted_once_after_its_limit_and_not_before(tmp_path):
    r = Rig(tmp_path)
    run(r, T0, T0 + 3 * 3600, calls_every=MIN)               # a call a minute for 3 h: 10 gaps = 10 min, under 15
    assert r.starts == 1 and r.watchdog_lines() == []
    last = r.s.watchdog.last_call
    assert last is not None and last >= T0 + 3 * 3600 - 2 * MIN
    lim, why = r.s.watchdog.limit(r.s._wcfg)
    assert lim == trunkrecd.WATCH_MIN_S and why.startswith("18") and "calls in the 3 h before the last" in why
    t = T0 + 3 * 3600
    while t < last + trunkrecd.WATCH_MIN_S - 1:                # the calls stop: nothing for 15 min less a second
        r.step(t)
        t += 30
    r.step(last + trunkrecd.WATCH_MIN_S - 1)
    assert r.starts == 1 and r.s.status["state"] == "ok"
    st = r.step(last + trunkrecd.WATCH_MIN_S + 30)
    assert st["state"] == "down" and st["detail"].startswith("watchdog restarted trunk-recorder: no new call file for 15")
    (line,) = r.watchdog_lines()
    assert line.startswith("p25: watchdog: no new call file for 15 min, 0 recording(s) begun, 0 other grant(s) "
                           "(limit 15 min: ")
    assert line.endswith("restarting trunk-recorder (1 of 3 this hour)")
    assert r.pop.signals and r.pop.started[0].code is not None   # the old one stopped (its process group)
    st = r.step(last + trunkrecd.WATCH_MIN_S + 31)
    assert st["state"] == "ok" and r.starts == 2 and st["restarts"] == 1
    assert st["watchdog"]["restarts_1h"] == 1 and st["watchdog"]["last"]["why"].startswith("no new call file")
    t = last + trunkrecd.WATCH_MIN_S + 31
    for k in range(20):                                        # the new one records again: no more restarts
        t += 30
        r.call(t)
        r.step(t)
    assert r.starts == 2 and len(r.watchdog_lines()) == 1


def test_a_quiet_night_with_a_low_baseline_is_restarted_at_most_once(tmp_path):
    """12 calls in 3 h (a 15 min mean gap) then a quiet 6 h: the limit is 10 gaps (2 h 30 min); the one restart
    with no call since doubles it (5 h), so the night isn't a restart loop."""
    r = Rig(tmp_path)
    run(r, T0, T0 + 3 * 3600, every=60.0, calls_every=15 * MIN)
    last = r.s.watchdog.last_call
    lim, _ = r.s.watchdog.limit(r.s._wcfg)
    assert lim == pytest.approx(10 * 15 * MIN)
    run(r, T0 + 3 * 3600, last + lim - 30, every=60.0)
    assert r.starts == 1                                       # 2 h 29 min of quiet: fine
    run(r, last + lim - 30, last + 6 * 3600, every=60.0)
    assert r.starts == 2 and len(r.watchdog_lines()) == 1
    assert "doubled" not in r.watchdog_lines()[0]
    lim2, why2 = r.s.watchdog.limit(r.s._wcfg)
    assert lim2 == pytest.approx(2 * lim) and "doubled 1×" in why2


def test_too_few_calls_for_a_rate_waits_the_longest(tmp_path):
    r = Rig(tmp_path)
    run(r, T0, T0 + 3 * 3600, every=60.0, calls_every=40 * MIN, keep=True)   # 5 calls in 3 h: no rate (files kept)
    last = r.s.watchdog.last_call
    lim, why = r.s.watchdog.limit(r.s._wcfg)
    assert lim == trunkrecd.WATCH_MAX_S and "too few for a rate" in why
    run(r, T0 + 3 * 3600, last + trunkrecd.WATCH_MAX_S - 60, every=120.0)
    assert r.starts == 1
    run(r, last + trunkrecd.WATCH_MAX_S - 60, last + trunkrecd.WATCH_MAX_S + 120, every=60.0)
    assert r.starts == 2


def test_the_limits_come_from_config_toml_and_zero_restarts_is_no_watchdog(tmp_path):
    r = Rig(tmp_path, "watchdog_min_min = 30\nwatchdog_max_min = 60\nwatchdog_factor = 5\nwatchdog_per_hour = 0\n")
    run(r, T0, T0 + 3 * 3600, calls_every=MIN)
    assert r.s._wcfg == {"min_s": 1800.0, "max_s": 3600.0, "factor": 5.0, "per_hour": 0}
    run(r, T0 + 3 * 3600, T0 + 8 * 3600, every=120.0)          # 5 h without a call: no watchdog
    assert r.starts == 1 and r.watchdog_lines() == []
    p = tmp_path / "c.toml"
    for bad in ("watchdog_min_min = 1", "watchdog_per_hour = 13", "watchdog_factor = true"):
        p.write_text(f"[p25]\n{bad}\n")
        with pytest.raises(ConfigError, match=f"p25.{bad.split()[0]}: a number from"):
            load(p)
    p.write_text("[p25]\nwatchdog_min_min = 20\nwatchdog_per_hour = 2\n")
    load(p)                                                    # sizeup-station accepts what the service reads


# -- stuck or quiet (#1705) --------------------------------------------------------------------------------------------

GRANTS = {"recording": "Starting P25 Recorder Num [3]\tTDMA: false\tSlot: 0\tQPSK: true",
          "encrypted": "\x1b[0;31mNot Recording: ENCRYPTED\x1b[0m - src: 1234567",
          "off": "Not recording talkgroup - Priority is -1.",
          "no_recorder": "Not recording talkgroup. Priority is 1 but only 0 recorders are available",
          "no_source": "\x1b[0;31mNot Recording: no source covering Freq\x1b[0m",
          "done": "\x1b[33mConcluding Recorded Call\x1b[0m - Last Update: 4s\tRecorder last write:4.5\tCall Elapsed: 8"}


def grant(r: Rig, t: float, kind: str) -> None:
    """trunk-recorder's line for a grant ("done": the end of a call it recorded), and no file."""
    r.n += 1
    r.s.watchdog.line(HEAD.format(level="info") + f"\x1b[0;34m{r.n}C\x1b[0m\tTG: \x1b[35m      9999\x1b[0m\t"
                      f"Freq: 476.075000 MHz\t{GRANTS[kind]}", t)


def go(r: Rig, t0: float, t1: float, each=None, cc: float | None = 40.0, every: float = 30.0) -> float:
    """Step from t0 to t1 with the control channel at cc; each(t) before every step. Returns t1."""
    t = t0
    while t < t1:
        if cc is not None:
            rate(r, t, cc)
        if each is not None:
            each(t)
        r.step(t)
        t += every
    return t1


def busy(r: Rig, cc: float | None = 40.0, every: float = 30.0) -> float:
    """3 h with a call a minute (the 15 min limit); returns its end."""
    nxt = [T0]

    def call(t):
        if t >= nxt[0]:
            grant(r, t, "recording")
            r.call(t)
            nxt[0] += MIN
    return go(r, T0, T0 + 3 * 3600, call, cc, every)


def test_a_quiet_night_with_the_control_channel_decoded_is_left_alone_for_an_hour(tmp_path):
    """December 2026: 11 of 12 restarts came between 2 and 7 am, on a system where nobody talked."""
    r = Rig(tmp_path)
    t = busy(r)
    last = r.s.watchdog.last_call
    assert r.s.watchdog.limit(r.s._wcfg)[0] == trunkrecd.WATCH_MIN_S       # (a restart after 15 min before #1705)
    for k, kind in enumerate(("encrypted", "off", "no_source") * 4):       # grants it is right not to record
        grant(r, t + k, kind)
    go(r, t, last + trunkrecd.WATCH_QUIET_S - 30)
    assert r.starts == 1 and r.s.status["watchdog"]["limit_s"] == trunkrecd.WATCH_QUIET_S
    (said,) = r.watchdog_lines()                                           # said once, and why
    assert said.startswith("p25: watchdog: no new call file for 15 min, 0 recording(s) begun, 12 other grant(s), "
                           "control channel 40/s: quiet, not restarted before 60 min")
    assert "9999" not in said and "1234567" not in said
    go(r, last + trunkrecd.WATCH_QUIET_S, last + trunkrecd.WATCH_QUIET_S + 60)      # the safety net
    assert r.starts == 2 and "restarting trunk-recorder (1 of 3 this hour)" in r.watchdog_lines()[-1]


def test_a_call_after_the_quiet_hour_starts_it_all_over(tmp_path):
    r = Rig(tmp_path)
    t = busy(r)
    t = go(r, t, t + 40 * MIN)
    assert len(r.watchdog_lines()) == 1
    grant(r, t, "encrypted")
    r.call(t)
    t = go(r, t, t + 40 * MIN)
    assert r.starts == 1 and len(r.watchdog_lines()) == 2                  # a new silence: said again
    assert "0 other grant(s)" in r.watchdog_lines()[1]                     # counted from the last file


def test_calls_that_end_without_a_file_restart_it_after_two_minutes(tmp_path):
    r = Rig(tmp_path)
    t = busy(r)
    r.step(t + 40)                                                         # (the last file seen)
    t += 60

    def dead(at):
        grant(r, at, "recording")
        grant(r, at, "done")
    t1 = go(r, t, t + 120, dead)                                           # 4 in 90 s
    dead(t1)
    r.step(t1 + 1)                                                         # the 5th: its file may still come
    assert r.watchdog_lines() == []
    r.step(t1 + trunkrecd.CALL_AFTER_S)
    r.step(t1 + trunkrecd.CALL_AFTER_S + 1)
    (line,) = r.watchdog_lines()
    assert line == ("p25: watchdog: 5 calls recorded and no call file in 2 min: restarting trunk-recorder "
                    "(1 of 3 this hour)")
    assert r.starts == 2
    # it didn't help: no second quick one, the old limit doubled, so a restart is left for a hung decoder
    t2 = go(r, t1 + 30, t1 + 29 * MIN, dead)
    assert r.starts == 2
    assert r.s.status["watchdog"]["since_file"]["concluded"] >= 60          # the hub hears of all of them, both runs
    t3 = go(r, t2, t2 + 3 * MIN, dead)
    assert r.starts == 3 and "no new call file for 30 min" in r.watchdog_lines()[-1]
    go(r, t3, t3 + 3 * MIN, cc=None)                                       # (and then it hangs)
    assert r.starts == 4 and "decoder hung?" in r.watchdog_lines()[-1]


def test_never_a_second_quick_restart_without_a_file_between():
    wd = trunkrecd.Watchdog()
    for k in range(trunkrecd.WATCH_STUCK_N):
        wd.line(HEAD.format(level="info") + "Concluding Recorded Call - Last Update: 4s", 100.0 + k)
    assert wd.stuck(300.0) == "5 calls recorded and no call file in 3 min"
    for kind, why in (("calls", "5 calls"), ("stuck", "")):                # only one for a stuck one counts
        wd.restarted(300.0, 300.0, kind, "x")
        assert wd.stuck(300.0).startswith(why) and bool(wd.stuck(300.0)) == bool(why)
    assert wd.stuck(9000.0) == ""                                          # no file since
    wd.dongles_back()                                                      # a fresh start
    assert wd.stuck(9000.0)


def test_the_quick_restart_is_the_countys_only():
    """On a weak system calls with nothing in them are common: each would look like a stuck recorder."""
    wd = trunkrecd.Watchdog(trunkrecd.SystemSupervisor.QUICK)
    for k in range(50):
        wd.line(HEAD.format(level="info") + "Concluding Recorded Call - Last Update: 4s", 100.0 + k)
    assert wd.stuck(900.0) == "" and trunkrecd.Supervisor.QUICK


def test_after_a_quiet_nights_restart_a_stuck_one_is_still_found_quickly(tmp_path):
    r = Rig(tmp_path)
    t = busy(r)
    t = go(r, t, t + 3600)
    assert r.starts == 2
    go(r, t, t + 4 * MIN, lambda at: grant(r, at, "done"))
    assert r.starts == 3 and "calls recorded and no call file" in r.watchdog_lines()[-1]


@pytest.mark.parametrize("quiet_min", [90, 170])
def test_a_slow_systems_hang_after_a_quiet_stretch_waits_no_second_limit(tmp_path, quiet_min):
    """Few calls: its limit is 3 h from the last file, and the end of the quiet adds 15 min at most."""
    r = Rig(tmp_path)
    nxt = [T0]

    def few(t):
        if t >= nxt[0]:
            r.call(t)
            nxt[0] += 25 * MIN
    t = go(r, T0, T0 + 3 * 3600, few, every=MIN)
    last = r.s.watchdog.last_call
    assert r.s.watchdog.limit(r.s._wcfg)[0] == trunkrecd.WATCH_MAX_S
    t = go(r, t, last + quiet_min * MIN, every=MIN)
    hang = t
    while r.starts == 1 and t < hang + 4 * 3600:
        rate(r, t, 40)
        grant(r, t, "no_recorder")
        r.step(t)
        t += MIN
    assert r.starts == 2 and t - last <= trunkrecd.WATCH_MAX_S + trunkrecd.WATCH_MIN_S + 3 * MIN


def test_the_quiet_hour_up_in_the_middle_of_a_call_waits_for_its_end(tmp_path):
    r = Rig(tmp_path)
    t = busy(r)
    last = r.s.watchdog.last_call
    t = go(r, t, last + 3600 - 20)
    grant(r, t, "recording")
    r.s.calls_open.line(f"[westchester]\t7C\tTG: 9999\tFreq: 476.075000 MHz\t{GRANTS['recording']}", t)
    t = go(r, t, t + 50, every=10.0)
    assert r.starts == 1 and not any("restarting" in x for x in r.watchdog_lines())
    r.s.calls_open.line(f"[westchester]\t7C\tTG: 9999\tFreq: 476.075000 MHz\t{GRANTS['done']}", t)
    r.call(t)
    go(r, t + 1, t + 60, every=10.0)
    assert r.starts == 1
    assert r.s.status["watchdog"]["since_file"] == {"concluded": 0}        # and the hub's count starts over


def test_a_call_that_never_ends_holds_the_restart_back_for_minutes_only(tmp_path):
    r = Rig(tmp_path)
    t = busy(r)
    last = r.s.watchdog.last_call
    t = go(r, t, last + 3600 - 20)
    grant(r, t, "recording")
    head = "[westchester]\t7C\tTG: 9999\tFreq: 476.075000 MHz\t"
    r.s.calls_open.line(head + GRANTS["recording"], t)
    t = go(r, t, last + 3600 + trunkrecd.CONFIG_WAIT_S - 10, lambda at: r.s.calls_open.line(head + "goes on", at))
    assert r.starts == 1
    go(r, t, t + 70, lambda at: r.s.calls_open.line(head + "goes on", at))
    assert r.starts == 2


def test_the_grants_of_an_earlier_run_go_with_the_next_file():
    wd = trunkrecd.Watchdog()
    wd.line(HEAD.format(level="info") + "Concluding Recorded Call - Last Update: 4s", 100.0)
    wd.started(0.0, "", None)
    assert wd.report(101.0, None)["since_file"] == {"concluded": 1}
    wd._new_file()
    assert wd.report(101.0, None)["since_file"] == {"concluded": 0}


def test_a_stuck_one_is_restarted_quickly_once_an_hour(tmp_path):
    r = Rig(tmp_path)
    t = busy(r)

    def dead(at):
        grant(r, at, "done")
    for k in range(3):                                                     # a file now and then, else nothing
        r.call(t)
        r.step(t + 31)
        t = go(r, t + 40, t + 5 * MIN, dead)
    assert r.starts == 2
    t = go(r, t, t + 50 * MIN, r.call)
    go(r, t + 10, t + 5 * MIN, dead)
    assert r.starts == 3


@pytest.mark.parametrize("after", [14 * MIN, 40 * MIN])
def test_the_first_calls_after_a_quiet_stretch_never_restart_it(tmp_path, after):
    """The limit of a system with calls counts from the end of the quiet, not from the last file before it."""
    r = Rig(tmp_path)
    t = busy(r)
    t = go(r, t, t + after)
    for k in range(3):
        grant(r, t + k, "recording")                                       # three at once, still talking
    t = go(r, t + 3, t + trunkrecd.WATCH_MIN_S - 60, every=10.0)
    assert r.starts == 1
    go(r, t, t + 2 * MIN)                                                  # never a file: now the 15 min are up
    assert r.starts == 2 and "3 recording(s) begun" in r.watchdog_lines()[-1]


@pytest.mark.parametrize("phase", range(0, 30, 5))
def test_a_dialogue_after_a_quiet_stretch_is_seen_before_any_verdict(tmp_path, phase):
    r = Rig(tmp_path)
    t = go(r, busy(r), T0 + 3 * 3600 + 40 * MIN + phase)
    for k in range(0, 120):                                                # a 7 s call every 9 s, each with its file
        at = t + k
        if k % 3 == 0:
            rate(r, at, 40)
        if k % 9 == 0:
            grant(r, at, "recording")
        if k % 9 == 7:
            r.call(at)
        r.step(at)
    assert r.starts == 1


@pytest.mark.parametrize("cc", [None, 1.0])
def test_a_short_gap_of_the_control_channel_in_a_quiet_night_is_no_restart(tmp_path, cc):
    r = Rig(tmp_path)
    t = busy(r)
    t = go(r, t, t + 40 * MIN)
    t = go(r, t, t + 80, cc=cc, every=5.0)                                 # under 2 min without a rate, or one too low
    t = go(r, t, t + 5 * MIN, every=5.0)
    assert r.starts == 1


@pytest.mark.parametrize("lull", [95, 110, 122])
def test_files_not_yet_looked_at_are_no_stuck_recorder(tmp_path, lull):
    """An empty call, a lull, then good calls seconds apart: their files came after the last look."""
    for phase in range(0, 30, 6):
        (tmp_path / f"{phase}").mkdir()
        r = Rig(tmp_path / f"{phase}")
        t = busy(r, every=MIN)
        rate(r, t + 40, 40)
        r.step(t + 40 + phase)
        t += 75 + phase
        grant(r, t, "done")
        for k in range(1, lull + 40):
            if k >= lull and (k - lull) % 6 == 0:
                r.call(t + k)
            if k % 3 == 0:
                rate(r, t + k, 40)
            r.step(t + k)
        assert r.starts == 1, phase


def test_a_restart_in_a_quiet_night_doubles_the_hour(tmp_path):
    r = Rig(tmp_path)
    t = busy(r)
    last = r.s.watchdog.last_call
    go(r, t, last + 3600 + 2 * 3600 - 60)
    assert r.starts == 2


def test_four_calls_with_nothing_in_them_are_no_stuck_recorder(tmp_path):
    """An empty call leaves no file either; then the old limit holds (calls to record: not a quiet system)."""
    r = Rig(tmp_path)
    t = busy(r)
    last = r.s.watchdog.last_call
    r.step(t + 40)
    for k in range(trunkrecd.WATCH_STUCK_N - 1):
        grant(r, t + 41 + k, "recording")
        grant(r, t + 42 + k, "done")
    go(r, t + 60, last + trunkrecd.WATCH_MIN_S - 1)
    assert r.starts == 1 and r.watchdog_lines() == []
    go(r, last + trunkrecd.WATCH_MIN_S, t + 40 + trunkrecd.WATCH_MIN_S + 31)
    (line,) = r.watchdog_lines()
    assert "min, 4 recording(s) begun, 0 other grant(s) (limit 15 min" in line


def test_one_long_call_is_no_stuck_recorder(tmp_path):
    r = Rig(tmp_path)
    t = busy(r)
    r.step(t + 40)
    for k in range(6):
        grant(r, t + 41 + k, "recording")                                  # begun, none of them ended
    go(r, t + 60, t + 10 * MIN)
    assert r.starts == 1 and r.watchdog_lines() == []


def test_no_recorder_free_is_not_quiet(tmp_path):
    """Every recorder hung: each grant finds none free."""
    r = Rig(tmp_path)
    t = busy(r)
    r.step(t + 40)
    for k in range(3):
        grant(r, t + 41 + k, "no_recorder")
    go(r, t + 60, t + 40 + trunkrecd.WATCH_MIN_S + 31)
    (line,) = r.watchdog_lines()
    assert "0 recording(s) begun, 3 with no recorder free, 0 other grant(s)" in line and r.starts == 2


def test_quiet_needs_a_control_channel_that_is_decoded(tmp_path):
    """No rate known (an old config.json logs only low ones): no grant heard says nothing, and the old limit holds."""
    r = Rig(tmp_path)
    t = busy(r, cc=None)
    go(r, t, r.s.watchdog.last_call + trunkrecd.WATCH_MIN_S + 31, cc=None)
    assert r.starts == 2 and not any("quiet" in x for x in r.watchdog_lines())


def test_a_lost_control_channel_is_no_quiet_system(tmp_path):
    r = Rig(tmp_path)
    t = busy(r)
    wd, cfg = r.s.watchdog, r.s._wcfg
    t = go(r, t, t + 50, cc=1.0, every=10.0)
    assert wd.silence(t, cfg)[2]                                           # a short dip: still quiet
    t = go(r, t, t + 30, cc=1.0, every=10.0)
    assert wd.silence(t, cfg) == (trunkrecd.WATCH_MIN_S, wd.limit(cfg)[1], False)
    go(r, t, t + 10 * MIN, cc=1.0, every=10.0)                             # and its own rule still restarts it
    assert r.starts == 2 and "control channel lost" in r.watchdog_lines()[0]


def test_the_quiet_hour_never_goes_over_the_configured_longest(tmp_path):
    r = Rig(tmp_path, "watchdog_max_min = 30\n")
    t = busy(r)
    last = r.s.watchdog.last_call
    go(r, t, last + 30 * MIN - 30)
    assert r.starts == 1
    go(r, last + 30 * MIN, last + 30 * MIN + 31)
    assert r.starts == 2


def test_a_wall_clock_set_back_hides_no_new_file(tmp_path):
    """Its files then look older than the last one: still files, so no stuck recorder."""
    r = Rig(tmp_path)
    t = busy(r)
    r.step(t + 40)
    for k in range(10):
        at = t + 60 + 30 * k
        rate(r, at, 40)
        r.call(at - 3600)                                                  # (written an hour "ago")
        for _ in range(2):
            grant(r, at, "done")
        r.step(at - 3600, at)
    assert r.starts == 1 and not any("no call file in" in x for x in r.watchdog_lines())


def test_what_the_hub_is_told_of_the_grants():
    assert trunkrecd.grants_heard({"recording": 4, "concluded": 2, "no_recorder": 1, "encrypted": 7, "off": 2}) == {
        "wanted": 5, "other": 9}
    assert trunkrecd.grants_heard({"concluded": "x", "off": True}) == {"wanted": 0, "other": 0}


# -- the control channel ------------------------------------------------------------------------------------------------

def rate(r: Rig, t: float, n: float) -> None:
    """A decode rate line as trunk-recorder writes it (the drain's thread feeds them in the service)."""
    r.s.watchdog.line(HEAD.format(level="info") + f"Control Channel Message Decode Rate: {n:g}/sec, count:  {int(n * 3)}",
                      t)


def test_a_hung_decoder_is_restarted_and_the_hours_cap_holds(tmp_path):
    """Every rate is logged ("controlWarnRate": -1, now in config.json): none for 2 min is a hung decoder. At most 3
    restarts in an hour, the cap said once; the next one an hour after the first."""
    r = Rig(tmp_path)
    r.step(T0)
    for k in range(10):
        rate(r, T0 + 3 * k, 38)
        r.step(T0 + 3 * k)
    hung = T0 + 27
    r.step(hung + trunkrecd.CC_SILENT_S - 1)
    assert r.starts == 1
    t = hung + trunkrecd.CC_SILENT_S
    r.step(t)
    assert r.starts == 1 and r.s.status["state"] == "down"
    assert r.watchdog_lines() == ["p25: watchdog: no control channel decode rate logged for 2 min (decoder hung?): "
                                  "restarting trunk-recorder (1 of 3 this hour)"]
    starts = [t]
    while t < hung + 3600 + 200:                               # each new one hangs too
        t += 10
        r.step(t)
        if r.s.status["state"] == "down" and r.s.status["detail"].startswith("watchdog"):
            starts.append(t)
    restarted = [x for x in r.logs if x.endswith("this hour)")]
    assert len(restarted) == 4                                 # 3 in the first hour, the 4th an hour after the 1st
    assert restarted[2].endswith("(3 of 3 this hour)") and restarted[3].endswith("(3 of 3 this hour)")
    capped = [x for x in r.logs if "not restarted" in x]
    assert len(capped) == 1 and capped[0].endswith("not restarted: 3 restart(s) in the last hour")
    assert starts[3] - starts[0] >= 3600


def test_healthy_rates_and_an_old_config_never_trip_it(tmp_path):
    r = Rig(tmp_path)
    r.step(T0)
    for k in range(1200):                                      # an hour of healthy rates, every 3 s
        rate(r, T0 + 3 * k, 35 + k % 5)
        if k % 10 == 0:
            r.call(T0 + 3 * k)
        r.step(T0 + 3 * k)
    assert r.starts == 1 and r.watchdog_lines() == []
    (tmp_path / "old").mkdir()
    r2 = Rig(tmp_path / "old")
    r2.step(T0)
    rate(r2, T0 + 3, 7)                                        # only the low ones logged (the default warn rate):
    run(r2, T0 + 3, T0 + 600, calls_every=MIN)                 # no line for minutes is no fault
    assert r2.starts == 1 and r2.watchdog_lines() == []


def test_the_control_channel_lost_for_ten_minutes_is_restarted(tmp_path):
    r = Rig(tmp_path)
    r.step(T0)
    t = T0
    while t < T0 + trunkrecd.CC_LOST_RESTART_S + 30:
        rate(r, t, 0)
        if t < T0 + 30:                                        # (the calls stop with it)
            r.call(t)
        r.step(t)
        t += 3
        if r.watchdog_lines():
            break
    (line,) = r.watchdog_lines()
    assert line.startswith("p25: watchdog: control channel lost (under 2 msg/s) for 10 min")
    assert t - 3 >= T0 + trunkrecd.CC_LOST_RESTART_S


# -- its lines into the journal ------------------------------------------------------------------------------------------

def test_its_own_lines_reach_the_journal_filtered_and_rate_limited():
    said: list[str] = []
    sh = trunkrecd.Shipper(said.append)
    for line in (FIX / "trunk-recorder-sample.log").read_text().splitlines():   # calls, grants, aliases: none
        sh.line(line, T0)
    sh.line(HEAD.format(level="info") + "SIZEUP-UNIT westchester 1234567 call 9999", T0)
    assert said == []
    sh.line(HEAD.format(level="info") + "Control Channel Message Decode Rate: 38/sec, count:  114", T0)
    assert said == ["p25: trunk-recorder: control channel decode rate 38/s"]
    for k in range(1, 100):                                    # healthy, every 3 s: not one line each
        sh.line(HEAD.format(level="info") + "Control Channel Message Decode Rate: 37/sec, count:  111", T0 + 3 * k)
    assert len(said) == 1
    t = T0 + 300
    sh.line(HEAD.format(level="error") + "Control Channel Message Decode Rate: 0/sec, count:  0", t)
    assert said[-1] == "p25: trunk-recorder: control channel lost: 0/s"
    sh.line(HEAD.format(level="error") + "Retuning to Control Channel: 476.112500 MHz", t + 1)
    for k in range(20):                                        # retuning every 3 s: one line, the rest counted
        sh.line(HEAD.format(level="error") + "Retuning to Control Channel: 476.212500 MHz", t + 3 * k + 2)
    sh.line(HEAD.format(level="error") + "Control Channel Message Decode Rate: 40/sec, count:  120", t + 30)
    assert said[-2:] == ["p25: trunk-recorder: control channel lost: 0/s",
                         "p25: trunk-recorder: (error) [westchester] Retuning to Control Channel: 476.112500 MHz"]
    sh.line(HEAD.format(level="info") + "Control Channel Message Decode Rate: 40/sec, count:  120", t + 61)
    assert said[-1] == "p25: trunk-recorder: control channel back: 40/s"
    n = len(said)
    for k in range(25):                                        # 25 different errors in one window: SHIP_BURST shown
        sh.line(HEAD.format(level="error") + f"recorder error kind {chr(65 + k)}: unit 1234567 on 476.075000 MHz", t + 70)
    sh.line(HEAD.format(level="warning") + "something else", t + 71)
    shown = said[n:]
    assert len(shown) <= trunkrecd.SHIP_BURST
    assert all("1234567" not in x and "#" in x for x in shown if "unit" in x)        # radio IDs masked
    assert all("476.075000 MHz" in x for x in shown if "unit" in x)                  # frequencies kept
    sh.tick(t + 70 + trunkrecd.SHIP_WINDOW_S)
    assert said[-1].startswith("p25: trunk-recorder: ") and " more line(s) like these in " in said[-1]
    assert said[-1].endswith(" min (trunk-recorder.log)") and int(said[-1].split()[2]) == 20 + 16 + 1   # retunes, errors past the burst, the warning
    sh.line(HEAD.format(level="info") + "Control Channel Message Decode Rate: 39/sec, count:  117",
            t + 61 + trunkrecd.RATE_LOG_S)
    assert said[-1].startswith("p25: trunk-recorder: control channel 39/s (last 30 min: ")


def test_the_supervisor_drains_its_output_into_the_journal(tmp_path):
    """The real drain thread: a trunk-recorder stand-in that prints a healthy rate, a call and an error."""
    r = Rig(tmp_path)

    class Out:
        def __init__(self, lines):
            self.lines = [x.encode() + b"\n" for x in lines] + [b""]

        def readline(self):
            return self.lines.pop(0) if self.lines else b""

    proc_lines = [HEAD.format(level="info") + "Control Channel Message Decode Rate: 38/sec, count:  114",
                  (FIX / "trunk-recorder-sample.log").read_text().splitlines()[0],
                  HEAD.format(level="error") + "Failed to open audio file for unit 1234567"]
    pop = r.pop
    orig = pop.__call__

    def popen(argv, **kw):
        p = orig(argv, **kw)
        p.stdout = Out(proc_lines)
        return p
    r.s.popen = popen
    r.step(T0)
    r.s._drain_thread.join(timeout=5)
    tr = [x for x in r.logs if x.startswith("p25: trunk-recorder: ")]
    assert tr == ["p25: trunk-recorder: control channel decode rate 38/s",
                  "p25: trunk-recorder: (error) [westchester] Failed to open audio file for unit #"]
    assert r.s.watchdog.cc_all is True


# -- the FM receivers: a dongle gone, back, a stall ---------------------------------------------------------------------

class QuickStop(threading.Event):
    """The receiver's stop event with its 15 s waits made short."""

    def wait(self, timeout=None):
        return super().wait(min(timeout or 0.01, 0.01))


def fake_rtl_fm(tmp_path, absent_runs: int, audio_s: float = 3.0) -> str:
    """An "rtl_fm" whose first absent_runs runs find no dongle (as rtl_fm says it), then one that gives audio and hangs."""
    raw = tmp_path / "audio.raw"
    raw.write_bytes((np.clip(hiss(audio_s), -1, 1) * 32767).astype("<i2").tobytes())
    n = tmp_path / "runs"
    n.write_text("0")
    exe = tmp_path / "rtl_fm"
    exe.write_text(f'#!/bin/sh\nk=$(cat "{n}")\necho $((k+1)) > "{n}"\n'
                   f'if [ "$k" -lt {absent_runs} ]; then echo "No supported devices found." >&2; exit 1; fi\n'
                   f'cat "{raw}"\nexec sleep 30\n')
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return str(exe)


def wait_for(pred, s=20.0):
    end = time.monotonic() + s
    got = pred()
    while not got and time.monotonic() < end:                  # the first true one counts: never asked again
        time.sleep(0.02)
        got = pred()
    return got


def test_a_dongle_gone_is_said_once_and_once_when_it_is_back(tmp_path):
    events: list[str] = []
    r = NfmReceiver(fake_rtl_fm(tmp_path, absent_runs=5), "", None, Channel(470.2, "South 2"), lambda c, s: None,
                    events.append, **PAGING)
    r._stop = QuickStop()
    r.start()
    try:
        assert wait_for(lambda: any("back after" in e for e in events))
        gone = [e for e in events if "not connected" in e]
        assert gone == ["South 2: dongle 'any' not connected (looking again every 15 s)"]   # 5 looks, one line
        back = [e for e in events if "back after" in e]
        assert len(back) == 1 and back[0].startswith("South 2: dongle 'any' back after ")
    finally:
        r.stop()


def test_a_dongle_not_plugged_in_at_the_lookup_is_said_once(tmp_path):
    events: list[str] = []
    looks = {"n": 0}

    def find():
        looks["n"] += 1
        return None if looks["n"] <= 4 else "0"
    find.label = "FG Spare"
    r = NfmReceiver(fake_rtl_fm(tmp_path, absent_runs=0), find, None, Channel(470.2, "FG1"), lambda c, s: None,
                    events.append, **PAGING)
    r._stop = QuickStop()
    r.start()
    try:
        assert wait_for(lambda: any("back after" in e for e in events))
        assert [e for e in events if "not plugged in" in e] == ["FG1: SDR 'FG Spare' not plugged in (looking again every 15 s)"]
        assert len([e for e in events if "back after" in e]) == 1 and looks["n"] >= 5
    finally:
        r.stop()


def test_a_stall_is_said_as_a_stall_not_a_stop(tmp_path, monkeypatch):
    events: list[str] = []
    monkeypatch.setattr(fm, "STALL_S", 0.5)
    r = NfmReceiver(fake_rtl_fm(tmp_path, absent_runs=0, audio_s=1.0), "", None, Channel(470.2, "South 2"),
                    lambda c, s: None, events.append, **PAGING)
    r.start()
    try:
        assert wait_for(lambda: any(e.startswith("South 2 down") for e in events))
        down = next(e for e in events if e.startswith("South 2 down"))
        assert down == "South 2 down: rtl_fm stalled: no audio for 0.5 s"
        assert "stopped" not in down
    finally:
        r.stop()


# -- review fixes ----------------------------------------------------------------------------------------------------

def test_radio_ids_are_masked_before_a_full_stop_and_rates_and_frequencies_stay():
    said: list[str] = []
    sh = trunkrecd.Shipper(said.append)
    sh.line(HEAD.format(level="error") + "Failed to open audio file for Unit 1234567.", T0)
    sh.line(HEAD.format(level="warning") + "source center 477193750 rate: 2400000 · 476075000 Hz · 38/sec", T0)
    assert said == ["p25: trunk-recorder: (error) [westchester] Failed to open audio file for Unit #.",
                    "p25: trunk-recorder: (warning) [westchester] source center 477193750 rate: 2400000 · "
                    "476075000 Hz · 38/sec"]
    from sizeup.cloud import health
    from sizeup.radio import systems
    assert health.no_ids is trunkrecd.no_ids and systems.no_ids is trunkrecd.no_ids          # one copy


def test_a_wall_clock_step_is_no_hung_decoder(tmp_path):
    """NTP, or WSL2 resyncing after the host slept, moves the wall clock 150 s at once: the decoder logged 3 s ago."""
    r = Rig(tmp_path)
    r.step(T0)
    for k in range(20):
        rate(r, T0 + 3 * k, 38)
        r.step(T0 + 3 * k)
    m = T0 + 60
    rate(r, m, 38)
    r.step(m + 150, mono=m + 1)                                # the wall clock jumps 150 s; 1 s has really passed
    for k in range(1, 20):
        rate(r, m + 3 * k, 38)
        r.step(m + 150 + 3 * k, mono=m + 3 * k)
    assert r.starts == 1 and r.watchdog_lines() == []


def test_the_control_channel_lost_for_hours_backs_off():
    """A dead site or antenna: restarting can't fix it. 10 min, then 20, 40, 80, 160: 5 restarts in 6 h, not 18."""
    wd = trunkrecd.Watchdog()
    cfg = trunkrecd.watch_settings({})
    wd.started(T0, "", "k")
    started, n, t = T0, 0, T0
    while t < T0 + 6 * 3600:
        wd.line(HEAD.format(level="error") + "Control Channel Message Decode Rate: 0/sec, count:  0", t)
        kind, why = wd.fault(t, t, started, started, cfg)
        if kind and wd.allowed(t, cfg):
            assert kind == "control"
            wd.restarted(t, t, kind, why)
            wd.started(t, "", "k")
            started, n = t, n + 1
        t += 3
    assert n == 5 and wd.lost_limit() == 32 * trunkrecd.CC_LOST_RESTART_S
    for k in range(250):                                       # it decodes well for over 10 min: back to 10 min
        wd.line(HEAD.format(level="info") + "Control Channel Message Decode Rate: 38/sec, count:  114", t + 3 * k)
    assert wd.lost_limit() == trunkrecd.CC_LOST_RESTART_S


def test_calls_concluded_but_no_files_written_still_back_off(tmp_path):
    """trunk-recorder keeps logging "Concluding Recorded Call" but writes no file: each restart doubles the limit
    (only a new file ends that)."""
    r = Rig(tmp_path)
    run(r, T0, T0 + 3 * 3600, calls_every=MIN)
    lim1, _ = r.s.watchdog.limit(r.s._wcfg)
    t = T0 + 3 * 3600
    while not r.watchdog_lines():
        r.s.watchdog.line(HEAD.format(level="info") + "Concluding Recorded Call - Last Update: 4s", t)   # no file
        r.step(t)
        t += 30
    r.s.watchdog.line(HEAD.format(level="info") + "Concluding Recorded Call - Last Update: 4s", t)
    lim2, why2 = r.s.watchdog.limit(r.s._wcfg)
    assert lim2 == 2 * lim1 and "doubled 1×" in why2
    r.step(t + 30)                                             # (started again)
    r.call(t + 60)                                             # a file again: back to its limit
    r.step(t + 60)
    assert r.s.watchdog.limit(r.s._wcfg)[0] == lim1


def test_a_receiver_stopped_while_its_dongle_is_gone_forgets_it():
    events: list[str] = []
    r = NfmReceiver("rtl_fm", "", None, Channel(470.2, "South 2"), lambda c, s: None, events.append, **PAGING)
    r._absent("dongle 'any' not connected")
    r.stop()
    assert r._gone is None
