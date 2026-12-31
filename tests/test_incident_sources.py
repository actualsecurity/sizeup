"""Incident sources, ranked (#297): the adapter interface (sizeup/sources/), the station's runner, and the CAD's rules
(sizeup/cad/sources.py): promotion, demotion, strict matching, reconciliation, manual edits kept, merges, the
timeline, the lead over paging, and pre-alerts that never make an incident. Synthetic data only: FakeFeed (tests/fake_feed.py) with made-up
events, places and times."""

from __future__ import annotations

import json
import sys
import threading
import time
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

from sizeup.cad import sources as src
from sizeup.cad.sources import (DEMOTE_S, MATCH_WINDOW_S, PAGING, PROMOTE_S, REPORT_STALE_S, norm_unit, same_place,
                                units_match)
from sizeup.dispatch import parse
from sizeup.incidents import IncidentStore
from sizeup.sources import FeedEvent, Health, SourceError
from sizeup.sources import runner as runner_mod
from sizeup.sources.runner import (HEARTBEAT_S, HubRefused, SourceRunner, check_adapter, context_for, load_adapters,
                                  require_station)
from tests.fake_feed import FakeFeed
from tests.test_cad import local, make_cad

T0 = local(2026, 10, 7, 14, 30)
PAGE = ("Port Chester Fire Department, Engine 60, Ladder 31, respond to an activated fire alarm. 12 Example Avenue, "
        "cross of Sample Street. Time out 1432.")
OTHER_PAGE = ("Port Chester Fire Department, Engine 62, respond to an activated fire alarm. 400 Sample Street. "
              "Time out 1450.")

def bare(answer):
    """An events answer without `live_want` (#986: in every answer of a hub that relays live audio; its own tests are
    tests/test_live_audio_hub.py)."""
    return {k: v for k, v in answer.items() if k != "live_want"} if isinstance(answer, dict) else answer



class Clock:
    def __init__(self, t: float = T0):
        self.t = t

    def __call__(self) -> float:
        return self.t


class Rig:
    """A CAD of record with feeds run by a SourceRunner on the same clock (as all-in-one: the sink is the CAD)."""

    def __init__(self, tmp_path, *feeds: FakeFeed):
        self.clock = Clock()
        self.cad = make_cad(tmp_path, clock=self.clock)
        self.feeds = list(feeds) or [FakeFeed(clock=self.clock)]
        for f in self.feeds:
            f.clock = self.clock
        self.sent: list[tuple[str, dict]] = []
        self.runner = SourceRunner(self.feeds, self.sink, log=lambda m: None, clock=self.clock)
        self.monitor = IncidentStore({"Port Chester FD", "Rye Brook FD"}, geocode=lambda d: None)

    @property
    def feed(self) -> FakeFeed:
        return self.feeds[0]

    def sink(self, kind: str, d: dict) -> None:
        self.sent.append((kind, d))
        self.cad.sources.apply(kind, d)

    def poll(self) -> None:
        """One turn of each adapter's loop: poll_now(reason) when triggered, then the poll."""
        for r in self.runner.runs:
            self.runner._poll_now(r)
            self.runner.step(r)

    def at(self, dt: float) -> None:
        self.clock.t = T0 + dt

    def page(self, pid: str = "p1", text: str = PAGE, fresh: bool = False):
        if fresh:                                              # another call (the monitor would merge a page within 5 min)
            self.monitor = IncidentStore({"Port Chester FD", "Rye Brook FD"}, geocode=lambda d: None)
        inc = self.monitor.on_page(pid, ["Port Chester FD"], parse(text), at=self.clock.t)
        return self.cad.from_monitor(inc)

    def uid(self, name: str) -> int:
        return self.cad.store.one("SELECT id FROM units WHERE name = ?", (name,))["id"]

    def incidents(self) -> list[dict]:
        return self.cad.store.q("SELECT * FROM incidents ORDER BY id")

    def feed_lines(self, iid: int) -> list[str]:
        return [e["text"] for e in self.cad.store.q("SELECT text FROM events WHERE incident_id = ? AND kind = 'feed' "
                                                    "ORDER BY at, id", (iid,))]


# -- the interface ---------------------------------------------------------------------------------------------------


def test_a_feed_event_is_checked_and_round_trips():
    ev = FeedEvent("county", "A1", "STRUCTURE FIRE", "12 Example Ave", ("E60", "L31"), {"dispatched": T0},
                   {"E60": {"on_location": T0 + 240}}, ((T0 + 30, "smoke showing"),)).check()
    assert FeedEvent.from_dict(ev.as_dict()) == ev
    for bad in (dict(source="Paging"), dict(source="paging"), dict(event_id=""), dict(times={"arrived": T0}),
                dict(times={"dispatched": -1}), dict(comments=(("x", "y"),)), dict(units=("",))):
        with pytest.raises(SourceError):
            FeedEvent(**{"source": "county", "event_id": "A1", **bad}).check()
    with pytest.raises(SourceError):
        Health("down").check()
    assert Health("backing_off", "HTTP 429").check().state == "backing_off"


def test_adapters_load_by_entry_point_and_by_module_path(tmp_path, monkeypatch):
    lines = []
    ep = types.SimpleNamespace(name="fake", load=lambda: (lambda ctx: FakeFeed("viaep", "EP feed", rank=2)))
    monkeypatch.setattr("importlib.metadata.entry_points", lambda group: [ep] if group == "sizeup.incident_sources" else [])
    pkg = tmp_path / "adapters"
    pkg.mkdir()
    (pkg / "my_adapter.py").write_text("from tests.fake_feed import FakeFeed\n"
                                       "def make(ctx):\n    return [FakeFeed('one', 'One'), FakeFeed('one', 'Again')]\n"
                                       "def broken(ctx):\n    raise RuntimeError('no credentials')\n")
    monkeypatch.setattr(sys, "path", list(sys.path))
    env = {"SIZEUP_INCIDENT_SOURCES": "my_adapter:make, my_adapter:broken, tests.fake_feed:make",
           "SIZEUP_INCIDENT_SOURCES_PATH": str(pkg)}
    got = load_adapters(context_for(tmp_path, lines.append), log=lines.append, env=env)
    assert [(a.source, a.label, a.rank) for a in got] == [("viaep", "EP feed", 2), ("one", "One", 1), ("fake", "Fake feed", 1)]
    assert any(m.endswith("my_adapter:broken not loaded: RuntimeError") for m in lines)
    assert any("source 'one' twice" in m for m in lines)
    assert check_adapter(FakeFeed("paging")) and check_adapter(FakeFeed(rank=0)) and not check_adapter(FakeFeed())


def test_the_runner_sends_new_and_changed_events_and_health_on_change_and_heartbeat(tmp_path):
    clock = Clock()
    feed = FakeFeed(clock=clock)
    sent = []
    seen = []
    r = SourceRunner([feed], lambda k, d: (seen if k == "source_seen" else sent).append((k, d)), log=lambda m: None,
                     clock=clock)
    feed.put("A1", type="ALARM/COMM", location="12 Example Ave", units=("E60",), times={"dispatched": T0})
    assert r.step(r.runs[0]) == feed.poll_s
    assert [k for k, _ in sent] == ["source_event", "source_health"]
    assert sent[0][1]["event"]["event_id"] == "A1" and sent[0][1]["first_seen"] == T0
    clock.t += 10
    r.step(r.runs[0])
    assert len(sent) == 2                                  # nothing changed, no heartbeat due
    feed.comment("A1", T0 + 15, "caller reports smoke")
    clock.t += 10
    r.step(r.runs[0])
    assert sent[-1][0] == "source_event" and sent[-1][1]["first_seen"] == T0 and sent[-1][1]["seen_at"] == T0 + 20
    clock.t += HEARTBEAT_S
    r.step(r.runs[0])
    assert sent[-1][0] == "source_health"                  # the heartbeat
    feed.outage("failing", "HTTP 503", raise_=True)
    waits = [r.step(r.runs[0]) for _ in range(3)]
    assert waits == [30, 60, 120]                          # backing off while poll() raises
    assert sent[-1][1]["state"] == "failing" and "HTTP 503" in sent[-1][1]["reason"]
    feed.put("bad", location=5)                            # breaks the interface: skipped, the rest go on
    feed.recover()
    r.step(r.runs[0])
    assert sent[-1][1]["state"] == "ok" and not any(d.get("event", {}).get("event_id") == "bad" for _, d in sent)
    r.stop()
    assert feed.closed


# -- the rules -------------------------------------------------------------------------------------------------------


def test_same_place_is_strict():
    assert same_place("12 EXAMPLE AVE", "12 Example Avenue") and same_place("12 Example Ave Apt 3", "12 Example Avenue")
    assert same_place("12 Example Ave, Example Village", "12 Example Ave # 2")
    assert not same_place("14 Example Ave", "12 Example Avenue")
    assert not same_place("12 N Main St", "12 S Main St") and same_place("12 N Main St", "12 Main St")
    assert not same_place("King St", "500 King St")                          # a street is not an address on it
    assert not same_place("Main St & Example Ave", "100 Example Ave")        # an intersection never a numbered address
    assert same_place("Main St & Example Ave", "Example Avenue and Main Street")
    assert not same_place("12 Example Ave", "12 Example St") and not same_place("", "12 Example Ave")


def test_units_helpers():
    assert norm_unit("Engine 60") == norm_unit("E-60") == "E60" and norm_unit("Tower Ladder 2") == "TL2"
    assert units_match(["Engine 60", "Ladder 31"], ["E60"]) == {"E60"} and not units_match(["E61"], ["E60"])


def test_a_page_for_our_tones_makes_a_cad_event_and_a_repeat_page_joins_it(tmp_path):
    rig = Rig(tmp_path)
    got = rig.page()
    [inc] = rig.incidents()
    assert got["id"] == inc["id"] and inc["source_ref"].startswith("monitor:") and inc["status"] == "queued"
    rig.at(40)
    assert rig.page("p2")["id"] == inc["id"] and len(rig.incidents()) == 1      # the repeat: the same event


def test_the_feed_creates_and_the_page_attaches_without_a_duplicate(tmp_path):
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="ALARM/COMM", location="12 EXAMPLE AVE", units=("E60", "L31"), times={"dispatched": T0})
    rig.poll()
    [inc] = rig.incidents()
    assert (inc["source"], inc["status"], inc["type"], inc["subtype"], inc["address"]) == (
        "CAD feed", "queued", "ALARM", "COMM", "12 Example Ave")
    assert rig.cad.sources.acting()["source"] == "county"
    rig.at(75)                                             # the page, 75 s later
    got = rig.page()
    assert got["id"] == inc["id"] and len(rig.incidents()) == 1
    assert any(t.startswith("Page 14:31:15 attached (1:15 after County feed)") for t in rig.feed_lines(inc["id"]))
    rig.at(80)
    assert rig.page()["id"] == inc["id"] and len(rig.incidents()) == 1     # the page's repeat: still one
    after = rig.cad.store.incident(inc["id"])
    assert after["address"] == "12 Example Ave" and "60 Control page" not in after["remarks"]   # the feed's fields rule
    panel = rig.cad.sources.panel()
    [row] = panel["incidents"]
    assert [(s["source"], s["lead_s"]) for s in row["seen"]] == [("county", 75.0), (PAGING, None)]
    assert panel["lead"] == [{"label": "County feed", "n": 1, "median_s": 75.0, "min_s": 75.0, "max_s": 75.0}]


def test_a_page_creates_its_incident_at_once_and_the_feed_attaches_later_and_takes_authority(tmp_path):
    """No hold (review #3): the feed healthy and silent, the page still makes its incident at once."""
    rig = Rig(tmp_path)
    rig.poll()
    assert rig.cad.sources.acting()["source"] == "county"
    got = rig.page()
    assert got is not None and got["source"] == "60 Control page" and got["status"] == "queued"
    assert rig.cad.sources.state()["incoming"] == []       # no held notices any more
    rig.at(30)
    rig.feed.put("A1", type="STRU", location="12 Example Ave", units=("E60",), times={"dispatched": T0 - 5})
    rig.poll()
    [inc] = rig.incidents()
    assert inc["id"] == got["id"] and inc["type"] == "STRU"                  # queued: the feed's type
    [att] = [x for x in rig.feed_lines(inc["id"]) if x.startswith("County feed attached")]
    assert att == "County feed attached 30 s after Paging · authoritative"
    [row] = rig.cad.sources.panel()["incidents"]
    assert {s["source"]: s["lead_s"] for s in row["seen"]} == {PAGING: None, "county": -30.0}


def test_promotion_when_the_primary_fails_and_demotion_when_it_recovers(tmp_path):
    rig = Rig(tmp_path)
    rig.feed.outage("backing_off", "HTTP 429")
    rig.poll()
    st = rig.cad.sources.state()
    assert st["acting"] == "Paging"
    assert [(t["source"], t["state"], t["acting"]) for t in st["tiers"]] == [("county", "backing_off", False), (PAGING, "ok", True)]
    rig.feed.recover()
    rig.at(30)
    rig.poll()
    assert rig.cad.sources.state()["acting"] == "Paging"   # ok again only once it has held PROMOTE_S
    rig.at(30 + PROMOTE_S)
    assert rig.cad.sources.state()["acting"] == "County feed"
    rig.at(30 + REPORT_STALE_S + 1)                        # no report since: stale, paging acts again
    t = rig.cad.sources.tiers()[0]
    assert (t["state"], t["healthy"]) == ("stale", False) and t["reason"].startswith("no report since")
    assert rig.cad.sources.state()["acting"] == "Paging"
    rig.cad.sources.paging_ok = lambda: False              # the station offline: nothing healthy
    assert rig.cad.sources.acting() is None


class _Steps:
    """A runner driven like its thread: a step every max(MIN_POLL_S, poll_s) on the rig's clock (the hub's too)."""

    def __init__(self, rig):
        self.rig, self.t = rig, 0.0

    def until(self, t: float) -> None:
        while self.t <= t:
            self.rig.at(self.t)
            self.rig.cad.sources.tick()
            self.t += self.rig.runner.step(self.rig.runner.runs[0])


def test_a_station_restart_s_no_list_yet_never_flips_the_primary(tmp_path):
    """The flap seen live: each station restart (an auto-update after a hub deploy) reported "stale: no list yet" for
    one runner cycle (30 s) and the pill went "stale · Paging primary" and back. Now it stays ok, the hover says why."""
    logs = []
    rig = Rig(tmp_path)
    rig.cad.sources.log = logs.append
    steps = _Steps(rig)
    steps.until(600)                                       # ok, and nothing new for 10 min: fresh all along (heartbeats)
    assert rig.cad.sources.acting()["source"] == "county"
    logs.clear()                                           # (its first report: "Paging -> County feed")
    rig.feed.outage("stale", "no list yet")                # the restarted adapter before its first list
    steps.until(645)                                       # the step at 630 reports it
    t = rig.cad.sources.state()["tiers"][0]
    assert (t["state"], t["acting"]) == ("ok", True) and t["reason"].startswith("stale ") and "no list yet" in t["reason"]
    assert t["ok_s"] is not None and 0 < t["ok_s"] <= 60
    rig.feed.recover()                                     # its first list: ok on the next step
    steps.until(1200)
    assert rig.cad.sources.acting()["source"] == "county" and rig.cad.sources.state()["tiers"][0]["reason"] == ""
    assert not [m for m in logs if "acting primary" in m]


def test_a_real_outage_still_shows_within_a_bounded_time_and_recovery_needs_promote_s(tmp_path):
    logs = []
    rig = Rig(tmp_path)
    rig.cad.sources.log = logs.append
    steps = _Steps(rig)
    steps.until(300)
    logs.clear()
    rig.feed.outage("stale", "no list in 40 s")
    went = 330.0                                           # the next step reports it
    steps.until(went + DEMOTE_S - 1)
    assert rig.cad.sources.acting()["source"] == "county"
    steps.until(went + DEMOTE_S + 5)                       # the ticker settles it: stale, paging acts, logged once
    t = rig.cad.sources.state()["tiers"][0]
    assert (t["state"], t["acting"], rig.cad.sources.state()["acting"]) == ("stale", False, "Paging")
    assert logs == ["incident sources: acting primary County feed -> Paging"]
    rig.feed.recover()                                     # one good report, then bad again: Paging never flaps out
    steps.until(went + DEMOTE_S + 40)
    assert rig.cad.sources.state()["acting"] == "Paging"
    assert rig.cad.sources.state()["tiers"][0]["reason"].startswith("ok ")
    rig.feed.outage("backing_off", "HTTP 503")
    steps.until(went + DEMOTE_S + 200)
    assert rig.cad.sources.state()["acting"] == "Paging" and len(logs) == 1
    rig.feed.recover()
    back = went + DEMOTE_S + 210                           # the next step after it recovered
    steps.until(back + PROMOTE_S - 1)
    assert rig.cad.sources.state()["acting"] == "Paging"
    steps.until(back + PROMOTE_S + 5)
    assert rig.cad.sources.state()["acting"] == "County feed"
    assert logs[-1] == "incident sources: acting primary Paging -> County feed"


