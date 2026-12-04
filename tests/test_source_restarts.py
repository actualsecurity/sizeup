"""Station restarts and the incident adapters' log-on budget (#1112): the start times kept across restarts
(sizeup/sources/starts.py), the first start after restarts held while they crowd the budget, the adapter's own "until"
(Health.until) through the runner, the station's status, the hub's Health and Stations card, and the warnings before a
command that restarts the station. A fake adapter and invented times only; no network."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from sizeup import tz
from sizeup.cloud import health as health_mod
from sizeup.cloud.station import StationLink, source_rows
from sizeup.cloud.stationview import brief
from sizeup.sources import Health
from sizeup.sources import starts as starts_mod
from sizeup.sources.runner import SourceRunner
from sizeup.sources.starts import BUDGET, FILE, FREE, StartLog, allowed, budget_of, check_budget
from tests.fake_feed import FakeFeed

ROOT = Path(__file__).resolve().parents[1]
T0 = 1_790_000_000.0          # an invented wall-clock time


class Clock:
    def __init__(self, t: float = T0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def starts_at(tmp_path, *times, budget=None) -> Path:
    p = tmp_path / FILE
    p.write_text(json.dumps({"v": 1, "starts": list(times), "budget": list(budget) if budget else None}))
    return p


# -- the hold ------------------------------------------------------------------------------------------------------------

def test_a_boot_and_a_couple_of_restarts_are_never_held(tmp_path):
    clock = Clock()
    log = StartLog(tmp_path / FILE, clock=clock)
    assert log.hold_until() == 0.0                       # nothing kept: a first boot
    log.record()
    for _ in range(FREE - 1):                            # restarts a minute apart
        clock.t += 60
        log = StartLog(tmp_path / FILE, clock=clock)
        assert log.hold_until() == 0.0
        log.record()
    clock.t += 60                                        # the next start in the window is spaced from the last
    n, w = BUDGET
    assert StartLog(tmp_path / FILE, clock=clock).hold_until() == pytest.approx(T0 + 60 * (FREE - 1) + w / n)


def test_deploys_12_min_apart_are_never_held(tmp_path):
    made = simulate(tmp_path / FILE, [T0 + i * 720.0 for i in range(12)], [])
    assert made == [T0 + i * 720.0 for i in range(12)]


def simulate(path: Path, restarts: list[float], lines: list[str]) -> list[float]:
    """Each restart a new process reading the file; a held start goes ahead at its lift only if no restart comes first."""
    made = []
    for i, at in enumerate(restarts):
        clock = Clock(at)
        log = StartLog(path, log=lines.append, clock=clock)
        lift = log.hold_until() or at
        nxt = restarts[i + 1] if i + 1 < len(restarts) else float("inf")
        if lift < nxt:
            clock.t = lift
            made.append(log.record())
    return made


def test_a_restart_loop_of_9_restarts_in_25_min_spaces_the_starts_and_never_bursts(tmp_path):
    lines: list[str] = []
    restarts = [T0 + i * 170.0 for i in range(9)]       # 9 restarts in about 25 min, then it settles
    made = simulate(tmp_path / FILE, restarts, lines)
    n, w = BUDGET
    assert made[:FREE] == restarts[:FREE]                 # a boot and a couple of restarts: at once
    assert made[FREE:] == [restarts[FREE - 1] + w / n, restarts[FREE - 1] + 2 * w / n]   # then spaced window/count
    assert made[-1] - restarts[-1] < 15 * 60              # and it runs soon after the loop ends
    for t in made:                                        # never more than the station's share in any window
        assert sum(1 for x in made if t <= x < t + w) <= allowed(n) < n
    assert not lines                                      # (nothing unreadable)


def test_the_adapters_own_budget_is_kept_for_the_next_start(tmp_path):
    class Tight(FakeFeed):
        logon_budget = (3, 1800)

    class Loose(FakeFeed):
        logon_budget = (20, 3600.0)

    clock = Clock()
    log = StartLog(tmp_path / FILE, clock=clock)
    log.record()
    log.learn([Loose(), Tight(), FakeFeed()])
    again = StartLog(tmp_path / FILE, clock=clock)
    assert again.budget() == (3, 1800.0) and again.starts == [T0]
    log.learn([FakeFeed()])                               # none says: the generic budget again
    assert StartLog(tmp_path / FILE, clock=clock).budget() == BUDGET


@pytest.mark.parametrize("bad", [None, (0, 3600), (True, 3600), (3, 0), (3, -5), (3, float("nan")), (3, float("inf")),
                                 (3,), "3/h", (3, 30 * 86400), (2.5, 3600)])
def test_a_budget_that_is_not_one_says_nothing(bad):
    assert check_budget(bad) is None
    assert budget_of(SimpleNamespace(logon_budget=bad)) is None


def test_a_budget_attribute_that_raises_says_nothing():
    class Rude:
        @property
        def logon_budget(self):
            raise RuntimeError("no")
    assert budget_of(Rude()) is None and budget_of(object()) is None


def test_a_small_budget_keeps_the_first_boot_and_holds_the_rest():
    assert allowed(1) == 1 and allowed(2) == 2 and allowed(3) == 3 and allowed(4) == 3 and allowed(6) == 5
    assert FREE == 3 and BUDGET == (6, 3600.0)


def test_a_budget_of_one_holds_a_restart_a_window(tmp_path):
    p = starts_at(tmp_path, T0, budget=(1, 3600.0))
    assert StartLog(p, clock=Clock(T0 + 10)).hold_until() == T0 + 3600.0


# -- the file ------------------------------------------------------------------------------------------------------------

def test_the_file_survives_restarts_and_is_written_atomically(tmp_path):
    clock = Clock()
    p = tmp_path / "state" / FILE                       # the directory made on first use
    StartLog(p, clock=clock).record()
    clock.t += 30
    StartLog(p, clock=clock).record()
    d = json.loads(p.read_text())
    assert d == {"v": 1, "starts": [T0, T0 + 30], "budget": None}
    assert [x.name for x in p.parent.iterdir()] == [FILE]   # no temporary file left
    assert StartLog(p, clock=clock).recent() == [T0, T0 + 30]


@pytest.mark.parametrize("text", ["{not json", "[]", '{"starts": "x"}', '{"starts": [1, "a"]}', '{"starts": [true]}',
                                  '{"starts": [1e400]}', '{"starts": [], "budget": [0, 1]}', '{"v": 1}', ""])
def test_a_corrupt_file_is_ignored_safely_and_said_once(tmp_path, text):
    p = tmp_path / FILE
    p.write_text(text)
    lines: list[str] = []
    log = StartLog(p, log=lines.append, clock=Clock())
    assert log.starts == [] and log.hold_until() == 0.0 and log.budget() == BUDGET
    assert len(lines) == 1 and "ignored, no start held" in lines[0]
    log.record()                                          # and it is written anew
    assert json.loads(p.read_text())["starts"] == [T0]


def test_a_file_that_cannot_be_written_is_said_never_raised(tmp_path):
    (tmp_path / "ro").write_text("a file, not a directory")
    lines: list[str] = []
    log = StartLog(tmp_path / "ro" / FILE, log=lines.append, clock=Clock())
    log.record()
    assert log.starts == [T0] and any("not written" in x for x in lines)


def test_a_wall_clock_stepped_back_counts_a_later_start_as_now(tmp_path):
    n, w = BUDGET
    p = starts_at(tmp_path, T0 + 600, T0 + 620, T0 + 660, T0 + 10 * w)   # three "later" starts, one far ahead (nonsense)
    log = StartLog(p, clock=Clock(T0))
    assert log.recent() == [T0, T0, T0]
    assert log.hold_until() == T0 + w / n


def test_forget_takes_back_a_start_that_loaded_nothing(tmp_path):
    log = StartLog(tmp_path / FILE, clock=Clock())
    at = log.record()
    log.forget(at)
    assert json.loads((tmp_path / FILE).read_text())["starts"] == []


# -- the warnings --------------------------------------------------------------------------------------------------------

def test_the_warning_says_what_is_left_and_when_a_start_would_go(tmp_path):
    assert starts_mod.warning(StartLog(tmp_path / FILE, clock=Clock())) == ""    # no adapter ever started: nothing
    p = starts_at(tmp_path, T0)
    assert starts_mod.warning(StartLog(p), now=T0 + 60) == \
        "Note: a restart spends an incident-adapter log-on: 4/5 log-ons left (60 min)"
    p = starts_at(tmp_path, T0, T0 + 60, T0 + 120, T0 + 180)
    n, w = BUDGET
    st = StartLog(p).status(T0 + 240)
    assert st == {"left": 1, "of": 5, "window_s": w, "low": True, "next_hold": T0 + 180 + w / n}
    assert starts_mod.warning(StartLog(p), now=T0 + 240) == (
        "Note: a restart spends an incident-adapter log-on: 1/5 log-ons left (60 min); its start would be held until "
        f"about {tz.hhmm(T0 + 180 + w / n)}")


def test_the_cli_module_prints_the_warning_and_nothing_without_a_file(tmp_path):
    def run(*args):
        return subprocess.run([sys.executable, "-S", "-P", "-m", "sizeup.sources.starts", *args], cwd="/",
                              env={"PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=30)
    starts_at(tmp_path, time.time() - 60)
    out = run("warn", str(tmp_path / FILE))
    assert out.returncode == 0 and out.stdout.startswith("Note: a restart spends an incident-adapter log-on: 4/5")
    out = run("warn", str(tmp_path / "none.json"))
    assert out.returncode == 0 and out.stdout == ""
    assert run().returncode == 2


def test_every_station_command_that_restarts_sizeup_warns_first():
    sh = (ROOT / "deploy" / "station" / "sizeup-station").read_text()
    assert "STARTS=/var/lib/sizeup/state/source_starts.json" in sh and FILE in sh
    assert "-m sizeup.sources.starts warn" in sh
    for case, rest in (("restart|start|stop)", '[ "$cmd" = stop ] || logon_note'), ("update)", "logon_note"),
                       ("rollback)", "logon_note"), ("secrets)", "logon_note"), ("setup|remove)", "logon_note"),
                       ("now)", "logon_note")):
        body = sh.split(f"  {case}" if case != "now)" else "      now)", 1)[1].split(";;", 1)[0]
        assert rest in body, case
    stop = sh.split("  restart|start|stop)", 1)[1].split(";;", 1)[0]
    assert stop.index("logon_note") < stop.index('systemctl "$cmd" "$UNIT"')


def test_the_stations_card_warns_that_putting_a_token_on_restarts_the_station():
    js = (ROOT / "sizeup" / "web" / "static" / "stations.js").read_text()
    reveal = js.split("function renderReveal()", 1)[1].split("\n  }\n", 1)[0]
    assert "Station restart spends an adapter log-on" in reveal and "lg.left}/${lg.of} left" in reveal
    st = {"version": {"adapter": {"logons": {"left": 1, "of": 3, "window_s": 3600.0, "low": True}}}}
    assert brief(st, 0.0)["logons"] == {"left": 1, "of": 3, "low": True}
    assert brief({"version": {"adapter": {"logons": {"left": "x"}}}}, 0.0)["logons"] is None
    assert brief({}, 0.0)["logons"] is None


# -- the adapter's own "until", through the runner ------------------------------------------------------------------------

class Limited(FakeFeed):
    """An adapter stopped by its log-on limit, saying when it lifts."""

    def __init__(self, until: float, **kw):
        super().__init__(**kw)
        self.until = until

    def health(self) -> Health:
        return Health("failing", "log-on limit", since=self.clock() - 60, until=self.until)


def test_the_runner_sends_the_adapters_until_and_only_a_time_to_come():
    clock = Clock()
    sent: list[tuple[str, dict]] = []
    a = Limited(T0 + 1800, clock=clock)
    r = SourceRunner([a], lambda k, d: sent.append((k, d)), log=lambda m: None, clock=clock)
    r.step(r.runs[0])
    h = [d for k, d in sent if k == "source_health"][-1]
    assert h["state"] == "failing" and h["stopped"] is True and h["until"] == T0 + 1800
    assert source_rows(r)[0]["until"] == T0 + 1800
    a.until = T0 + 2400                                    # a new end is sent at once (no heartbeat wait)
    clock.t += 30
    r.step(r.runs[0])
    assert [d for k, d in sent if k == "source_health"][-1]["until"] == T0 + 2400
    for gone in (T0 - 5, float("nan"), "soon", True):
        a.until = gone
        clock.t += 30
        r.step(r.runs[0])
        assert [d for k, d in sent if k == "source_health"][-1]["until"] is None
    ok = FakeFeed(clock=clock)
    r2 = SourceRunner([ok], lambda k, d: sent.append((k, d)), log=lambda m: None, clock=clock)
    r2.step(r2.runs[0])
    assert sent[-1][1]["until"] is None


# -- the station's status: the adapter line ------------------------------------------------------------------------------

def adapter_line(runner=None, hold=None, starts=None) -> dict:
    link = SimpleNamespace(app=SimpleNamespace(sources_runner=runner, sources_hold_until=hold, source_starts=starts),
                           log=lambda m: None)
    v = {"adapter": {"state": "installed", "repo": "adapter", "commit": "abc1234", "text": "adapter abc1234"}}
    return StationLink.adapter(link, v)


def test_the_station_says_the_adapters_limit_and_when_it_lifts():
    until = time.time() + 1800
    a = Limited(until, clock=time.time)
    r = SourceRunner([a], lambda k, d: None, log=lambda m: None)
    r.step(r.runs[0])
    ad = adapter_line(r)
    assert ad["text"] == f"adapter abc1234 · County feed failing (log-on limit: back about {tz.hhmm(until)})"
    assert ad["health"][0]["until"] == until and ad["state"] == "failing"
    assert "start_hold" not in ad and "logons" not in ad


def test_the_station_says_a_held_start_and_a_low_budget(tmp_path):
    now = time.time()
    p = starts_at(tmp_path, now - 240, now - 180, now - 120, now - 60)
    ad = adapter_line(hold=now + 540, starts=StartLog(p))
    assert ad["text"] == (f"adapter abc1234 · start held (restarts): back about {tz.hhmm(now + 540)}"
                          " · 1/5 log-ons left (60 min)")
    assert ad["start_hold"] == now + 540 and ad["logons"] == {"left": 1, "of": 5, "window_s": 3600.0, "low": True}
    ad = adapter_line(hold=now - 5, starts=StartLog(starts_at(tmp_path, now - 60)))   # a hold over, plenty left
    assert ad["text"] == "adapter abc1234" and "start_hold" not in ad and ad["logons"]["low"] is False


def test_the_hub_keeps_the_stations_hold_budget_and_until():
    now = time.time()
    a = {"state": "failing", "repo": "adapter", "commit": "abc1234", "text": "x",
         "health": [{"source": "county", "label": "County feed", "state": "failing", "reason": "log-on limit",
                     "until": now + 60}],
         "start_hold": now + 30, "logons": {"left": 0, "of": 3, "window_s": 3600.0, "low": True}}
    got = health_mod.station_adapter(a)
    assert got["health"][0]["until"] == now + 60 and got["start_hold"] == now + 30
    assert got["logons"] == {"left": 0, "of": 3, "window_s": 3600.0, "low": True}
    junk = health_mod.station_adapter(dict(a, start_hold="soon", logons={"left": True, "of": 3},
                                           health=[{"source": "c", "until": float("inf")}]))
    assert "start_hold" not in junk and "logons" not in junk and junk["health"][0]["until"] is None


def test_the_health_page_says_back_about_and_warns_on_a_hold_or_a_low_budget():
    js = (ROOT / "sizeup" / "web" / "static" / "health.js").read_text()
    assert '`${t.reason || "stopped"}: back about ${fmtTime(t.until)}`' in js
    assert "b.adapter.start_hold || (b.adapter.logons && b.adapter.logons.low) ? \"hl-warn\"" in js


# -- the hub: the tiers' until, and a report from a station clock stepped back ----------------------------------------

def test_the_hub_tiers_carry_the_adapters_until_while_it_is_stopped(tmp_path):
    from tests.test_incident_sources import Rig
    rig = Rig(tmp_path)
    t = rig.clock.t
    h = {"source": "county", "label": "County feed", "rank": 1}
    rig.cad.sources.on_health(dict(h, state="failing", reason="log-on limit", at=t, stopped=True, until=t + 1800))
    tier = rig.cad.sources.tiers()[0]
    assert tier["state"] == "failing" and tier["reason"] == "log-on limit" and tier["until"] == t + 1800
    rig.at(1801)                                           # the time has passed: not said
    assert rig.cad.sources.tiers()[0]["until"] is None
    rig.cad.sources.on_health(dict(h, state="ok", at=rig.clock.t, until=rig.clock.t + 600))
    assert rig.cad.sources.tiers()[0]["until"] is None     # (only while not ok)
    assert rig.cad.sources.tiers()[-1]["until"] is None    # paging


def test_the_hub_takes_a_much_later_report_from_a_station_clock_stepped_back(tmp_path):
    from sizeup.cad.sources import REPORT_STALE_S
    from tests.test_incident_sources import Rig
    rig = Rig(tmp_path)
    t = rig.clock.t
    h = {"source": "county", "label": "County feed", "rank": 1}
    rig.cad.sources.on_health(dict(h, state="ok", at=t))
    rig.at(60)                                             # soon after, older by its clock: refused, as before
    rig.cad.sources.on_health(dict(h, state="failing", reason="a", at=t - 600, stopped=True))
    assert rig.cad.sources.tiers()[0]["state"] == "ok"
    rig.at(REPORT_STALE_S + 1)                             # received after the kept one went stale: taken
    rig.cad.sources.on_health(dict(h, state="failing", reason="b", at=t - 500, stopped=True))
    tier = rig.cad.sources.tiers()[0]
    assert tier["state"] == "failing" and tier["reason"] == "b"


# -- the app: the hold before any adapter is made ------------------------------------------------------------------------

FACTORY = """
from tests.fake_feed import FakeFeed
MADE = []
class Budgeted(FakeFeed):
    logon_budget = (5, 3600.0)