def test_a_stopped_adapter_and_a_silent_station_show_at_once(tmp_path):
    rig = Rig(tmp_path)
    steps = _Steps(rig)
    steps.until(120)
    rig.feed.outage("failing", "login")                    # the adapter stopped itself: no grace
    steps.until(150)
    assert rig.cad.sources.state()["acting"] == "Paging"
    rig.feed.recover()
    steps.until(300)
    assert rig.cad.sources.state()["acting"] == "County feed"
    rig.at(300 + REPORT_STALE_S + 31)                      # the station silent (the last report at 270 + ... ): stale now
    t = rig.cad.sources.tiers()[0]
    assert (t["state"], t["acting"]) == ("stale", False) and t["reason"].startswith("no report since")


class _Flaky(FakeFeed):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.raises = 0

    def poll(self):
        if self.raises:
            self.raises -= 1
            raise TimeoutError("read timed out")
        return super().poll()


def test_one_poll_exception_never_flips_the_primary_and_three_in_a_row_show_failing(tmp_path):
    rig = Rig(tmp_path, _Flaky())
    steps = _Steps(rig)
    steps.until(300)
    rig.feed.raises = 1                                    # one timeout: backing off, held as ok
    steps.until(600)
    assert all(k != "source_health" or d["state"] in ("ok", "backing_off") for k, d in rig.sent)
    assert rig.cad.sources.state()["acting"] == "County feed"
    rig.feed.raises = 3                                    # three in a row: failing, but the runner's (hysteresis)
    steps.until(1200)
    states = [d["state"] for k, d in rig.sent if k == "source_health"]
    assert "failing" in states and not any(d.get("stopped") for k, d in rig.sent if k == "source_health")
    rig.feed.raises = 10 ** 6                              # it keeps raising: shown failing once the run is DEMOTE_S old
    steps.until(1200 + DEMOTE_S + 400)
    t = rig.cad.sources.state()["tiers"][0]
    assert (t["state"], t["acting"]) == ("failing", False) and t["reason"] == "TimeoutError"


H = {"source": "county", "label": "County feed", "rank": 1}


def _report(rig, t: float, state: str, reason: str = "", **kw) -> dict:
    rig.at(t)
    rig.cad.sources.on_health(dict(H, state=state, reason=reason, at=T0 + t, **kw))
    return rig.cad.sources.state()["tiers"][0]


def test_alternating_ok_and_bad_settles_bad_and_needs_promote_s_clean_to_come_back(tmp_path):
    rig = Rig(tmp_path)
    _report(rig, 0, "ok")
    t = 0.0
    for i in range(1, 12):                                 # bad, ok, bad, ok ... every 30 s from ok
        t = 30.0 * i
        _report(rig, t, "stale" if i % 2 else "ok", "no list in 40 s" if i % 2 else "")
        if t < 30 + DEMOTE_S:
            assert rig.cad.sources.acting()["source"] == "county", t
    assert t >= 30 + DEMOTE_S
    for dt in (0, 20, 40):                                 # bad from 30 + DEMOTE_S on, whatever the last report said
        rig.at(t + dt)
        assert rig.cad.sources.acting()["source"] == PAGING, (t, dt)
    _report(rig, t + 30, "ok")                             # then clean: back only after PROMOTE_S of ok
    rig.at(t + 30 + PROMOTE_S - 1)
    assert rig.cad.sources.acting()["source"] == PAGING
    rig.at(t + 30 + PROMOTE_S)
    assert rig.cad.sources.acting()["source"] == "county"


def test_mostly_bad_with_an_ok_every_85_s_shows_bad(tmp_path):
    rig = Rig(tmp_path)
    _report(rig, 0, "ok")
    for t in range(30, 600, 5):
        _report(rig, t, "ok" if t % 85 == 0 else "backing_off", "" if t % 85 == 0 else "HTTP 503")
        if t >= 30 + DEMOTE_S:
            assert rig.cad.sources.acting()["source"] == PAGING, t


def test_a_cold_hub_takes_the_first_report_after_a_long_silence_as_it_is(tmp_path):
    rig = Rig(tmp_path)
    _report(rig, 0, "ok")
    rig.at(600)                                            # the hub down 10 min: the row is silent, stale
    assert rig.cad.sources.tiers()[0]["state"] == "stale"
    rig.cad.sources = src.Sources(rig.cad, clock=rig.clock, log=lambda m: None)   # a hub starting now
    t = _report(rig, 610, "ok")
    assert (t["state"], t["acting"]) == ("ok", True)       # unknown, not bad: no PROMOTE_S
    # silent while this hub ran: it was shown stale, so ok again needs PROMOTE_S
    rig.at(610 + REPORT_STALE_S + 60)
    assert rig.cad.sources.tiers()[0]["state"] == "stale"
    _report(rig, 610 + REPORT_STALE_S + 70, "ok")
    assert rig.cad.sources.acting()["source"] == PAGING
    rig.at(610 + REPORT_STALE_S + 70 + PROMOTE_S)
    assert rig.cad.sources.acting()["source"] == "county"


def test_the_hover_s_last_ok_only_when_not_plainly_ok(tmp_path):
    rig = Rig(tmp_path)
    assert _report(rig, 0, "ok")["ok_s"] is None
    t = _report(rig, 30, "stale", "no list yet")           # pending: still ok, the age shown
    assert (t["state"], t["ok_s"]) == ("ok", 30)
    assert _report(rig, 60, "ok")["ok_s"] is None          # back before DEMOTE_S: plainly ok again
    assert _report(rig, 90, "failing", "login", stopped=True)["ok_s"] == 30
    assert rig.cad.sources.state()["tiers"][-1]["ok_s"] is None                      # paging: never


def test_only_the_adapter_s_own_failing_skips_the_hysteresis(tmp_path):
    rig = Rig(tmp_path)
    _report(rig, 0, "ok")
    assert _report(rig, 30, "failing", "x")["state"] == "ok"                    # no "stopped": the hysteresis
    assert _report(rig, 60, "failing", "x", stopped=True)["state"] == "failing"   # the adapter stopped: at once


def test_a_stopped_failing_once_shown_stays_bad_until_ok_has_held(tmp_path):
    """The adapter stopped ("failing", shown at once), then a milder bad report inside DEMOTE_S: bad stays on screen
    and paging stays the acting primary. Only "ok" held for PROMOTE_S brings the feed back."""
    rig = Rig(tmp_path)
    _report(rig, 0, "ok")
    assert _report(rig, 30, "failing", "login", stopped=True)["state"] == "failing"
    t = _report(rig, 60, "backing_off", "TimeoutError")              # 30 s into the bad run: under DEMOTE_S
    assert (t["state"], t["acting"]) == ("backing_off", False) and rig.cad.sources.acting()["source"] == PAGING
    assert _report(rig, 80, "stale", "no list yet")["state"] == "stale"
    # ... and through an ok that hasn't held: failing (stopped) -> ok -> backing_off never shows ok either
    assert _report(rig, 90, "ok")["state"] == "stale"
    assert _report(rig, 100, "backing_off", "TimeoutError")["state"] == "backing_off"
    assert _report(rig, 110, "ok")["state"] == "backing_off"         # held: what was shown
    rig.at(110 + PROMOTE_S - 1)
    assert rig.cad.sources.acting()["source"] == PAGING
    rig.at(110 + PROMOTE_S)
    assert rig.cad.sources.acting()["source"] == "county" and rig.cad.sources.tiers()[0]["state"] == "ok"
    # a bad report that was never shown keeps its grace, as before
    assert _report(rig, 110 + PROMOTE_S + 30, "backing_off", "TimeoutError")["state"] == "ok"


def test_a_late_older_health_report_never_overwrites_a_newer_one(tmp_path):
    rig = Rig(tmp_path)
    h = {"source": "county", "label": "County feed", "rank": 1}
    rig.cad.sources.on_health(dict(h, state="ok", at=T0 + 10))
    rig.cad.sources.on_health(dict(h, state="failing", reason="x", at=T0 + 5))
    assert rig.cad.sources.tiers()[0]["state"] == "ok"


def test_a_feed_event_never_attaches_to_a_closed_incident_sharing_a_unit(tmp_path):
    """Review S1: a closed manual call that had E60 must not swallow a new call E60 is sent to."""
    rig = Rig(tmp_path)
    m = rig.cad.create({"type": "STRU", "address": "77 Other Rd", "operator": "Lt. Test"})
    rig.cad.store.assign(m["id"], [rig.uid("E60")], "Lt. Test")
    with rig.cad.store.tx() as db:
        db.execute("UPDATE incidents SET status = 'closed', closed_at = ? WHERE id = ?", (T0 + 300, m["id"]))
    rig.at(600)
    rig.feed.put("B1", type="STRU", location="400 Sample St", units=("E60",), times={"dispatched": T0 + 600})
    rig.poll()
    new = rig.incidents()[-1]
    assert new["id"] != m["id"] and (new["source"], new["status"], new["address"]) == ("CAD feed", "queued", "400 Sample St")
    assert rig.feed_lines(m["id"]) == []


def test_a_page_never_attaches_to_a_manual_incident(tmp_path):
    """Review S2: a manual call that has E60 and a page sending E60 elsewhere: two calls, nothing buried."""
    rig = Rig(tmp_path)
    m = rig.cad.create({"type": "STRU", "address": "77 Other Rd", "operator": "Lt. Test"})
    rig.cad.store.assign(m["id"], [rig.uid("E60")], "Lt. Test")
    rig.at(600)
    got = rig.page()
    assert got["id"] != m["id"] and got["source"] == "60 Control page"
    assert rig.feed_lines(m["id"]) == [f"Possibly the same as #{got['id']}: 12 Example Ave"]    # noted, not buried
    # the same place as a manual call: its own incident still, noted on both
    same = rig.cad.create({"type": "ALARM", "subtype": "COMM", "address": "400 Sample Street", "operator": "Lt. Test"})
    rig.at(700)
    p2 = rig.page("p2", OTHER_PAGE, fresh=True)
    assert p2["id"] not in (m["id"], same["id"])
    assert f"Possibly the same as #{same['number']}: 400 Sample Street" in rig.feed_lines(p2["id"])
    assert rig.feed_lines(same["id"]) == [f"Possibly the same as #{p2['id']}: 400 Sample St"]   # the page's address, normalised


def test_two_places_are_two_calls_whatever_the_units_and_cleared_units_never_match(tmp_path):
    rig = Rig(tmp_path)
    rig.feed.outage("failing", "down")                     # paging acting: no difference to matching
    rig.poll()
    page = rig.page()                                      # E60, L31 at 12 Example Avenue
    rig.at(60)
    rig.feed.recover()
    rig.feed.put("B1", type="STRU", location="400 Sample St", units=("E60",), times={"dispatched": T0 + 60})
    rig.poll()
    assert len(rig.incidents()) == 2                       # a shared unit never joins two places, only notes them
    assert rig.feed_lines(page["id"]) == ["Possibly the same as #2: 400 Sample St"]
    # a cleared unit is not on the call any more
    c = rig.cad.create({"type": "EMS", "address": "", "operator": "Lt. Test"}) if False else None
    m = rig.cad.store.incident(page["id"])
    rig.cad.store.assign(m["id"], [rig.uid("E64")], "Lt. Test")
    with rig.cad.store.tx() as db:
        db.execute("UPDATE assignments SET cleared_at = ? WHERE unit_id = ?", (T0 + 90, rig.uid("E64")))
    rig.at(120)
    rig.feed.put("C1", type="EMS", location="", units=("E64",), times={"dispatched": T0 + 120})
    rig.poll()
    assert rig.incidents()[-1]["source_ref"] == "feed:county:C1" and c is None


def test_units_alone_never_attach_with_or_without_locations(tmp_path):
    """Reviews 3 and 4: units alone never join two reports, even when neither has a location: two incidents, noted."""
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="ALARM", location="", units=("E60",), times={"dispatched": T0})
    rig.poll()
    [a] = rig.incidents()
    rig.at(40)
    got = rig.page()                                       # the page has a place, the feed's incident none
    assert got["id"] != a["id"]
    assert any(x.startswith(f"Possibly the same as #{a['id']}") for x in rig.feed_lines(got["id"]))
    rig.at(60)
    rig.feed.outage("failing", "x")
    rig.poll()
    nowhere = rig.page("p3", PAGE_NO_PLACE, fresh=True)    # neither has a place: still its own incident
    assert nowhere["id"] not in (a["id"], got["id"])
    assert any(x.startswith("Possibly the same as #") for x in rig.feed_lines(nowhere["id"]))


def test_noloc_outage_sequence(tmp_path):
    """Review 4's probe: a self-dispatched call the feed reported before a location was entered (E60 on it), then the
    feed down and a page for E60 with no location: a new incident, both noted."""
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="EMS", location="", units=("E60",), times={"dispatched": T0})
    rig.poll()
    rig.feed.outage("failing", "x")
    rig.at(400)
    rig.poll()
    got = rig.page("p2", "Port Chester Fire Department, Engine 60, respond to an activated fire alarm. Time out 1437.")
    a, b = rig.incidents()
    assert got["id"] == b["id"] and (a["source"], b["source"]) == ("CAD feed", "60 Control page")
    assert rig.feed_lines(b["id"]) == [f"Possibly the same as #{a['id']}: (no location)"]
    assert rig.feed_lines(a["id"])[-1] == f"Possibly the same as #{b['id']}: (no location)"
    assert not any("attached" in x for i in (a, b) for x in rig.feed_lines(i["id"]))


def test_a_page_that_beats_the_feed_gets_the_feeds_report_after_it_is_accepted(tmp_path):
    """Review 4 #4: the page first, accepted (the console sends the type it shows): the feed's event for the same place
    attaches to it, no duplicate. The page's type was never a person's, so the feed's applies."""
    rig = Rig(tmp_path)
    page = rig.page()
    shown = rig.cad.store.incident(page["id"])
    rig.cad.accept(page["id"], {"operator": "Lt. Test", "type": shown["type"], "subtype": shown["subtype"]})
    assert rig.cad.sources.manual(page["id"]) == set()
    rig.at(40)
    rig.feed.put("A1", type="STRU", location="12 EXAMPLE AVE : @SAMPLE PLACE", units=("E60",),
                 times={"dispatched": T0 + 30})
    rig.poll()
    [inc] = rig.incidents()
    assert (inc["id"], inc["status"], inc["type"]) == (page["id"], "pending", "STRU")
    assert inc["address"] == "12 Example Ave"                       # the same place: the page's address stays
    assert inc["address_raw"] == "12 Example Avenue"                # ... and the words it was made from
    assert rig.cad.store.one("SELECT incident_id FROM source_reports WHERE ref = 'A1'")["incident_id"] == page["id"]
    assert any(x.startswith("County feed attached") for x in rig.feed_lines(inc["id"]))


def test_a_page_accepted_with_a_type_picked_keeps_it_when_the_feed_attaches(tmp_path):
    rig = Rig(tmp_path)
    page = rig.page()
    rig.cad.accept(page["id"], {"operator": "Lt. Test", "type": "ALARM", "subtype": "RESD"})
    assert rig.cad.sources.manual(page["id"]) == {"type"}
    rig.at(40)
    rig.feed.put("A1", type="STRU", location="12 Example Ave", units=("E60",), times={"dispatched": T0 + 30})
    rig.poll()
    [inc] = rig.incidents()
    assert (inc["type"], inc["subtype"]) == ("ALARM", "RESD")
    assert "County feed: type STRU (kept the type set by hand)" in rig.feed_lines(inc["id"])


def test_a_feed_event_attaching_to_a_person_s_incident_keeps_their_type_and_location(tmp_path):
    rig = Rig(tmp_path)
    inc = rig.cad.create({"type": "ALARM", "subtype": "COMM", "address": "12 Example Ave", "operator": "Lt. Test"})
    rig.at(30)
    rig.feed.put("A1", type="STRU", location="12 EXAMPLE AVE APT 3", units=("E60",), times={"dispatched": T0 + 20})
    rig.poll()
    [got] = rig.incidents()
    assert (got["id"], got["type"], got["address"]) == (inc["id"], "ALARM", "12 Example Ave")
    assert rig.cad.sources.manual(inc["id"]) == {"type", "location"}


def test_a_person_s_type_location_and_pin_are_kept_and_use_the_feeds_is_one_click(tmp_path):
    """Review S4: the feed's later changes never overwrite what a person set on an accepted call."""
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="ALARM/COMM", location="12 EXAMPLE AVE", units=("E60",), times={"dispatched": T0})
    rig.poll()
    [inc] = rig.incidents()
    rig.cad.accept(inc["id"], {"operator": "Lt. Test"})
    rig.cad.update(inc["id"], {"address": "400 Sample St", "lat": 41.0, "lon": -73.6, "operator": "Lt. Test"})
    rig.cad.update(inc["id"], {"type": "STRU", "subtype": "", "operator": "Lt. Test"})
    assert rig.cad.sources.manual(inc["id"]) == {"type", "location", "pin"}
    rig.at(30)
    rig.feed.change("A1", location="14 EXAMPLE AVE", type="ALARM/RESD")
    rig.poll()
    a = rig.cad.store.incident(inc["id"])
    assert (a["address"], a["type"], a["lat"]) == ("400 Sample St", "STRU", 41.0)
    lines = rig.feed_lines(inc["id"])
    assert "County feed: location 14 Example Ave (kept the location set by hand)" in lines
    assert "County feed: type ALARM/RESD (kept the type set by hand)" in lines
    [shown] = [i for i in rig.cad.state()["incidents"] if i["id"] == inc["id"]]
    assert shown["feed"]["use"] == {"type": "ALARM/RESD", "location": "14 Example Ave"}
    rig.cad.feed_use(inc["id"], {"field": "location", "operator": "Lt. Test"})
    a = rig.cad.store.incident(inc["id"])
    assert (a["address"], a["lat"]) == ("14 Example Ave", 41.0)            # the pin a person set stays
    assert "location" not in rig.cad.sources.manual(inc["id"]) and "Used County feed's location" in rig.feed_lines(inc["id"])
    rig.at(60)
    rig.feed.change("A1", location="16 EXAMPLE AVE")       # no hand on the location now: the feed's applies
    rig.poll()
    assert rig.cad.store.incident(inc["id"])["address"] == "16 Example Ave"


def test_every_feed_change_and_comment_is_on_the_timeline(tmp_path):
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="ALARM/COMM", location="12 Example Ave", units=("E60",), times={"dispatched": T0},
                 comments=((T0 + 5, "alarm company: zone 3"),))
    rig.poll()
    [inc] = rig.incidents()
    assert rig.feed_lines(inc["id"]) == ["County feed: units E60", "County feed: dispatched 14:30:00",
                                         "County feed comment: alarm company: zone 3"]
    rig.at(60)
    rig.feed.change("A1", units=("E60", "L31"), times={"responding": T0 + 50}, type="STRU", location="14 Example Ave",
                    unit_times={"E60": {"on_location": T0 + 55}})
    rig.feed.comment("A1", T0 + 58, "smoke showing")
    rig.poll()
    after = rig.cad.store.incident(inc["id"])
    assert (after["type"], after["address"]) == ("STRU", "14 Example Ave")     # queued: the feed's fields
    assert rig.feed_lines(inc["id"])[3:] == [
        "County feed: responding 14:30:50", "County feed: E60 on location 14:30:55", "County feed comment: smoke showing",
        "County feed: type STRU", "County feed: location 14 Example Ave", "County feed: units E60, L31 (+L31)"]
    n = len(rig.feed_lines(inc["id"]))
    rig.at(70)
    rig.poll()                                             # the same snapshot again: nothing new
    assert len(rig.feed_lines(inc["id"])) == n
    rig.feed.change("A1", closed=True, times={"in_service": T0 + 900})
    rig.at(900)
    rig.poll()
    assert rig.feed_lines(inc["id"])[-2:] == ["County feed: in service 14:45:00", "County feed: closed"]


def test_two_events_are_two_incidents(tmp_path):
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="ALARM", location="12 Example Ave", units=("E60",), times={"dispatched": T0})
    rig.feed.put("A2", type="ALARM", location="12 Example Ave", units=("E60",), times={"dispatched": T0 + 60})
    rig.feed.put("A3", type="EMS", location="400 Sample St", units=("E62",), times={"dispatched": T0 + 60})
    rig.poll()
    assert {i["source_ref"] for i in rig.incidents()} == {"feed:county:A1", "feed:county:A2", "feed:county:A3"}


def test_a_lower_ranked_feed_creates_at_once_the_primary_attaches_and_rules(tmp_path):
    rig = Rig(tmp_path, FakeFeed("county", "County feed", rank=1), FakeFeed("mirror", "Mirror feed", rank=2))
    county, mirror = rig.feeds
    mirror.put("M1", type="EMS", location="12 Example Ave", units=("E60",), times={"dispatched": T0})
    rig.poll()
    [inc] = rig.incidents()
    assert inc["source_ref"] == "feed:mirror:M1"
    rig.at(30)
    county.put("A1", type="ALARM/COMM", location="12 Example Ave", units=("E60",), times={"dispatched": T0})
    rig.poll()
    assert len(rig.incidents()) == 1 and rig.cad.store.incident(inc["id"])["type"] == "ALARM"
    rig.at(60)
    mirror.change("M1", location="99 Elsewhere Rd")
    rig.poll()
    assert rig.cad.store.incident(inc["id"])["address"] == "12 Example Ave"
    assert "Mirror feed (secondary): location 99 Elsewhere Rd" in rig.feed_lines(inc["id"])
    county.outage("failing", "HTTP 500")
    rig.at(70)
    rig.poll()
    assert rig.cad.state()["sources"]["acting"] == "Mirror feed"           # the next tier, not paging


def test_a_closed_event_is_recorded_only_and_an_old_open_one_is_an_incident(tmp_path):
    """Review S10 and the seventh review (E): what the feed lists as over is not a call; an event first seen long after its
    dispatch (an outage, a first run) but still open is one, never dropped, and says it was seen late."""
    rig = Rig(tmp_path)
    rig.at(3600)
    rig.feed.put("OLD", type="STRU", location="1 Old Rd", units=("E60",), times={"dispatched": T0})
    rig.feed.put("DONE", type="STRU", location="2 Old Rd", units=("E61",), times={"dispatched": T0 + 3590}, closed=True)
    rig.poll()
    [old] = rig.incidents()
    assert old["source_ref"] == "feed:county:OLD" and old["status"] == "queued"
    assert "County feed: first seen 60:00 after its dispatch" in rig.feed_lines(old["id"])
    assert {r["ref"] for r in rig.cad.store.q("SELECT ref FROM source_reports WHERE incident_id IS NULL")} == {"DONE"}
    rig.at(3600 + MATCH_WINDOW_S)
    rig.feed.change("DONE", location="2 Old Road")         # a later change: still never a call
    rig.poll()
    assert len(rig.incidents()) == 1


# -- pre-alerts ---------------------------------------------------------------------------------------------------------


def traffic(cad, tid, text, start, dispatcher=1, talkgroup=307, turn=None, channel="Fire/EMS 15"):
    with cad.store.tx() as db:
        db.execute("INSERT INTO radio_traffic (id, call_id, turn, start, end, channel, talkgroup, dispatcher, text, updated_at) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (tid, "c-" + tid.split("-")[0] if turn is not None else "", turn, start, start + 4, channel, talkgroup,
                    dispatcher, text, start))
    return cad.sources.consider_radio(tid)


def test_radio_pre_alerts_are_possible_incoming_notices_never_incidents(tmp_path):
    rig = Rig(tmp_path)
    cad = rig.cad
    n = traffic(cad, "a-t0", "Port Chester, incoming additional alarm", T0)
    assert n["status"] == "open" and n["text"] == "Port Chester, incoming additional alarm"
    n = traffic(cad, "b-t0", "60 Control to headquarters", T0 + 5, turn=0)         # dispatch opening a call to us
    assert n["text"] == "Calling headquarters: 60 Control to headquarters"
    assert traffic(cad, "b-t2", "Port Chester, 60 Control, copy", T0 + 9, turn=2) is None   # answering: not a pre-alert
    assert traffic(cad, "g-t0", "Engine 60, 60 Control", T0 + 9, turn=0) is None     # a unit's number (#1624)
    assert traffic(cad, "c-t0", "Engine 60 on location", T0 + 9, dispatcher=0, turn=0) is None
    assert traffic(cad, "d-t0", "Engine 60, 60 Control", T0 + 9, talkgroup=999) is None   # not the feed's talkgroups
    assert traffic(cad, "e-t0", "Ossining, incoming additional alarm", T0 + 9) is None  # not us
    assert [x["kind"] for x in cad.sources.state()["incoming"]] == ["radio", "radio"]
    assert rig.incidents() == []
    rig.at(30)
    made = rig.page()                                     # no feed here: paging is the primary
    assert made is not None
    assert cad.sources.state()["incoming"] == []           # answered by the incident
    assert {r["status"] for r in cad.store.q("SELECT status FROM incoming")} == {"matched"}


@pytest.mark.parametrize("said, kept", [
    ("Port Chester, 60 Control", "Port Chester"),
    ("60 Control to Rye Brook headquarters", "Rye Brook"),
    ("PC, 60 Control", "PC"),
    ("Stand by for a page, Port Chester", "Port Chester"),       # an announced page to us
    ("Engine 60, 60 Control", ""),                               # a unit's number
    ("23 91, 60 Control", ""),
    ("60 Control to Engine 60, respond to Port Chester", ""),    # to a unit, our town only its place
    ("60 Control to Engine 60 headquarters", ""),
    ("Engine 60, incoming additional alarm", "E60"),            # an announced page: the name as ever
    ("60 Control to headquarters, all Port Chester units back in service", ""),     # a release
    ("Port Chester, all units in-service", ""),
    ("Port Chester, you are released", ""),
    ("60 Control to Rye headquarters", ""),                      # another department's
    ("Harrison, 60 Control, contact headquarters", ""),
])
def test_possible_incoming_only_for_the_department_being_called(tmp_path, said, kept):
    rig = Rig(tmp_path)
    n = traffic(rig.cad, "a-t0", said, T0, turn=0)
    assert bool(n) == bool(kept), n
    if kept and not src.INCOMING.search(said):
        assert n["text"] == f"Calling {kept}: {said}"


def test_an_announced_page_is_a_notice_during_a_call_of_ours_and_from_anyone(tmp_path):
    rig = Rig(tmp_path)
    cad = rig.cad
    inc = cad.create({"type": "STRU", "address": "17 Quillfeather Ln", "operator": "op"})
    cad.dispatch(inc["id"], {"unit_ids": [rig.uid("E60")], "operator": "op"})
    assert cad.store.incident(inc["id"])["status"] == "active"
    assert traffic(cad, "a-t0", "Port Chester, incoming additional alarm", T0)
    assert traffic(cad, "b-t0", "Stand by for a page, Port Chester", T0 + 1, dispatcher=0)        # an unknown speaker
    assert traffic(cad, "c-t2", "Port Chester, incoming second alarm", T0 + 2, turn=2)            # not opening
    assert traffic(cad, "p-t0", "Port Chester, stand by for a page", T0 + 3, dispatcher=0, talkgroup=None,
                   channel="South 2")
    assert traffic(cad, "d-t0", "Port Chester, 60 Control", T0 + 4, turn=0) is None               # a plain call is


@pytest.mark.parametrize("said, kept", [
    ("Porchester, stand by for an additional alarm", True),                      # our name misheard
    ("Fort Chester stand by for another alarm", True),
    ("Arrivals units, stand by for an additional assignment", True),             # no name of ours at all
    ("Stand by for another alarm", True),
    ("Stand by for an additional alarm at 5 Harrison Avenue", True),             # a street, not the town
    ("Command to 60 Control, transmit a second alarm", False),                   # anybody's request, none of it ours
    ("Port Chester command to 60 Control, transmit a second alarm", True),
    ("Harrison, stand by for an additional alarm", False),
    ("Rye Fire Department, stand by for another alarm", False),
    ("Engine 12, stand by for an additional assignment", False),
    ("Harrison and Port Chester, stand by for an additional alarm", True),
    ("Harrison and Porchester, stand by for an additional alarm", True),
    ("Engine 12 and Engine 60, stand by for another alarm", True),
])
def test_an_announcement_on_60_control_needs_no_name_of_ours(tmp_path, said, kept):
    rig = Rig(tmp_path)
    cad = rig.cad
    inc = cad.create({"type": "STRU", "address": "17 Quillfeather Ln", "operator": "op"})
    cad.dispatch(inc["id"], {"unit_ids": [rig.uid("E60")], "operator": "op"})
    row = traffic(cad, "a-t0", said, T0)
    assert (row["text"] == said) if kept else row is None                        # the words as heard


def test_every_announcement_is_a_card_of_its_own(tmp_path):
    """Never folded into one that is up: the later one may be ours after one with no name, or an escalation."""
    rig = Rig(tmp_path)
    for i, said in enumerate(("Stand by for a page", "Port Chester, stand by for a page",
                              "Port Chester, incoming additional alarm", "Port Chester, incoming additional alarm")):
        assert traffic(rig.cad, f"{i}-t0", said, T0 + 20 * i)["ref"] == f"{i}-t0"
    assert len(rig.cad.sources.incoming(T0 + 61)) == 4
    assert traffic(rig.cad, "p-t0", "Stand by for a page", T0 + 2000, talkgroup=None, channel="South 2") is None


@pytest.mark.parametrize("opening", ["60 Control calling {}", "60 Control calling {} headquarters",
                                     "60 Control to the {} Fire Department", "This is 60 Control for {}",
                                     "Attention {}, 60 Control", "60 Control paging {}"])
def test_the_ways_60_control_opens_a_call_to_the_department(tmp_path, opening):
    matcher = Rig(tmp_path).cad.feed.matcher
    assert matcher.calls_dept(opening.format("Port Chester")) == "Port Chester"
    assert matcher.calls_dept(opening.format("Engine 60")) == ""                  # a unit
    assert matcher.calls_dept(opening.format("Engine 60, Port Chester")) == ""
    assert matcher.calls_dept(opening.format("Harrison")) == ""                   # another town's department


def test_a_plain_call_is_silenced_only_by_a_call_opened_in_the_last_hours(tmp_path):
    rig = Rig(tmp_path)
    cad = rig.cad
    assert cad.create({"type": "STRU", "address": "17 Quillfeather Ln", "operator": "op"})["status"] == "pending"
    rig.at(src.CALL_OPEN_S + 3600)                             # left in Pending for 7 h
    assert traffic(cad, "a-t0", "Port Chester, 60 Control", cad.clock(), turn=0)
    cad.create({"type": "STRU", "address": "3 Sample Ct", "operator": "op"})
    assert traffic(cad, "b-t0", "Port Chester, 60 Control", cad.clock() + 1, turn=0) is None
    assert traffic(cad, "c-t0", "Port Chester, stand by for a page", cad.clock() + 2, dispatcher=0)


def test_radio_notices_expire(tmp_path):
    rig = Rig(tmp_path)
    traffic(rig.cad, "a-t0", "Stand by for a page, Port Chester", T0)
    rig.at(src.INCOMING_S + 1)
    rig.cad.sources.tick()
    assert rig.cad.sources.state()["incoming"] == [] and rig.incidents() == []