def make(ctx):
    MADE.append(ctx)
    return Budgeted()
"""


RAISING = """
LOGONS = []
def make(ctx):
    LOGONS.append(ctx)                 # it logged on, then broke
    raise RuntimeError("after its log-on")
"""


@pytest.fixture
def station(tmp_path, monkeypatch):
    yield from _station(tmp_path, monkeypatch, FACTORY)


@pytest.fixture
def raising(tmp_path, monkeypatch):
    yield from _station(tmp_path, monkeypatch, RAISING)


def _station(tmp_path, monkeypatch, factory: str):
    """An app whose adapter is a fake one (a module path), its log caught."""
    from sizeup import app as appmod
    from sizeup.app import make_app
    from tests.test_cloud import base
    pkg = tmp_path / "adapters"
    pkg.mkdir()
    name = f"restart_feed_{abs(hash(str(tmp_path))) % 10**8}"
    (pkg / f"{name}.py").write_text(factory)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setenv("SIZEUP_INCIDENT_SOURCES", f"{name}:make")
    monkeypatch.setenv("SIZEUP_INCIDENT_SOURCES_PATH", str(pkg))
    lines: list[str] = []
    monkeypatch.setattr(appmod, "log", lambda m: lines.append(str(m)))
    apps = []

    def make():
        a = make_app(base(cad_db=str(tmp_path / "aio" / "cad.sqlite")))
        apps.append(a)
        return a
    yield SimpleNamespace(make=make, lines=lines, path=tmp_path / "aio" / FILE,
                          made=lambda: getattr(sys.modules.get(name), "MADE", []),
                          logons=lambda: getattr(sys.modules.get(name), "LOGONS", []))
    for a in apps:
        a._stopping.set()
        if a.sources_runner is not None:
            a.sources_runner.stop()
        a.cad.sources.stop()


def test_a_normal_boot_starts_at_once_and_keeps_the_start_and_the_budget(station):
    app = station.make()
    app.start_sources()
    assert app.sources_loaded.wait(10) and app.sources_runner is not None
    d = json.loads(station.path.read_text())
    assert len(d["starts"]) == 1 and d["budget"] == [5, 3600.0]
    assert not any("start held" in x for x in station.lines)


def test_restarts_that_crowd_the_budget_hold_the_start_before_any_adapter_is_made(station):
    now = time.time()
    station.path.parent.mkdir(parents=True)
    starts_at(station.path.parent, now - 180, now - 120, now - 60)
    app = station.make()
    app.start_sources()
    assert app.sources_loaded.wait(10)                    # the log shipper goes on during the hold
    deadline = time.monotonic() + 10
    while app.sources_hold_until is None and time.monotonic() < deadline:
        time.sleep(0.02)
    n, w = BUDGET
    lift = now - 60 + w / n
    assert app.sources_hold_until == pytest.approx(lift)
    held = [x for x in station.lines if "start held" in x]
    assert held == [f"incident sources: start held until about {tz.hhmm(lift)}: 3 starts in the last 60 min "
                    "(each restart spends a log-on)"]
    assert app.sources_runner is None and station.made() == []     # no factory called: no log-on
    assert len(json.loads(station.path.read_text())["starts"]) == 3 and app.sources_loads == 0
    app._stopping.set()                                   # stopping during the hold: nothing started
    deadline = time.monotonic() + 10
    while app.sources_hold_until is not None and time.monotonic() < deadline:
        time.sleep(0.02)
    assert app.sources_hold_until is None and app.sources_runner is None and station.made() == []


def test_a_hold_that_lifts_starts_the_adapters(station, monkeypatch):
    monkeypatch.setattr(starts_mod, "BUDGET", (6, 372.0))     # spacing of 62 s: lifts 2 s from now
    app = station.make()
    now = time.time()
    station.path.parent.mkdir(parents=True, exist_ok=True)
    starts_at(station.path.parent, now - 180, now - 120, now - 60)
    app.start_sources()
    deadline = time.monotonic() + 15
    while app.sources_runner is None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert app.sources_runner is not None and len(station.made()) == 1 and app.sources_hold_until is None
    assert any(x == "incident sources: start hold over" for x in station.lines)
    assert app.sources_loaded.wait(5) and app.sources_loads == 1       # (the log shipper held again for the load)
    assert len(json.loads(station.path.read_text())["starts"]) == 4


def test_a_factory_that_raised_after_logging_on_still_counts_and_restarts_are_held(raising):
    """forget() only when no factory was called: one that ran and raised may have spent a log-on."""
    for i in range(FREE):                                 # a restart loop: each start's factory logs on, then raises
        app = raising.make()
        app.start_sources()
        assert app.sources_loaded.wait(10) and app.sources_runner is None
        deadline = time.monotonic() + 10
        while len(raising.logons()) < i + 1 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert len(raising.logons()) == i + 1
        assert len(json.loads(raising.path.read_text())["starts"]) == i + 1     # kept: never forgotten
        app._stopping.set()
    app = raising.make()                                  # the next restart: held, no factory called
    app.start_sources()
    deadline = time.monotonic() + 10
    while app.sources_hold_until is None and time.monotonic() < deadline:
        time.sleep(0.02)
    assert app.sources_hold_until is not None and len(raising.logons()) == FREE
    assert any("start held until about" in x for x in raising.lines)


def test_a_start_with_no_adapter_installed_is_taken_back(tmp_path, monkeypatch):
    from sizeup import app as appmod
    from sizeup.app import make_app
    from tests.test_cloud import base
    monkeypatch.setattr(appmod, "log", lambda m: None)
    monkeypatch.setattr("sizeup.cloud.logship.adapters_expected", lambda entry_points=None, env=None: True)
    monkeypatch.delenv("SIZEUP_INCIDENT_SOURCES", raising=False)
    app = make_app(base(cad_db=str(tmp_path / "aio" / "cad.sqlite")))
    try:
        app.start_sources()
        assert app.sources_loaded.wait(10) and app.sources_runner is None
        assert json.loads((tmp_path / "aio" / FILE).read_text())["starts"] == []    # no factory called: nothing spent
    finally:
        app._stopping.set()
        app.cad.sources.stop()


def test_the_log_shipper_holds_again_for_the_load_after_a_hold_and_names_the_adapter_at_once(tmp_path, monkeypatch):
    """#548: the markers latched complete during the hold (no adapter yet) are made again as soon as a load begins
    (App.sources_loads), and lines wait until it is over, never left to the MARKERS_S cache."""
    from sizeup.cloud.logship import INCOMPLETE_S, MARKERS_S, LogShipper
    monkeypatch.setenv("SIZEUP_INCIDENT_SOURCES", "example_adapter:make")   # an adapter is expected here
    now = [T0]
    app = SimpleNamespace(sources_loaded=threading.Event(), sources_loads=0, sources_runner=None)
    s = LogShipper(SimpleNamespace(station_id="t", cloud_outbox=""), lambda t: None, log=lambda m: None,
                   clock=lambda: now[0], handoff=tmp_path / "handoff", app=app)
    app.sources_loaded.set()                              # the hold: nothing loaded, the shipper goes on
    assert not s.holding() and "demo feed" not in s.markers()
    now[0] += 1
    app.sources_loaded.clear()                            # the hold is over: the load begins
    app.sources_loads += 1
    assert s.holding()                                    # held again at once (not after MARKERS_S)
    app.sources_runner = SimpleNamespace(runs=[SimpleNamespace(a=SimpleNamespace(source="demo", label="Demo feed"))])
    app.sources_loaded.set()                              # the load is over
    now[0] += INCOMPLETE_S
    assert not s.holding() and {"demo", "demo feed"} <= s.markers()
    assert INCOMPLETE_S < MARKERS_S