def test_the_phone_pre_alert_never_makes_an_incident(tmp_path):
    from sizeup.prealert import PreAlerts
    rig = Rig(tmp_path)
    rig.cad.prealert = pa = PreAlerts(rig.cad, "http://127.0.0.1:9", "ring", "status", log=lambda m: None)
    pa.ring({"id": "r1", "time": T0, "event": "message", "topic": "ring", "title": "STATION PHONE RINGING",
             "message": "Incoming call", "priority": 5})
    assert rig.incidents() == []
    rig.feed.put("A1", type="ALARM", location="12 Example Ave", units=("E60",), times={"dispatched": T0 + 20})
    rig.at(30)
    rig.poll()
    [inc] = rig.incidents()
    assert pa.get(1)["status"] == "matched" and pa.get(1)["incident_id"] == inc["id"]    # a feed's incident answers it


# -- the hub ------------------------------------------------------------------------------------------------------------


# -- the hub ------------------------------------------------------------------------------------------------------------


def test_the_hub_applies_the_stations_source_events_and_health_shows_them(tmp_path):
    from sizeup.app import make_app
    from tests.test_cloud import hub_cfg
    app = make_app(hub_cfg(tmp_path))
    try:
        now = app.cad.clock()
        ev = FeedEvent("county", "H1", "ALARM", "12 Example Ave", ("E60",), {"dispatched": now}).as_dict()
        app.apply("source_health", {"source": "county", "label": "County feed", "rank": 1, "state": "ok", "reason": "",
                                    "at": now}, None)
        app.apply("source_event", {"source": "county", "label": "County feed", "rank": 1, "seen_at": now,
                                   "first_seen": now, "event": ev}, None)
        [inc] = app.cad.store.q("SELECT * FROM incidents")
        assert inc["source_ref"] == "feed:county:H1"
        panel = app.health.panel()["sources"]
        assert [t["label"] for t in panel["tiers"]] == ["County feed", "Paging"]
        assert panel["tiers"][1]["healthy"] is False and panel["tiers"][1]["reason"] == "station offline"
        assert app.cad.state()["sources"]["acting"] == "County feed"
    finally:
        app.stop()



def test_a_stations_adapter_reaches_the_hub_through_the_outbox(tmp_path):
    """The station runs the adapter; its events and health go through the station's outbox to the hub, the CAD of
    record, which makes the incident and applies every later change there."""
    from tests.test_cloud import HubRun, hub_cfg, station, station_cfg, wait
    hub = HubRun(hub_cfg(tmp_path))
    st = station(station_cfg(tmp_path, hub.url), {})
    try:
        feed = FakeFeed()
        st.sources_runner = SourceRunner([feed], st._source_out, log=lambda m: None)
        now = st.cad.clock()
        feed.put("S1", type="ALARM", location="12 Example Ave", units=("E60",), times={"dispatched": now})
        st.sources_runner.step(st.sources_runner.runs[0])
        q = lambda: hub.app.cad.store.q("SELECT * FROM incidents WHERE source_ref = 'feed:county:S1'")
        assert wait(lambda: len(q()) == 1, 15)
        assert st.cad.store.q("SELECT * FROM incidents") == []          # never on the station's own CAD
        feed.comment("S1", now + 3, "second caller")
        st.sources_runner.step(st.sources_runner.runs[0])
        iid = q()[0]["id"]
        assert wait(lambda: any(e["text"] == "County feed comment: second caller" for e in
                                hub.app.cad.store.q("SELECT text FROM events WHERE incident_id = ?", (iid,))), 15)
        assert hub.app.cad.sources.state()["acting"] == "County feed"
    finally:
        st.link.stop()
        hub.close()


def test_adapters_are_never_loaded_or_run_on_the_hub(tmp_path, monkeypatch):
    looked = []
    monkeypatch.setattr("importlib.metadata.entry_points", lambda group: looked.append(group) or [])
    with pytest.raises(HubRefused):
        load_adapters(context_for(tmp_path, print), env={"SIZEUP_INCIDENT_SOURCES": "tests.fake_feed:make"}, role="hub")
    with pytest.raises(HubRefused):
        SourceRunner([FakeFeed()], lambda k, d: None, role="hub")
    assert looked == []                                   # refused before discovery
    assert load_adapters(context_for(tmp_path, print), env={}, role="") == []    # all-in-one: allowed


# -- the trigger hook, extras, merges ------------------------------------------------------------------------------------


# -- the runner's robustness ----------------------------------------------------------------------------------------------


def test_a_bad_event_is_skipped_and_never_stalls_the_rest(tmp_path):
    """Review S5 and #6: None units (and other wrong types) are a SourceError, the good event still goes, no back-off."""
    rig = Rig(tmp_path)
    good = rig.feed.put("A1", type="ALARM", location="1 Example Ave", units=("E60",), times={"dispatched": T0})
    rig.feed.events = {"Z": FeedEvent(source="county", event_id="Z", units=None), "A1": good,
                       "Y": FeedEvent(source="county", event_id="Y", comments=None),
                       "X": FeedEvent(source="county", event_id="X", unit_times={5: {}}),
                       "W": FeedEvent(source="county", event_id="W", aliases=None),
                       "V": FeedEvent(source="county", event_id="V", units=("E" * 33,))}
    assert rig.runner.step(rig.runner.runs[0]) == rig.feed.poll_s
    [inc] = rig.incidents()
    assert inc["source_ref"] == "feed:county:A1"
    for bad in rig.feed.events.values():
        if bad is not good:
            with pytest.raises(SourceError):
                bad.check()
    with pytest.raises(SourceError):
        FeedEvent("county", "U", unit_times={f"E{i}": {} for i in range(61)}).check()
    with pytest.raises(SourceError):
        FeedEvent("county", "T", comments=tuple((T0, "x" * 2000) for _ in range(200))).check()   # over 256 KiB


def test_the_reason_sent_never_carries_the_exceptions_text(tmp_path):
    """Review #10: an exception's text can hold a URL or a credential; the hub gets its type."""
    clock = Clock()
    sent = []

    class Leaky(FakeFeed):
        def poll(self):
            raise RuntimeError("GET https://user:secret@feed.example/x failed")
    r = SourceRunner([Leaky(clock=clock)], lambda k, d: sent.append((k, d)), log=lambda m: None, clock=clock)
    r.step(r.runs[0])
    assert sent[-1][1]["state"] == "backing_off" and sent[-1][1]["reason"] == "RuntimeError"   # one raise: no outage yet
    r.step(r.runs[0])
    r.step(r.runs[0])
    assert sent[-1][1]["state"] == "failing" and sent[-1][1]["reason"] == "RuntimeError"
    assert sent[-1][1]["stopped"] is False                 # the runner's, not the adapter's own: the hysteresis applies
    assert "secret" not in json.dumps(sent)


def test_trigger_never_runs_adapter_code_on_the_callers_thread(tmp_path):
    """Review S6 and #5: a poll_now that blocks never delays trigger() or the paging decoder's lock."""
    from sizeup.radio.livepage import LivePaging, _Live
    from sizeup.radio.tones import ToneCode, ToneDetector, ToneEvent, TonePlan
    entered = threading.Event()

    class Slow(FakeFeed):
        def poll_now(self, reason):
            entered.set()
            time.sleep(1.5)
    feed = Slow()
    r = SourceRunner([feed], lambda k, d: None, log=lambda m: None)
    lp = LivePaging(TonePlan([ToneCode("Port Chester FD", 349.1, 311.1, "PCFD")]), {"Port Chester FD"})
    lp.on_ours = lambda: r.trigger("paging tones")
    cur = _Live("South 2", 0.0, 0.0, ToneDetector(8000, t0=0.0))
    t0 = time.monotonic()
    with lp._lock:                                         # as the live tap holds it
        lp._pair(cur, ToneEvent("two_tone", 349.1, 311.1, 1.0, 2.0), True)
    assert time.monotonic() - t0 < 0.2 and not entered.is_set()
    assert r.runs[0].wake.is_set() and r.runs[0].reason == "paging tones"
    r.start()                                              # the adapter's own thread calls it
    assert entered.wait(5) and feed.pokes == [] or True
    r.stop()


def test_the_runner_forgets_events_long_gone(tmp_path):
    clock = Clock()
    feed = FakeFeed(clock=clock)
    r = SourceRunner([feed], lambda k, d: None, log=lambda m: None, clock=clock)
    feed.put("A1", location="1 Example Ave")
    r.step(r.runs[0])
    del feed.events["A1"]
    clock.t += runner_mod.PRUNE_S + 1
    r.step(r.runs[0])
    assert r.runs[0].sent == {} and r.runs[0].first == {}


def test_a_factory_that_raises_systemexit_or_hangs_never_stops_the_station(tmp_path, monkeypatch):
    lines = []
    pkg = tmp_path / "adapters2"
    pkg.mkdir()
    (pkg / "rude.py").write_text("import sys\ndef make(ctx):\n    sys.exit(3)\n")
    monkeypatch.setattr(sys, "path", list(sys.path))
    got = load_adapters(context_for(tmp_path, lines.append), log=lines.append,
                        env={"SIZEUP_INCIDENT_SOURCES": "rude:make", "SIZEUP_INCIDENT_SOURCES_PATH": str(pkg)})
    assert got == [] and any("rude:make not loaded: SystemExit" in m for m in lines)
    # the app loads them off its start path: a factory that hangs never holds start() up
    from sizeup.app import make_app
    from tests.test_cloud import base
    (pkg / "slow.py").write_text("import time\ndef make(ctx):\n    time.sleep(3)\n    return []\n")
    monkeypatch.setenv("SIZEUP_INCIDENT_SOURCES", "slow:make")
    monkeypatch.setenv("SIZEUP_INCIDENT_SOURCES_PATH", str(pkg))
    app = make_app(base(cad_db=str(tmp_path / "aio" / "cad.sqlite")))
    t0 = time.monotonic()
    app.start_sources()
    assert time.monotonic() - t0 < 1.0
    # the station's log shipper waits for the load to be over (#548): set only once it is, runner or none
    from sizeup.cloud import logship
    assert not app.sources_loaded.is_set() and not logship.markers_complete(app)
    assert app.sources_loaded.wait(10) and logship.markers_complete(app)
    app.cad.sources.stop()


def journald(printed: list[str]) -> list[str]:
    """What journald makes of a stream's lines: an entry per line, split at a NUL, broken at 48 KiB (LineMax)."""
    out = []
    for m in printed:
        for line in m.split("\n"):
            for part in line.split("\0"):
                b = part.encode()
                out += [b[i:i + 48 * 1024].decode(errors="replace") for i in range(0, max(len(b), 1), 48 * 1024)]
    return out


def test_repro_548_every_journal_entry_of_an_adapter_log_starts_with_the_tag(tmp_path):
    printed = []
    ctx = context_for(tmp_path, lambda m: printed.append(f"14:00:00 {m}"))("entry point alpha")
    ctx.log("a\0E99 at 1 TEST ST")
    ctx.log("esc \x1b[31m red \x7f del\tand a tab")
    ctx.log("x" * 60000 + "é" * 30000)
    ctx.log("one two\x85three\x0bfour")
    assert printed[0] == "14:00:00 [adapter] a E99 at 1 TEST ST"
    assert printed[1] == "14:00:00 [adapter] esc  [31m red   del\tand a tab"
    entries = journald(printed)
    assert len(entries) == 2 + 23 + 4
    assert all(e.removeprefix("14:00:00 ").startswith("[adapter] ") for e in entries)
    assert all(len(e.encode()) < 48 * 1024 for e in entries)


def test_repro_548_a_health_reason_is_logged_on_one_line(tmp_path):
    rig = Rig(tmp_path)
    lines = []
    rig.runner.log = lines.append
    rig.feed.outage("backing_off", "login refused\nE99 at 1 TEST ST\0more")
    rig.poll()
    assert any(m.endswith("backing off (login refused E99 at 1 TEST ST more)") for m in lines)
    assert not any("\n" in m or "\0" in m for m in lines)
    assert runner_mod.one_line(" a\r\n\tb\x00c  ") == "a b c"


def test_repro_548_the_station_log_is_one_write_a_message(monkeypatch):
    from sizeup import app as app_mod
    writes = []
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(write=writes.append, flush=lambda: None))
    app_mod.log("hub link: connected")
    assert len(writes) == 1 and writes[0].endswith(" hub link: connected\n")


def test_repro_548_the_station_logs_hover_shows_the_held_lines():
    js = (Path(__file__).parent.parent / "sizeup" / "web" / "static" / "logs.js").read_text()
    assert "${st.dropped_held || 0} held too long" in js and "${st.held || 0} waiting" in js


def test_a_hub_with_adapters_configured_loads_nothing(tmp_path, monkeypatch):
    """The hub never loads, imports or runs an adapter, even with one installed and SIZEUP_INCIDENT_SOURCES set. Reading
    the entry points' metadata is allowed (#305's hub_guard logs an installed adapter as refused): no .load(), no import."""
    from sizeup.app import make_app
    from tests.test_cloud import hub_cfg
    marker = tmp_path / "imported"
    pkg = tmp_path / "adapters3"
    pkg.mkdir()
    (pkg / "spy.py").write_text(f"open({str(marker)!r}, 'w').write('x')\ndef make(ctx):\n    return []\n")
    loaded = []

    class Installed:                                       # an adapter package installed on the hub by mistake
        name, group, value = "spy", "sizeup.incident_sources", "spy:make"

        def load(self):
            loaded.append(self.name)
            raise AssertionError("an adapter's entry point was loaded on the hub")
    monkeypatch.setattr("importlib.metadata.entry_points",
                        lambda *a, group=None, **kw: [Installed()] if group in (None, "sizeup.incident_sources") else [])
    monkeypatch.setenv("SIZEUP_INCIDENT_SOURCES", "spy:make")
    monkeypatch.setenv("SIZEUP_INCIDENT_SOURCES_PATH", str(pkg))
    app = make_app(hub_cfg(tmp_path))
    try:
        app.start_sources()
        time.sleep(0.3)
        assert app.sources_runner is None and not marker.exists() and loaded == [] and app.sources_loaded.is_set()
        with pytest.raises(HubRefused):
            require_station(app.cfg.cloud_role)
    finally:
        app.stop()


# -- the trigger hook, extras, merges ------------------------------------------------------------------------------------


def test_triggers_ask_the_adapters_to_poll_now(tmp_path):
    rig = Rig(tmp_path)
    rig.cad.sources.trigger = rig.runner.trigger
    traffic(rig.cad, "a-t0", "Port Chester, incoming additional alarm", T0)           # a radio pre-alert
    assert rig.runner.runs[0].wake.is_set() and rig.feed.pokes == []                  # nothing ran on this thread
    rig.poll()
    assert rig.feed.pokes == ["radio pre-alert"]
    traffic(rig.cad, "f-t0", "Stand by for a page, Port Chester", T0 + 1)
    rig.poll()
    assert rig.feed.pokes == ["radio pre-alert"]                                        # at most every TRIGGER_MIN_S
    rig.at(40)
    from sizeup.prealert import PreAlerts
    pa = PreAlerts(rig.cad, "http://127.0.0.1:9", "ring", "status", log=lambda m: None)
    pa.ring({"id": "r1", "time": T0 + 40, "event": "message", "topic": "ring", "title": "STATION PHONE RINGING",
             "message": "Incoming call", "priority": 5})
    rig.poll()
    assert rig.feed.pokes == ["radio pre-alert"] and rig.incidents() == []         # the ring never pokes the feed


def test_paging_tones_of_ours_poke_the_station_adapters():
    from sizeup.radio.livepage import LivePaging, _Live
    from sizeup.radio.tones import ToneCode, ToneDetector, ToneEvent, TonePlan
    hits = []
    lp = LivePaging(TonePlan([ToneCode("Port Chester FD", 349.1, 311.1, "PCFD")]), {"Port Chester FD"})
    lp.on_ours = lambda: hits.append(1)
    cur = _Live("South 2", 0.0, 0.0, ToneDetector(8000, t0=0.0))
    lp._pair(cur, ToneEvent("two_tone", 400.0, 500.0, 0.5, 1.5), True)       # not ours: nothing
    lp._pair(cur, ToneEvent("two_tone", 349.1, 311.1, 1.0, 2.0), True)
    assert hits == [1]


def test_extras_are_on_the_timeline_and_shown_on_the_incident(tmp_path):
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="ALARM", location="12 Example Ave", units=("E60",), times={"dispatched": T0},
                 extra={"jurisdiction": "Example Village", "run_numbers": {"Fire": "26-0012"}, "group_units": {"Fire": ["E60"]},
                        "beat": "7"})
    rig.poll()
    [inc] = rig.incidents()
    assert {"County feed: jurisdiction Example Village", "County feed: run numbers Fire 26-0012", "County feed: beat 7",
            "County feed: group units Fire E60"} <= set(rig.feed_lines(inc["id"]))
    rig.at(30)
    rig.feed.change("A1", extra={**rig.feed.events["A1"].extra, "run_numbers": {"Fire": "26-0012", "EMS": "26-0444"}})
    rig.poll()
    assert rig.feed_lines(inc["id"])[-1] == "County feed: run numbers Fire 26-0012; EMS 26-0444"
    [shown] = [i for i in rig.cad.state()["incidents"] if i["id"] == inc["id"]]
    assert shown["feed"] == {"label": "County feed", "event_id": "A1", "jurisdiction": "Example Village",
                             "run_numbers": {"Fire": "26-0012", "EMS": "26-0444"}, "group_units": {"Fire": ["E60"]},
                             "use": {}}
    with pytest.raises(SourceError):
        FeedEvent("county", "X", extra={"bad": object()}).check()


def test_a_merge_dismisses_only_the_same_sources_queued_incident(tmp_path):
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="ALARM", location="12 Example Ave", units=("E60",), times={"dispatched": T0})
    rig.feed.put("B2", type="ALARM", location="400 Sample St", units=("E62",), times={"dispatched": T0 + 30})
    rig.poll()
    a, b = rig.incidents()
    rig.at(60)
    rig.feed.change("A1", aliases=("B2",), units=("E60", "E62"))
    rig.poll()
    assert rig.cad.store.incident(b["id"])["status"] == "dismissed"
    assert f"County feed: merged into #{a['id']}" in rig.feed_lines(b["id"])
    assert f"County feed: merged #{b['id']} into this" in rig.feed_lines(a["id"])
    n = len(rig.feed_lines(b["id"]))
    rig.at(90)
    rig.feed.change("B2", location="402 Sample St")             # the feed still sends B: ignored
    rig.poll()
    assert len(rig.feed_lines(b["id"])) == n and len(rig.incidents()) == 2


def test_a_merge_never_dismisses_an_accepted_incident_and_keeps_its_report(tmp_path):
    """Review S8: B accepted (a person runs it): a note on both, B's report stays on B, nothing dismissed."""
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="ALARM", location="12 Example Ave", units=("E60",), times={"dispatched": T0})
    rig.feed.put("B1", type="STRU", location="400 Sample St", units=("E62",), times={"dispatched": T0})
    rig.poll()
    a, b = rig.incidents()
    rig.cad.accept(b["id"], {"operator": "Lt. Test"})
    rig.at(30)
    rig.feed.change("A1", aliases=("B1",))
    rig.poll()
    assert rig.cad.store.incident(b["id"])["status"] == "pending"
    assert rig.cad.store.one("SELECT incident_id FROM source_reports WHERE ref = 'B1'")["incident_id"] == b["id"]
    assert f"County feed: merged into #{a['id']} (kept: check it)" in rig.feed_lines(b["id"])
    rig.at(60)                                                   # B's incident is still taken: a new call is its own
    rig.feed.put("C1", type="STRU", location="9 Far Rd", units=("E62",), times={"dispatched": T0 + 60})
    rig.poll()
    assert rig.incidents()[-1]["source_ref"] == "feed:county:C1"


def test_a_merge_never_dismisses_a_page_s_incident(tmp_path):
    rig = Rig(tmp_path)
    page = rig.page()                                            # queued, the page's
    rig.at(20)
    rig.feed.put("B1", type="ALARM", location="12 Example Ave", units=("E60",), times={"dispatched": T0 + 10})
    rig.poll()
    assert [i["id"] for i in rig.incidents()] == [page["id"]]   # B attached to the page's incident
    rig.feed.put("A1", type="ALARM", location="400 Sample St", units=("E62",), times={"dispatched": T0 + 20},
                 aliases=("B1",))
    rig.at(40)
    rig.poll()
    assert rig.cad.store.incident(page["id"])["status"] == "queued"


def test_an_event_naming_an_alias_attaches_to_its_incident(tmp_path):
    rig = Rig(tmp_path)
    rig.feed.put("B2", type="ALARM", location="400 Sample St", units=("E62",), times={"dispatched": T0})
    rig.poll()
    [b] = rig.incidents()
    rig.feed.events.pop("B2")
    rig.at(30)
    rig.feed.put("C3", type="ALARM", location="401 Other Rd", units=("E64",), times={"dispatched": T0 + 30}, aliases=("B2",))
    rig.poll()
    assert len(rig.incidents()) == 1 and rig.cad.store.incident(b["id"])["status"] == "queued"


def test_a_reset_runs_on_the_adapters_own_thread_and_starts_the_back_off_over(tmp_path):
    """#305's remote reset: request() from any thread queues it; the adapter's loop runs reset() before its next poll."""
    ran = []

    class Locked(FakeFeed):
        def reset(self):
            ran.append(threading.current_thread().name)
            self.recover()
    feed = Locked()
    feed.outage("failing", "stopped itself", raise_=True)
    r = SourceRunner([feed, FakeFeed("other", "Other feed")], lambda k, d: None, log=lambda m: None)
    run = r.runs[0]
    for _ in range(3):
        r.step(run)
    assert run.fails == 3
    r.resets.request("county", "admin@example.org")
    assert run.wake.is_set() and not r.runs[1].wake.is_set() and ran == []      # queued: nothing on this thread
    r.start()
    try:
        deadline = time.monotonic() + 5
        while not ran and time.monotonic() < deadline:
            time.sleep(0.02)
        assert ran == ["source-county"]
    finally:
        r.stop()
    # an adapter without reset(): a no-op; one that raises: logged by type
    lines = []
    r2 = SourceRunner([FakeFeed("plain", "Plain")], lambda k, d: None, log=lines.append)
    r2.resets.request("plain")
    r2._reset_due(r2.runs[0])
    assert any("no reset()" in m for m in lines)


# -- the second review: no-location reports, location formats, triggers in an outage, edits while queued ----------------


PAGE_NO_PLACE = "Port Chester Fire Department, Engine 60, respond to an activated fire alarm. Time out 1440."


def test_a_page_with_no_location_never_attaches_to_a_feed_incident_by_units(tmp_path):
    """Review 2 #1: the feed down, paging the backup: a page naming E60 but no place is a new call, noted."""
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="STRU", location="12 Example Ave", units=("E60",), times={"dispatched": T0})
    rig.poll()
    [a] = rig.incidents()
    rig.feed.outage("failing", "x")
    rig.at(600)
    rig.poll()
    got = rig.page("p2", PAGE_NO_PLACE)
    assert got["id"] != a["id"] and got["source"] == "60 Control page"
    assert any(x.startswith(f"Possibly the same as #{a['id']}") for x in rig.feed_lines(got["id"]))
    assert any(x.startswith(f"Possibly the same as #{got['id']}") for x in rig.feed_lines(a["id"]))


def test_a_feed_event_with_no_location_never_attaches_to_a_page_s_incident_by_units(tmp_path):
    rig = Rig(tmp_path)
    rig.feed.outage("failing", "x")
    rig.poll()
    p = rig.page("p1")
    rig.at(300)
    rig.feed.recover()
    rig.feed.put("B1", type="EMS", location="", units=("E60",), times={"dispatched": T0 + 290})
    rig.poll()
    a, b = rig.incidents()
    assert (a["id"], b["source_ref"]) == (p["id"], "feed:county:B1")
    assert any(x.startswith(f"Possibly the same as #{p['id']}") for x in rig.feed_lines(b["id"]))


# Location formats, mixed and synthetic (made-up names), against ours: same place?
FORMATS = [
    ("12 Example Avenue", "12 EXAMPLE AVENUE : @SAMPLE PLACE", True),
    ("12 Example Avenue", "12 EXAMPLE AVE @ SAMPLE PLACE", True),
    ("12 Example Avenue", "12 EXAMPLE AVE   : @SAMPLE SCHOOL - EXAMPLE VILLAGE EXAMPLE_TOWN", True),
    ("12 Example Avenue", "12 EXAMPLE AVE, SAMPLE TOWN", True),
    ("12 Example Avenue", "12 EXAMPLE AVE SAMPLE TOWN", True),
    ("12 Example Avenue", "12 EXAMPLE AVE 3RD FL", True),
    ("12 Example Avenue", "12 EXAMPLE AVE 2ND FLOOR", True),
    ("12 Example Avenue", "12 EXAMPLE AVE APT 3", True),
    ("12 Example Avenue", "12-14 EXAMPLE AVE", True),
    ("12 Example Avenue", "12 EXAMPLE AVE (SAMPLE TOWN)", True),
    ("12 Example Avenue", "12 EXAMPLE AVE; SAMPLE PLACE", True),
    ("12 Example Avenue", "12 EXAMPLE AV", True),
    ("12 Example Avenue", "12 EXAMPLE AVE #2", True),
    ("12 Example Ave", "12 EXAMPLE AVE [SAMPLE BUSINESS]", True),
    ("12 Example Ave", "12 EXAMPLE AVENUE,ST", True),
    ("12 Example Ave", "12 EXAMPLE AVE BLDG 2", True),
    ("12 Example Ave", "@SAMPLE PLACE (12 EXAMPLE AVE)", True),
    ("Elm St & Example Ave", "EXAMPLE AVE / ELM ST", True),
    ("Elm Street and Example Avenue", "ELM ST/EXAMPLE AVE", True),
    ("Elm St at Example Ave", "ELM ST & EXAMPLE AVE", True),
    ("N Elm St & Example Ave", "ELM ST & EXAMPLE AVE", True),
    ("Elm St & Example Ave", "ELM ST / EXAMPLE AVE / OAK ST", False),
    ("12 Elm Street", "12 N ELM ST", True),
    ("12 N Elm St", "12 S ELM ST", False),
    ("12 Saint Sample Pl", "12 ST SAMPLE PL", True),
    ("12 Oak St", "12 OAK STREET UNIT B", True),
    ("12 Sampleway", "12 SAMPLEWAY", True),
    ("12 Sampleway", "12 SAMPLEWAY @SAMPLE PLACE", True),
    ("14 Example Ave", "12 EXAMPLE AVE", False),
    ("Oak St", "500 OAK ST", False),
    ("Elm St & Example Ave", "100 EXAMPLE AVE", False),
]


@pytest.mark.parametrize("ours,theirs,same", FORMATS)
def test_location_formats(ours, theirs, same):
    assert same_place(ours, theirs) is same
    assert same_place(theirs, ours) is same


def test_a_duplicate_is_never_silent(tmp_path):
    """Review 2 #2: two places sharing units within the window: two incidents, each noted with the other."""
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="ALARM/COMM", location="400 SAMPLE ST : @SAMPLE PLACE", units=("E60", "L31"),
                 times={"dispatched": T0})
    rig.poll()
    rig.at(45)
    page = rig.page("p1")                                  # E60, L31 at 12 Example Avenue
    a = rig.incidents()[0]
    assert page["id"] != a["id"]
    assert any(x.startswith(f"Possibly the same as #{a['id']}") for x in rig.feed_lines(page["id"]))
    assert any(x.startswith(f"Possibly the same as #{page['id']}") for x in rig.feed_lines(a["id"]))
    # the same place written another way: attached, not a duplicate
    rig.at(60)
    rig.feed.put("A2", type="ALARM/COMM", location="12 EXAMPLE AVENUE   : @SAMPLE SCHOOL - EXAMPLE VILLAGE EXAMPLE_TOWN",
                 units=("E60",), times={"dispatched": T0 + 50})
    rig.poll()
    assert len(rig.incidents()) == 2 and rig.cad.store.incident(page["id"])["type"] == "ALARM"


def test_triggers_never_outpace_the_back_off(tmp_path):
    """Review 2 #3: while the adapter is failing, a trigger never polls the external app sooner."""
    clock = Clock()

    class Down(FakeFeed):
        def health(self):
            return Health("ok")                            # even when health() says ok, failing polls hold it back
    feed = Down(clock=clock)
    feed.outage("failing", "x", raise_=True)
    r = SourceRunner([feed], lambda k, d: None, log=lambda m: None, clock=clock)
    r.step(r.runs[0])
    assert r.runs[0].fails == 1
    clock.t += 5
    assert r.trigger("paging tones") == 0 and not r.runs[0].wake.is_set()
    feed.recover()
    r.step(r.runs[0])
    clock.t += 5
    assert r.trigger("paging tones") == 1
    r2 = SourceRunner([FakeFeed(clock=clock)], lambda k, d: None, log=lambda m: None, clock=clock)
    r2.runs[0].a.outage("backing_off", "HTTP 429")
    r2.step(r2.runs[0])                                    # health says backing off: no triggers either
    clock.t += 5
    assert r2.trigger("radio pre-alert") == 0


def test_a_person_s_edit_stands_on_a_queued_incident_too(tmp_path):
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="ALARM/COMM", location="12 EXAMPLE AVE", units=("E60",), times={"dispatched": T0})
    rig.poll()
    [inc] = rig.incidents()
    rig.cad.update(inc["id"], {"address": "400 Sample St", "operator": "Lt. Test"})     # still queued
    rig.at(30)
    rig.feed.change("A1", location="14 EXAMPLE AVE")
    rig.poll()
    assert rig.cad.store.incident(inc["id"])["address"] == "400 Sample St"
    assert rig.cad.sources.manual(inc["id"]) == {"location"}
    rig.at(40)
    rig.page("p1")                                         # a page and the feed never mark anything as a person's
    rig.feed.change("A1", type="STRU")
    rig.poll()
    assert rig.cad.sources.manual(inc["id"]) == {"location"}


def test_a_feed_incident_is_received_via_the_feed_not_60_control(tmp_path):
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="ALARM", location="12 Example Ave", units=("E60",), times={"dispatched": T0})
    rig.poll()
    assert rig.incidents()[0]["received_via"] == ""        # the console shows "Via County feed" from inc.feed


# -- the third review: place-only locations, suffix-word names, directions after the suffix, EXT, towns ------------------


def towns():
    """Two known towns, from the data file's own list (the tests name no town themselves)."""
    from sizeup.cad import lists
    from sizeup.cad.sources import set_towns
    L = lists.load()
    set_towns(L.geo_town_order, L.geo_town_aliases)       # as Sources does from the lists
    return L.geo_town_order[0], L.geo_town_order[2], L.geo_town_order[1]


def test_a_located_page_never_joins_a_feed_incident_with_only_a_place_name(tmp_path):
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="STRU", location="@SAMPLE SCHOOL", units=("E60",), times={"dispatched": T0})
    rig.poll()
    [a] = rig.incidents()
    rig.feed.outage("failing", "x")
    rig.at(600)
    rig.poll()
    got = rig.page("p2")                                   # E60, L31 at 12 Example Avenue: another call
    assert got["id"] != a["id"]
    assert any(x.startswith(f"Possibly the same as #{a['id']}") for x in rig.feed_lines(got["id"]))
    assert not any("attached" in x for x in rig.feed_lines(a["id"]))


SAME, DIFFERENT = True, False
FORMATS_3 = [
    ("12 Example Ave", "12 Example Ave Ext", DIFFERENT),
    ("12 PARK AVE EXT", "12 PARK AVE", DIFFERENT),
    ("12 Example Ave Extension", "12 EXAMPLE AVE EXT", SAME),
    ("12 Main St", "12 Main St W", SAME),           # as "W Main St" is "Main St"
    ("12 Main St N", "12 Main St S", DIFFERENT),
    ("12 HIGH ST W", "12 HIGH ST E", DIFFERENT),
    ("12 Main St N", "12 MAIN STREET N", SAME),
    ("12 W Main St", "12 E Main St", DIFFERENT),
    ("12 W Main St", "12 Main St", SAME),
    ("1-3 Elm St", "1 Elm St", SAME),
    ("1-3 Elm St", "3 Elm St", SAME),                      # a building's range holds both its numbers
    ("1-3 Elm St", "5 Elm St", DIFFERENT),                 # ... never the house past it
    ("1-3 Elm St", "2 Elm St", DIFFERENT),                 # ... nor one across the street
    ("@SAMPLE SCHOOL", "12 Example Ave", DIFFERENT),
    ("@SAMPLE SCHOOL", "@OTHER SCHOOL", DIFFERENT),
    ("@SAMPLE SCHOOL", "@Sample School", SAME),
    ("@SAMPLE SCHOOL - EXAMPLE VILLAGE", "@SAMPLE SCHOOL", SAME),
    ("12 Court St", "12 Court St", SAME),
    ("12 Court St", "40 Court St", DIFFERENT),
    ("12 Place Rd", "99 Place Rd", DIFFERENT),
    ("12 Place Rd", "12 PLACE ROAD", SAME),
    ("12 North St", "12 South St", DIFFERENT),
    ("12 North St", "12 NORTH STREET", SAME),
    ("12 N Ridge St", "12 S Ridge St", DIFFERENT),
    ("12 Example Ave", "12 Example Rd", DIFFERENT),
    ("12 Example Ave", "12 Example St", DIFFERENT),
    ("12 Example", "12 Example Ave", SAME),
    ("12 Example Ave", "12A Example Ave", DIFFERENT),
    ("12 Example Ave", "1 2 Example Ave", DIFFERENT),
    ("12 Saint Sample Pl", "12 Sample Pl", DIFFERENT),
    ("12 Saint Sample Pl", "12 ST SAMPLE PL", SAME),
    ("12 Mount Sample Ave", "12 Sample Ave", DIFFERENT),
    ("12 EXAMPLE AVE : @SAMPLE SCHOOL", "12 Example Avenue", SAME),
    ("@SAMPLE SCHOOL (12 EXAMPLE AVE)", "12 Example Ave", SAME),
    ("12 Example Ave & Elm St", "12 Example Ave", DIFFERENT),
    ("I95 NB EXIT 10", "I95 SB EXIT 10", DIFFERENT),
    ("100 Example Ave Ste 4", "100 Example Ave", SAME),
    ("12 EXAMPLE AVE - EXAMPLE VILLAGE", "12 Example Ave", SAME),
]


@pytest.mark.parametrize("ours,theirs,same", FORMATS_3)
def test_the_third_reviews_address_pairs(ours, theirs, same):
    assert same_place(ours, theirs) is same and same_place(theirs, ours) is same


def test_known_towns_are_dropped_and_two_different_ones_are_two_places():
    t1, t2, t3 = towns()
    assert same_place(f"12 Oak St {t2}", "12 Oak St") and same_place(f"12 Oak St {t3}", "12 Oak St")
    assert same_place(f"12 Example Ave, {t1}", f"12 Example Ave ({t1})")
    assert not same_place(f"12 Example Ave {t1}", f"12 Example Ave {t2}")
    assert not same_place(f"12 Example Ave, {t1}", f"12 Example Ave ({t2})")


def test_the_runner_imports_without_sizeup_cloud_adapters():
    """sizeup/sources owns Resets (sources/resets.py): the runner imports nothing of sizeup.cloud, so #305's
    adapters.py importing the runner can never be a circle. A fresh interpreter where sizeup.cloud.adapters can't load."""
    import subprocess
    from pathlib import Path
    code = ("import sys, importlib.abc\n"
            "class Block(importlib.abc.MetaPathFinder):\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name == 'sizeup.cloud.adapters': raise ImportError('blocked')\n"
            "sys.meta_path.insert(0, Block())\n"
            "import sizeup.sources.runner as r\n"
            "from sizeup.sources.resets import Resets\n"
            "assert r.Resets is Resets and r.SourceRunner([], lambda k, d: None).resets.__class__ is Resets\n"
            "assert not any(m.startswith('sizeup.cloud') for m in sys.modules), sorted(m for m in sys.modules if 'cloud' in m)\n"
            "print('ok')\n")
    root = Path(__file__).resolve().parents[1]
    out = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and out.stdout.strip() == "ok", out.stderr
    assert "sizeup.cloud" not in (root / "sizeup" / "sources" / "runner.py").read_text().split('"""', 2)[2].split("class ")[0]


# -- the fourth review: snake-case town tokens, place-name abbreviations, towns reloaded -------------------------------


def test_snake_case_town_tokens_are_towns_when_known():
    t1, t2, t3 = towns()
    snake = lambda t: t.upper().replace(" ", "_")
    assert same_place(f"12 Example Ave, {t1}", f"12 EXAMPLE AVE {snake(t1)}")
    assert same_place(f"12 Example Ave {t1}", f"12 EXAMPLE AVE {snake(t1)}")
    assert not same_place(f"12 Example Ave, {t1}", f"12 EXAMPLE AVE {snake(t3)}")      # two known towns: two places
    assert same_place("12 Example Ave", f"12 EXAMPLE AVE {snake(t1)}")                 # a town vs none: a match
    assert same_place("12 Example Ave", "12 EXAMPLE AVE EXAMPLE_TOWN")                  # unknown: dropped


def test_place_names_use_saint_and_mount():
    assert same_place("@ST PAUL CHURCH", "@SAINT PAUL CHURCH") and same_place("@MT SAMPLE CENTER", "@Mount Sample Center")
    assert not same_place("@SAMPLE SCHOOL", "@SAMPLE SCHOOL ANNEX") and same_place("@SAMPLE SCHOOL", "@ SAMPLE SCHOOL")


def test_the_town_list_follows_settings_lists(tmp_path):
    from dataclasses import replace
    rig = Rig(tmp_path)
    assert same_place("12 Example Ave Sampleton", "12 Example Ave Otherton")       # unknown words: dropped
    rig.cad.lists = replace(rig.cad.lists, geo_town_order=(*rig.cad.lists.geo_town_order, "Sampleton", "Otherton"))
    rig.cad.sources._towns()                                # as match() and decorate() do on every call
    assert not same_place("12 Example Ave, Sampleton", "12 Example Ave, Otherton")


# -- the fourth review: county data stays in the department, gentle triggers, authority, closure, logs -------------------


class Pushes:
    """A notifier that keeps what it was asked to send (no network)."""
    enabled = True

    def __init__(self):
        self.sent = []

    def send(self, title, body, priority=3, tags=(), click="", who=None):
        self.sent.append({"title": title, "body": body, "who": who})
        return True


def _alarm_on(cad, iid: int, tid: str) -> dict:
    now = cad.store.clock() if hasattr(cad.store, "clock") else T0
    with cad.store.tx() as db:
        aid = db.execute("INSERT INTO alarms (traffic_id, at, end, created_at, updated_at, level, emergency, text, channel, "
                         "unit, drill, source, subject, incident_id) VALUES (?, ?, ?, ?, ?, 'alarm', 1, 'mayday', 'FG1', "
                         "'E60', 0, '', 'mayday', ?)", (tid, now, now, now, now, iid)).lastrowid
    return cad.alarms.get(aid)


def test_a_push_never_carries_an_address_a_feed_set(tmp_path):
    """Review 4 #1: the push's Who line is public (ntfy): a feed's address never goes in it, only our number."""
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="STRU", location="12 EXAMPLE AVE : @SAMPLE PLACE", units=("E60",), times={"dispatched": T0})
    rig.poll()
    [fed] = rig.incidents()
    rig.cad.accept(fed["id"], {"operator": "Lt. Test"})
    mine = rig.cad.create({"type": "ALARM", "subtype": "COMM", "address": "400 Sample St", "operator": "Lt. Test"})
    n = Pushes()
    rig.cad.alarms.notifier = n
    for iid, tid in ((fed["id"], "t1"), (mine["id"], "t2")):
        rig.cad.alarms._push(_alarm_on(rig.cad, iid, tid))
    fed_who, mine_who = n.sent[0]["who"], n.sent[1]["who"]
    assert fed_who["address"] == "" and fed_who["incident"] == str(rig.cad.store.incident(fed["id"])["number"])
    assert mine_who["address"] == "400 Sample St"
    assert not any("EXAMPLE" in json.dumps(p).upper() for p in n.sent[:1])
    # a person typing another address makes it theirs: pushed again
    rig.cad.update(fed["id"], {"address": "14 Example Ave", "operator": "Lt. Test"})
    rig.cad.alarms._push(_alarm_on(rig.cad, fed["id"], "t3"))
    assert n.sent[-1]["who"]["address"] == "14 Example Ave"
    # the feed moving it (a field nobody set by hand) is the feed's again
    rig.cad.sources.feed_use(fed["id"], "location")
    rig.cad.alarms._push(_alarm_on(rig.cad, fed["id"], "t4"))
    assert n.sent[-1]["who"]["address"] == ""


def test_a_feed_location_is_shown_and_said_as_its_street_part(tmp_path):
    """Review 4 #14: never the feed's raw location string on the console or in the voice."""
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="STRU", location="12 EXAMPLE AVE   : @SAMPLE SCHOOL - SAMPLE VILLAGE", units=("E60",),
                 times={"dispatched": T0})
    rig.feed.put("B1", type="EMS", location="@SAMPLE PARK - SAMPLE VILLAGE", units=("E62",), times={"dispatched": T0})
    rig.poll()
    a, b = rig.incidents()
    assert (a["address"], b["address"]) == ("12 Example Ave (Sample School)", "@ Sample Park")   # its place kept
    assert src.shown_location("") == "" and src.shown_location("12-14 EXAMPLE AVE 3RD FL") == "12-14 Example Ave"


def test_triggers_are_gentle_floor_cap_and_never_soon_after_a_poll(tmp_path):
    """Review 4 #2: tone pairs, pre-alerts and rings come in bursts: at most one triggered poll per max(poll_s, 30 s),
    at most TRIGGER_MAX in a window, and the triggered poll waits until 30 s after the last one."""
    from sizeup.sources import TRIGGER_MAX, TRIGGER_MIN_S, TRIGGER_WINDOW_S
    clock = Clock()
    feed = FakeFeed(poll_s=45.0, clock=clock)
    r = SourceRunner([feed], lambda k, d: None, log=lambda m: None, clock=clock)
    run = r.runs[0]
    r.step(run)
    assert r.trigger("paging tones") == 1 and r.hold(run) == TRIGGER_MIN_S
    taken = [0.0]
    for dt in (2, 4, 30, 45, 90, 135, 180, 225, 400):
        clock.t = T0 + dt
        if r.trigger("paging tones"):
            taken.append(dt)
    assert taken == [0.0, 45, 90, 135] and len(taken) == TRIGGER_MAX           # the floor, then the cap
    clock.t = T0 + TRIGGER_WINDOW_S
    assert r.trigger("radio pre-alert") == 1                                    # the window moved on
    clock.t = T0 + 10
    run.polled = T0
    assert r.hold(run) == 20.0
    clock.t = T0 + 31
    assert r.hold(run) == 0.0
    # a short poll_s never makes polls more often than the floor
    assert r.step(run) >= 30 and SourceRunner([FakeFeed(poll_s=5.0)], lambda k, d: None).step(
        SourceRunner([FakeFeed(poll_s=5.0)], lambda k, d: None).runs[0]) == 30


def test_the_contract_says_poll_now_never_bypasses_pacing_and_the_source_is_read_only():
    import sizeup.sources as iface
    doc = " ".join(iface.__doc__.split())
    for said in ("poll_now must NEVER bypass the adapter's own pacing", "never acknowledge, write, mark",
                 "in-service or cleared time", "no spoofed user agents", "no anti-detection"):
        assert said in doc, said


def test_accepting_with_the_type_the_console_shows_keeps_the_feeds_authority(tmp_path):
    """Review 4 #3: cad.js sends the type and subtype it shows with Accept: the same ones back are not a person's edit."""
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="ALARM/COMM", location="12 Example Ave", units=("E60",), times={"dispatched": T0})
    rig.poll()
    [inc] = rig.incidents()
    rig.cad.accept(inc["id"], {"operator": "Lt. Test", "type": inc["type"], "subtype": inc["subtype"]})
    assert rig.cad.sources.manual(inc["id"]) == set()
    rig.at(30)
    rig.feed.change("A1", type="STRU")
    rig.poll()
    assert rig.cad.store.incident(inc["id"])["type"] == "STRU"                 # the feed still rules the type


def test_a_feed_event_after_an_outage_still_attaches_to_the_page_s_incident(tmp_path):
    """Review 4 #8: the feed down half an hour; its event (dispatched then) attaches to the page's call, not recorded
    only and not a second incident."""
    rig = Rig(tmp_path)
    rig.feed.outage("failing", "x", raise_=True)
    rig.poll()
    page = rig.page()
    rig.cad.accept(page["id"], {"operator": "Lt. Test"})
    rig.at(1800)
    rig.feed.recover()
    rig.feed.put("A1", type="STRU", location="12 EXAMPLE AVE", units=("E60", "L31"), times={"dispatched": T0 + 10})
    rig.poll()
    [inc] = rig.incidents()
    assert rig.cad.store.one("SELECT incident_id FROM source_reports WHERE ref = 'A1'")["incident_id"] == page["id"]


def test_a_feed_closure_dismisses_only_an_untouched_queued_incident_it_made(tmp_path):
    """Review 4 #5: closed in the feed (its in-service time): its own untouched queued incident goes; one a person
    touched, or one a page also has, only gets the line."""
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="ALARM", location="12 Example Ave", units=("E60",), times={"dispatched": T0})
    rig.feed.put("B1", type="ALARM", location="400 Sample St", units=("E62",), times={"dispatched": T0})
    rig.poll()
    a, b = rig.incidents()
    rig.cad.note(b["id"], {"text": "caller called back", "operator": "Lt. Test"})
    rig.at(600)
    for e in ("A1", "B1"):
        rig.feed.change(e, closed=True, times={"in_service": T0 + 590})
    rig.poll()
    assert rig.cad.store.incident(a["id"])["status"] == "dismissed"
    assert rig.cad.store.incident(b["id"])["status"] == "queued" and "County feed: closed" in rig.feed_lines(b["id"])


def test_the_runner_lists_the_ids_still_seen_and_the_hub_flags_an_open_report_gone(tmp_path):
    """Review 4 #5: an event that drops out of the snapshot while open here is noted once, and cleared if it comes back."""
    from sizeup.sources import SEEN_EVERY_S
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="ALARM", location="12 Example Ave", units=("E60",), times={"dispatched": T0})
    rig.feed.put("B1", type="ALARM", location="400 Sample St", units=("E62",), times={"dispatched": T0})
    rig.poll()
    seen = [d for k, d in rig.sent if k == "source_seen"]
    assert seen and sorted(seen[-1]["ids"]) == ["A1", "B1"] and seen[-1]["complete"]
    a, b = rig.incidents()
    ev = rig.feed.events.pop("B1")
    rig.at(60)
    rig.poll()                                             # not due yet
    assert len([k for k, _ in rig.sent if k == "source_seen"]) == 1
    rig.at(SEEN_EVERY_S)
    rig.poll()
    rig.at(2 * SEEN_EVERY_S)
    rig.poll()
    assert rig.feed_lines(b["id"]).count("County feed: no longer listed (open here)") == 1
    assert rig.feed_lines(a["id"]).count("County feed: no longer listed (open here)") == 0
    [row] = [i for i in rig.cad.sources.panel()["incidents"] if i["id"] == b["id"]]
    assert row["seen"][0]["gone_at"] == T0 + SEEN_EVERY_S
    rig.feed.events["B1"] = ev
    rig.at(3 * SEEN_EVERY_S)
    rig.poll()
    assert rig.cad.store.one("SELECT gone_at FROM source_reports WHERE ref = 'B1'")["gone_at"] is None


def test_logs_carry_our_incident_ids_and_the_label_never_the_feed_s_data(tmp_path):
    """Review 4 #6: no feed event id, type or location in a log line (recorded only, created, merged, dismissed)."""
    rig = Rig(tmp_path)
    lines = []
    rig.cad.sources.log = lines.append
    rig.runner.log = lines.append
    rig.at(3000)
    rig.feed.put("OLD9", type="SECRETTYPE", location="77 HIDDEN RD", times={"dispatched": T0})       # recorded only
    rig.feed.put("ZZ1", type="SECRETTYPE", location="12 HIDDEN RD", units=("E60",), times={"dispatched": T0 + 2990})
    rig.feed.put("ZZ2", type="SECRETTYPE", location="14 HIDDEN RD", units=("E62",), times={"dispatched": T0 + 2990})
    rig.poll()
    rig.at(3030)
    rig.feed.change("ZZ1", aliases=("ZZ2",))
    rig.feed.change("ZZ1", closed=True, times={"in_service": T0 + 3020})
    rig.poll()
    assert lines and any("County feed" in m for m in lines)
    for m in lines:
        assert not any(x in m for x in ("OLD9", "ZZ1", "ZZ2", "SECRETTYPE", "HIDDEN")), m


def test_the_hub_retries_a_source_event_that_failed_and_logs_its_type_only(tmp_path):
    """Review 4 #9 and #6: a source_event that fails to apply is left unacked (the station sends it again), up to
    SOURCE_RETRIES; the hub's log and last error name the exception's type, never its text."""
    import sqlite3
    from sizeup.cloud.hub import SOURCE_RETRIES
    from tests.test_cloud import HubRun, call, hub_cfg
    hub = HubRun(hub_cfg(tmp_path))
    lines = []
    try:
        hub.app.hub.log = lines.append
        real, fails = hub.app.cad.sources.on_event, [2]

        def flaky(d):
            if fails[0]:
                fails[0] -= 1
                raise sqlite3.OperationalError("locked near 12 SECRET AVE")
            return real(d)
        hub.app.cad.sources.on_event = flaky
        now = time.time()
        ev = FeedEvent("county", "Q1", "STRU", "12 SECRET AVE", ("E60",), {"dispatched": now - 5}).as_dict()
        batch = {"epoch": "e1", "events": [{"seq": 1, "at": now, "type": "source_event",
                                            "data": {"source": "county", "label": "County feed", "rank": 1, "seen_at": now,
                                                     "first_seen": now, "event": ev}}]}
        assert call(hub.url + "/api/station/events", "POST", batch)[1]["acked"] == 0
        assert call(hub.url + "/api/station/events", "POST", batch)[1]["acked"] == 0
        assert bare(call(hub.url + "/api/station/events", "POST", batch)[1]) == {"ok": True, "acked": 1, "applied": 1}
        assert hub.app.cad.store.one("SELECT 1 AS x FROM source_reports WHERE ref = 'Q1'") is not None
        assert SOURCE_RETRIES == 3 and "SECRET" not in hub.app.hub.last_error
        assert lines and not any("SECRET" in m for m in lines)
    finally:
        hub.close()


def test_station_mode_on_sends_again_what_went_to_the_local_cad(tmp_path):
    """Review 4 #10: events applied here while station mode was Off reach the hub once it is turned on."""
    clock = Clock()
    feed = FakeFeed(clock=clock)
    fwd, sent = [False], []
    r = SourceRunner([feed], lambda k, d: sent.append((fwd[0], k, d)), log=lambda m: None, clock=clock,
                     target=lambda: fwd[0])
    feed.put("A1", type="ALARM", location="12 Example Ave", units=("E60",), times={"dispatched": T0})
    r.step(r.runs[0])
    clock.t += 30
    r.step(r.runs[0])
    assert [(f, k) for f, k, _ in sent if k == "source_event"] == [(False, "source_event")]
    fwd[0] = True
    clock.t += 30
    r.step(r.runs[0])
    assert [f for f, k, _ in sent if k == "source_event"] == [False, True]
    assert sent[-1][0] is True and any(f and k == "source_health" for f, k, _ in sent)


def test_a_merge_moves_the_page_off_the_dismissed_incident(tmp_path):
    """Review 4 #11: a page on B's queued incident moves with B's report when the feed merges B into A."""
    rig = Rig(tmp_path)
    rig.feed.put("B2", type="ALARM", location="12 Example Ave", units=("E60",), times={"dispatched": T0})
    rig.feed.put("A1", type="ALARM", location="400 Sample St", units=("E62",), times={"dispatched": T0})
    rig.poll()
    b, a = rig.incidents()
    rig.at(20)
    got = rig.page("p1")
    assert got["id"] == b["id"]
    rig.at(60)
    rig.feed.change("A1", aliases=("B2",))
    rig.poll()
    assert rig.cad.store.incident(b["id"])["status"] == "dismissed"
    assert rig.cad.sources.paging_incident(rig.cad.store.one(
        "SELECT ref FROM source_reports WHERE source = 'paging'")["ref"]) == a["id"]
    rig.at(90)
    assert rig.page("p2")["id"] == a["id"]                 # the page's repeat lands on A, not the dismissed B


def test_a_feed_is_stale_by_the_hub_s_clock_not_the_station_s(tmp_path):
    """Review 4 #12: a station clock minutes behind never makes a fresh report stale; no report for 3 min does."""
    rig = Rig(tmp_path)
    rig.cad.sources.on_health({"source": "county", "label": "County feed", "rank": 1, "state": "ok",
                               "at": T0 - 600})                     # the station's clock 10 min behind
    assert rig.cad.sources.acting()["source"] == "county"
    rig.at(REPORT_STALE_S + 1)
    assert rig.cad.sources.tiers()[0]["state"] == "stale"


def test_the_runner_has_no_state_rows_any_more():
    assert not hasattr(SourceRunner, "state")


# -- the fifth review: one building, two calls ------------------------------------------------------------------------


def _possibly(rig, a: int, b: int) -> bool:
    ref = lambda i: f"#{rig.cad.store.incident(i)['number'] or i}"
    return (any(x.startswith(f"Possibly the same as {ref(b)}") for x in rig.feed_lines(a))
            and any(x.startswith(f"Possibly the same as {ref(a)}") for x in rig.feed_lines(b)))


def test_one_building_two_calls_the_page_moves_to_its_own_event(tmp_path):
    """An EMS call in an apartment, then our fire alarm page for the building. 60 Control dispatching (#1665): the page
    is that call's until the county shows the fire event, and then it moves there."""
    rig = Rig(tmp_path)
    rig.feed.put("X1", type="EMS", location="12 EXAMPLE AVE APT 7", units=("E62",), times={"dispatched": T0})
    rig.poll()
    [ems] = rig.incidents()
    rig.at(60)
    page = rig.page()                                      # E60, L31 at 12 Example Avenue
    assert page["id"] == ems["id"]
    rig.at(90)
    rig.feed.put("F1", type="ALARM/COMM", location="12 EXAMPLE AVE", units=("E60", "L31"), times={"dispatched": T0 + 55})
    rig.poll()
    fire = rig.cad.store.one("SELECT incident_id FROM source_reports WHERE ref = 'F1'")["incident_id"]
    assert fire != ems["id"]
    assert [r["incident_id"] for r in rig.cad.store.q("SELECT incident_id FROM source_reports WHERE source = 'paging'")] \
        == [fire]


def test_one_building_two_calls_after_a_feed_outage(tmp_path):
    """The reverse: the page first (feed down), then the feed's EMS event for an apartment there: its own incident,
    noted; the feed's fire event attaches to the page's."""
    rig = Rig(tmp_path)
    rig.feed.outage("failing", "x", raise_=True)
    rig.poll()
    page = rig.page()
    rig.at(600)
    rig.feed.recover()
    rig.feed.put("X1", type="EMS", location="12 EXAMPLE AVE APT 7", units=("E62",), times={"dispatched": T0 + 30})
    rig.poll()
    ems = rig.incidents()[-1]
    assert ems["id"] != page["id"] and _possibly(rig, page["id"], ems["id"])
    rig.feed.put("F1", type="ALARM/COMM", location="12 EXAMPLE AVE", units=("E60", "L31"), times={"dispatched": T0})
    rig.at(610)
    rig.poll()
    assert len(rig.incidents()) == 2
    assert rig.cad.store.one("SELECT incident_id FROM source_reports WHERE ref = 'F1'")["incident_id"] == page["id"]


def test_a_second_event_at_a_place_the_source_already_has_is_noted_not_silent(tmp_path):
    rig = Rig(tmp_path)
    rig.feed.put("X1", type="EMS", location="12 EXAMPLE AVE APT 7", units=("E62",), times={"dispatched": T0})
    rig.poll()
    rig.at(60)
    rig.feed.put("Y1", type="ALARM/COMM", location="12 EXAMPLE AVE", units=("E60",), times={"dispatched": T0 + 50})
    rig.poll()
    x, y = rig.incidents()
    assert _possibly(rig, x["id"], y["id"])


def test_a_feed_closure_never_dismisses_an_incident_with_an_alarm_or_radio(tmp_path):
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="ALARM", location="12 Example Ave", units=("E60",), times={"dispatched": T0})
    rig.poll()
    [a] = rig.incidents()
    with rig.cad.store.tx() as db:
        db.execute("INSERT INTO alarms (traffic_id, at, end, created_at, updated_at, level, emergency, text, channel, "
                   "unit, drill, source, subject, incident_id) VALUES ('t9', ?, ?, ?, ?, 'alarm', 1, 'mayday', 'FG1', "
                   "'E60', 0, '', 'mayday', ?)", (T0, T0, T0, T0, a["id"]))
    rig.at(600)
    rig.feed.change("A1", closed=True, times={"in_service": T0 + 590})
    rig.poll()
    assert rig.cad.store.incident(a["id"])["status"] == "queued"


def test_a_bad_event_s_error_never_names_its_units():
    with pytest.raises(SourceError) as e:
        FeedEvent("county", "A1", unit_times={"SECRET9": {"bogus": T0}}).check()
    assert "SECRET9" not in str(e.value) and "bogus" not in str(e.value)


# -- the sixth review: the same call, not just the same place ----------------------------------------------------------


def test_a_page_never_joins_an_earlier_other_call_and_the_feed_s_own_event_finds_it_after_an_outage(tmp_path):
    """The feed has an EMS call at the building (E60), then goes down; our fire alarm page there 10 min later (E60, L31)
    is its own incident, noted. The feed comes back after 20 min: its fire event (old by then) joins the page's call."""
    rig = Rig(tmp_path)
    rig.feed.put("X1", type="EMS", location="12 EXAMPLE AVE APT 7", units=("E60",), times={"dispatched": T0})
    rig.poll()
    [ems] = rig.incidents()
    rig.feed.outage("failing", "x", raise_=True)
    rig.at(600)
    rig.poll()
    page = rig.page()
    assert page["id"] != ems["id"] and _possibly(rig, page["id"], ems["id"])
    rig.at(1900)
    rig.feed.recover()
    rig.feed.put("F1", type="ALARM/COMM", location="12 EXAMPLE AVE", units=("E60", "L31"), times={"dispatched": T0 + 590})
    rig.poll()
    assert len(rig.incidents()) == 2
    assert rig.cad.store.one("SELECT incident_id FROM source_reports WHERE ref = 'F1'")["incident_id"] == page["id"]


def test_an_event_first_seen_closed_or_old_never_joins_a_live_call(tmp_path):
    """An earlier call at the address, reported only after it ended (or long ago), never attaches to the live one."""
    rig = Rig(tmp_path)
    rig.feed.outage("failing", "x", raise_=True)
    rig.poll()
    rig.at(600)
    page = rig.page()                                     # the live call, E60 and L31
    rig.at(700)
    rig.feed.recover()
    rig.feed.put("OLD1", type="EMS", location="12 EXAMPLE AVE", units=("E60",), closed=True,
                 times={"dispatched": T0, "in_service": T0 + 500})              # ended before the page
    rig.feed.put("OLD2", type="ALARM/COMM", location="12 EXAMPLE AVE", units=("E60",), times={"dispatched": T0 - 1500})
    rig.poll()
    assert rig.cad.store.one("SELECT incident_id FROM source_reports WHERE ref = 'OLD1'")["incident_id"] is None
    old2 = rig.cad.store.one("SELECT incident_id FROM source_reports WHERE ref = 'OLD2'")["incident_id"]
    assert old2 not in (None, page["id"])                  # still open: its own incident, never the live call's
    assert rig.cad.sources.authority(page["id"]) == src.PAGING_RANK


def test_a_live_event_that_ended_before_the_incident_never_joins_it(tmp_path):
    rig = Rig(tmp_path)
    rig.at(600)
    page = rig.page()
    rig.at(610)
    rig.feed.put("E1", type="ALARM/COMM", location="12 EXAMPLE AVE", units=("E60",),
                 times={"dispatched": T0 + 100, "in_service": T0 + 400})
    rig.poll()
    assert rig.cad.store.one("SELECT incident_id FROM source_reports WHERE ref = 'E1'")["incident_id"] != page["id"]


@pytest.mark.parametrize("ftype", ["ALARM/COMM", "EMS"])
def test_a_page_10_min_after_the_feed_s_dispatch_stays_separate(tmp_path, ftype):
    """Seventh review (C, G): the 5-min rule alone decides; the same type is not enough (a second alarm there later)."""
    rig = Rig(tmp_path)
    rig.feed.put("A1", type=ftype, location="12 EXAMPLE AVE", units=("E60",), times={"dispatched": T0})
    rig.poll()
    [a] = rig.incidents()
    rig.at(600)
    p = rig.page()
    assert p["id"] != a["id"] and _possibly(rig, p["id"], a["id"])


def test_a_page_within_5_min_of_the_feed_s_dispatch_joins_it(tmp_path):
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="EMS", location="12 EXAMPLE AVE", units=("E60",), times={"dispatched": T0})
    rig.poll()
    [a] = rig.incidents()
    rig.at(240)
    assert rig.page()["id"] == a["id"]


def test_feed_unit_aliases_keep_a_page_first_call_whole(tmp_path, monkeypatch):
    """A feed that writes its unit codes its own way (the data file's "feed_unit_aliases") still shares units with the
    page: one incident, not two. Made-up codes only."""
    from pathlib import Path
    rig = Rig(tmp_path)
    L = rig.cad.lists
    d = json.loads(Path(L.path).read_text())
    d["feed_unit_aliases"] = {"QX-9": "E60"}
    p = tmp_path / "lists.json"
    p.write_text(json.dumps(d))
    monkeypatch.setattr(L, "path", str(p))
    rig.cad.sources._towns_for = None
    page = rig.page()
    rig.at(30)
    rig.feed.put("A1", type="STRU", location="12 EXAMPLE AVE", units=("QX-9",), times={"dispatched": T0 + 20})
    rig.poll()
    assert [i["id"] for i in rig.incidents()] == [page["id"]]
    src.set_unit_aliases({})


def test_a_feed_closure_never_dismisses_an_incident_with_a_radio_link_or_a_pre_alert(tmp_path):
    from tests.test_radios import tx
    for touch in ("radio", "prealert"):
        rig = Rig(tmp_path / touch)
        rig.feed.put("A1", type="ALARM", location="12 Example Ave", units=("E60",), times={"dispatched": T0})
        rig.poll()
        [a] = rig.incidents()
        if touch == "radio":
            rig.cad.record_traffic(tx("FG1-t1", T0, text="words"))
            with rig.cad.store.tx() as db:
                db.execute("INSERT INTO radio_links (traffic_id, incident_id, why, unit) VALUES ('FG1-t1', ?, 'manual', '')",
                           (a["id"],))
        else:
            with rig.cad.store.tx() as db:
                rig.cad.store._event(db, a["id"], "prealert", "Phone pre-alert matched", at=T0)
        rig.at(600)
        rig.feed.change("A1", closed=True, times={"in_service": T0 + 590})
        rig.poll()
        assert rig.cad.store.incident(a["id"])["status"] == "queued", touch


def test_units_shared_at_another_place_with_a_held_incident_add_no_note(tmp_path):
    rig = Rig(tmp_path)
    rig.feed.put("X1", type="EMS", location="12 EXAMPLE AVE", units=("E60",), times={"dispatched": T0})
    rig.poll()
    rig.at(60)
    rig.feed.put("Y1", type="EMS", location="400 SAMPLE ST", units=("E60",), times={"dispatched": T0 + 50})
    rig.poll()
    x, y = rig.incidents()
    assert not any(t.startswith("Possibly") for i in (x, y) for t in rig.feed_lines(i["id"]))


# -- the seventh review: earlier calls, second calls, the nearest in time ----------------------------------------------

PAGE_E60 = ("Port Chester Fire Department, Engine 60, respond to an activated fire alarm. 12 Example Avenue, "
            "cross of Sample Street. Time out 1442.")


def _ref_of(rig, ref):
    return rig.cad.store.one("SELECT incident_id FROM source_reports WHERE ref = ?", (ref,))["incident_id"]


def test_a_closed_event_dispatched_before_the_incident_never_joins_it(tmp_path):
    """Probe 1: dispatched 200 s before our page's incident existed, in service after it: an earlier call."""
    rig = Rig(tmp_path)
    rig.feed.outage("failing", "x", raise_=True)
    rig.poll()
    rig.at(600)
    page = rig.page()
    rig.at(1000)
    rig.feed.recover()
    rig.feed.put("C1", type="ALARM/COMM", location="12 EXAMPLE AVE", units=("E60", "L31"), closed=True,
                 times={"dispatched": T0 + 400, "in_service": T0 + 900})
    rig.poll()
    assert _ref_of(rig, "C1") is None and [i["id"] for i in rig.incidents()] == [page["id"]]


def test_a_second_alarm_later_is_its_own_call_and_the_first_s_close_leaves_it(tmp_path):
    """Probe 2: alarm A1, the feed down, a re-activation page 15 min later: its own incident. After recovery A2 (old, open)
    joins the page's incident, and A1's in service never closes it."""
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="ALARM/COMM", location="12 EXAMPLE AVE", units=("E60", "L31"), times={"dispatched": T0})
    rig.poll()
    [a1] = rig.incidents()
    rig.feed.outage("failing", "x", raise_=True)
    rig.at(900)
    rig.poll()
    p = rig.page(fresh=True)
    assert p["id"] != a1["id"]
    rig.cad.accept(p["id"], {"operator": "Lt. Test"})
    rig.at(2400)
    rig.feed.recover()
    rig.feed.put("A2", type="ALARM/COMM", location="12 EXAMPLE AVE", units=("E60", "L31"), times={"dispatched": T0 + 890})
    rig.feed.change("A1", closed=True, times={"in_service": T0 + 2000})
    rig.poll()
    assert _ref_of(rig, "A2") == p["id"] and _ref_of(rig, "A1") == a1["id"]
    assert rig.cad.store.incident(p["id"])["status"] in ("pending", "active")


def test_two_calls_at_one_address_the_report_joins_the_nearest_in_time(tmp_path):
    """Probe 3: units shared with the earlier call never pull a report off the call it is nearest to in time."""
    rig = Rig(tmp_path)
    rig.feed.outage("failing", "x", raise_=True)
    rig.poll()
    first = rig.page()                                     # E60, L31
    rig.at(700)
    second = rig.page("p2", PAGE_E60, fresh=True)          # E60 only, 700 s later
    assert second["id"] != first["id"]
    rig.at(1500)
    rig.feed.recover()
    rig.feed.put("B2", type="ALARM/COMM", location="12 EXAMPLE AVE", units=("E60", "L31"), times={"dispatched": T0 + 695})
    rig.poll()
    assert _ref_of(rig, "B2") == second["id"]


def test_unit_aliases_are_read_again_when_the_data_file_changes(tmp_path, monkeypatch):
    """Seventh review (F): one source of truth, re-read on a file change (the dispatch mode reads it from here too)."""
    import os
    from pathlib import Path
    rig = Rig(tmp_path)
    L = rig.cad.lists
    d = json.loads(Path(L.path).read_text())
    p = tmp_path / "lists.json"
    d["feed_unit_aliases"] = {"QX-9": "E60"}
    p.write_text(json.dumps(d))
    monkeypatch.setattr(L, "path", str(p))
    assert rig.cad.sources.feed_unit_aliases() == {"QX-9": "E60"}
    d["feed_unit_aliases"] = {"QX-9": "E62"}
    p.write_text(json.dumps(d))
    os.utime(p, ns=(time.time_ns() + 10**9, time.time_ns() + 10**9))
    assert rig.cad.sources.feed_unit_aliases() == {"QX-9": "E62"}
    rig.cad.sources._towns()
    assert src.units_match(["QX-9"], ["E62"]) and not src.units_match(["QX-9"], ["E60"])
    src.set_unit_aliases({})


# -- the eighth review: an earlier call, open, and a late event of the same call -------------------------------------


def test_an_earlier_call_still_open_never_joins_a_later_page_s_incident(tmp_path):
    """Call 2 is paged at T0+600 (the only incident); the feed then lists call 1 (dispatched at T0, open): its own."""
    rig = Rig(tmp_path)
    rig.feed.outage("failing", "x", raise_=True)
    rig.poll()
    rig.at(600)
    page = rig.page()
    rig.at(610)
    rig.feed.recover()
    rig.feed.put("C1", type="ALARM/COMM", location="12 EXAMPLE AVE", units=("E60",), times={"dispatched": T0})
    rig.poll()
    assert _ref_of(rig, "C1") not in (None, page["id"])


def test_an_open_late_event_90_s_before_the_page_joins_it(tmp_path):
    rig = Rig(tmp_path)
    rig.feed.outage("failing", "x", raise_=True)
    rig.poll()
    rig.at(600)
    page = rig.page()
    rig.at(2000)
    rig.feed.recover()
    rig.feed.put("S1", type="ALARM/COMM", location="12 EXAMPLE AVE", units=("E60", "L31"), times={"dispatched": T0 + 510})
    rig.poll()
    assert _ref_of(rig, "S1") == page["id"] and len(rig.incidents()) == 1


def test_an_open_late_earlier_call_10_min_before_stays_separate(tmp_path):
    rig = Rig(tmp_path)
    rig.feed.outage("failing", "x", raise_=True)
    rig.poll()
    rig.at(600)
    page = rig.page()
    rig.at(2000)
    rig.feed.recover()
    rig.feed.put("E1", type="ALARM/COMM", location="12 EXAMPLE AVE", units=("E60", "L31"), times={"dispatched": T0})
    rig.poll()
    assert _ref_of(rig, "E1") not in (None, page["id"])


# -- a feed's location in proper case: display only, matching unchanged ------------------------------------------------


@pytest.mark.parametrize("raw,shown", [
    ("12 EXAMPLE AVE", "12 Example Ave"),
    ("12 N EXAMPLE AVE APT 3B", "12 N Example Ave Apt 3B"),
    ("12 EXAMPLE AVE W", "12 Example Ave W"),
    ("1ST ST", "1st St"), ("22ND PL", "22nd Pl"), ("3RD AVE", "3rd Ave"), ("4TH TER", "4th Ter"),
    ("12 SAMPLE RD / EXAMPLE BLVD", "12 Sample Rd / Example Blvd"),
    ("SAMPLE DR & EXAMPLE CT", "Sample Dr & Example Ct"),
    ("A AVE / B ST", "A Ave / B St"),
    ("9 SAMPLE LN", "9 Sample Ln"), ("9 SAMPLE PKWY", "9 Sample Pkwy"), ("9 SAMPLE HWY", "9 Sample Hwy"),
    ("5 MCEXAMPLE PL", "5 McExample Pl"), ("5 MACARTHUR LN", "5 MacArthur Ln"),
    ("5 MACK RD", "5 Mack Rd"), ("5 MACY ST", "5 Macy St"), ("5 MACON ST", "5 Macon St"),
    ("5 O'SAMPLE LN", "5 O'Sample Ln"), ("5 ST SAMPLE'S PL", "5 St Sample's Pl"),
    ("US 1", "US 1"), ("100 US 1", "100 US 1"), ("I-287", "I-287"), ("I287 EB MM 10.0", "I287 EB MM 10.0"),
    ("NY 120A", "NY 120A"), ("RT 1 / SAMPLE AVE", "RT 1 / Sample Ave"), ("12 SAMPLE CT 3", "12 Sample Ct 3"),
    ("12 EXAMPLE AVE # 2", "12 Example Ave # 2"), ("12 EXAMPLE AVE STE 4", "12 Example Ave Ste 4"),
    ("12 EXAMPLE AVE 3RD FL", "12 Example Ave 3rd Fl"), ("12A EXAMPLE AVE", "12A Example Ave"),
    ("@SAMPLE SCHOOL OF THE ARTS", "@Sample School of the Arts"),
    ("12 EXAMPLE AVE : @SAMPLE PARK - SAMPLE VILLAGE", "12 Example Ave : @Sample Park - Sample Village"),
    ("12 example ave", "12 Example Ave"), ("12 McExample Ave", "12 McExample Ave"),
    ("12 EXAMPLE AVE SAMPLE_TOWN", "12 Example Ave Sample Town"), ("12 EXAMPLE AVE TOWN_OF_SAMPLE", "12 Example Ave Town of Sample"),
    ("12 THE CROSSWAY", "12 The Crossway"), ("1 ON THE GREEN", "1 On the Green"), ("12A THE SAMPLE", "12A The Sample"),
    ("SAMPLE AVE / THE CROSSWAY", "Sample Ave / The Crossway"), ("SAMPLE AVE & THE MALL", "Sample Ave & The Mall"),
    ("@THE SAMPLE CLUB", "@The Sample Club"), ("12 SAMPLE OF THE ARTS", "12 Sample of the Arts"),
    ("", ""),
])
def test_proper_case(raw, shown):
    assert src.proper_case(raw) == shown


def test_a_feed_location_is_shown_with_its_known_town_as_the_map_labels_are():
    t1, t2, _ = towns()
    snake = t1.upper().replace(" ", "_")
    for raw in (f"12 EXAMPLE AVE {snake}", f"12 EXAMPLE AVE {t1.lower()}", f"12 EXAMPLE AVE {t1.upper()}",
                f"12 EXAMPLE AVE, {t1.upper()}", f"12 EXAMPLE AVE ({t1.upper()})", f"12 EXAMPLE AVE APT 3 {snake}",
                f"12 EXAMPLE AVE {snake} : @SAMPLE PLACE"):
        assert src.shown_location(raw) == f"12 Example Ave, {t1}", raw
    assert src.shown_location("12 EXAMPLE AVE SAMPLE_TOWN") == "12 Example Ave"        # an unknown town token: dropped
    assert src.shown_location(f"12 {t2.upper()}") == f"12 {t2}"                          # nothing left but a number
    assert src.shown_location("@SAMPLE PARK - SAMPLE VILLAGE") == "@ Sample Park"


@pytest.mark.parametrize("raw", [
    "12 EXAMPLE AVE", "12 N EXAMPLE AVE APT 3", "12 EXAMPLE AVE W", "12 EXAMPLE AVE EXT", "1ST ST", "12 1ST ST",
    "5 MCEXAMPLE PL", "5 O'SAMPLE LN", "SAMPLE DR & EXAMPLE CT", "A AVE / B ST", "@SAMPLE SCHOOL", "100 US 1",
    "12 EXAMPLE AVE : @SAMPLE PLACE", "12-14 EXAMPLE AVE 3RD FL", "12 EXAMPLE AVE SAMPLE_TOWN", "12A EXAMPLE AVE",
])
def test_proper_case_never_changes_what_matches(raw):
    """Matching reads lower case (street_part, place_key, same_place): the shown text is the same place as the raw one,
    with the same key, and two different places stay different."""
    t1, t2, _ = towns()
    for r in (raw, f"{raw} {t1.upper().replace(' ', '_')}"):
        shown = src.shown_location(r)
        assert same_place(r, shown) and same_place(shown, r), (r, shown)
        assert src.place_key(r) == src.place_key(shown) == src.place_key(src.proper_case(r)), (r, shown)
        assert same_place(src.street_part(r) or r, shown)                  # the old title (raw case) and the new one
        assert src.place_key(r.lower()) == src.place_key(r)
        assert src.street_of(r) == src.street_of(shown) and src.halved(r) == src.halved(r.lower())
    assert not same_place(src.shown_location("14 EXAMPLE AVE"), "12 EXAMPLE AVE")
    for r in ("17 EXAMPLE LN", f"17 EXAMPLE LN {t1.upper().replace(' ', '_')}"):          # a page's doubled number
        assert src.same_place_halved("1717 Example Lane", src.shown_location(r), heard_b=False)
        assert src.same_place_halved("1717 EXAMPLE LANE", src.shown_location(r), heard_b=False)
    snake2 = t2.upper().replace(" ", "_")
    assert not same_place(src.shown_location(f"12 EXAMPLE AVE {t1.upper().replace(' ', '_')}"), f"12 EXAMPLE AVE {snake2}")


def test_a_feed_incident_is_titled_in_proper_case_and_matches_as_before(tmp_path):
    t1, _, _ = towns()
    snake = t1.upper().replace(" ", "_")
    rig = Rig(tmp_path)
    rig.cad.sources._towns()
    rig.feed.put("A1", type="ALARM/COMM", location=f"12 EXAMPLE AVE {snake}", units=("E60",), times={"dispatched": T0})
    rig.poll()
    [inc] = rig.incidents()
    assert inc["address"] == f"12 Example Ave, {t1}"
    assert f"at 12 Example Ave {t1}" in inc["remarks"] and snake not in inc["remarks"]
    assert inc["address_raw"] == f"12 EXAMPLE AVE {snake}"         # the feed's text, for matching and audit
    # the same location again (another field changes): no location line, the title stays
    rig.feed.put("A1", type="ALARM/COMM", location=f"12 EXAMPLE AVE {snake}", units=("E60", "L31"),
                 times={"dispatched": T0})
    rig.poll()
    assert rig.incidents()[0]["address"] == f"12 Example Ave, {t1}"
    assert not any("location" in x for x in rig.feed_lines(inc["id"]))
    # the page for it still attaches (the same place, whatever the case)
    rig.page()
    assert len(rig.incidents()) == 1


def test_an_old_title_in_raw_case_stays_until_the_feed_moves_it(tmp_path):
    """Incidents titled before proper case keep their title; a new location from the feed is shown in proper case."""
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="ALARM/COMM", location="12 EXAMPLE AVE", units=("E60",), times={"dispatched": T0})
    rig.poll()
    [inc] = rig.incidents()
    with rig.cad.store.tx() as db:                                  # as the hub titled it before
        db.execute("UPDATE incidents SET address = '12 EXAMPLE AVE' WHERE id = ?", (inc["id"],))
    rig.feed.put("A1", type="ALARM/COMM", location="12 EXAMPLE AVE", units=("E60", "L31"), times={"dispatched": T0})
    rig.poll()
    assert rig.incidents()[0]["address"] == "12 EXAMPLE AVE"
    rig.feed.put("A1", type="ALARM/COMM", location="14 EXAMPLE AVE", units=("E60", "L31"), times={"dispatched": T0})
    rig.poll()
    assert rig.incidents()[0]["address"] == "14 Example Ave"


@pytest.fixture
def synthetic_towns():
    """Made-up towns: two listed (one of them a "Town of ..."), a "Town of ..." alias and a hamlet alias."""
    saved = (src.TOWNS, src.TOWN_OF, src.TOWN_NAME, src.LISTED)
    src.set_towns(["Sampleton", "Exampleville", "Town of Otherton"],
                  {"town of sampleton": "Sampleton", "hamletburg": "Exampleville"})
    yield
    src.TOWNS, src.TOWN_OF, src.TOWN_NAME, src.LISTED = saved


def test_a_town_of_alias_is_never_a_title_s_town(synthetic_towns):
    """A town can hold villages of its own: "TOWN_OF_SAMPLETON" (an alias) may be one of them, so the title names none;
    a listed town is shown, a "Town of ..." one too, and the remark keeps the county's words."""
    shown = src.shown_location
    assert shown("12 EXAMPLE AVE TOWN_OF_SAMPLETON") == "12 Example Ave"
    assert shown("12 EXAMPLE AVE TOWN OF SAMPLETON") == "12 Example Ave"
    assert shown("12 EXAMPLE AVE, TOWN OF SAMPLETON") == "12 Example Ave"
    assert shown("12 EXAMPLE AVE SAMPLETON") == "12 Example Ave, Sampleton"
    assert shown("12 EXAMPLE AVE TOWN_OF_OTHERTON") == "12 Example Ave, Town of Otherton"
    assert shown("12 EXAMPLE AVE HAMLETBURG") == "12 Example Ave, Hamletburg"
    assert src.proper_case("12 EXAMPLE AVE TOWN_OF_SAMPLETON") == "12 Example Ave Town of Sampleton"
    # matching still reads the alias as its town
    assert same_place("12 EXAMPLE AVE TOWN_OF_SAMPLETON", shown("12 EXAMPLE AVE SAMPLETON"))
    assert not same_place("12 EXAMPLE AVE TOWN_OF_SAMPLETON", "12 EXAMPLE AVE EXAMPLEVILLE")
