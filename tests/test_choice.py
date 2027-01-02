"""Which station a channel is taken from, and what becomes of the other's events (sizeup/cloud/choice.py, #1071 step 3).
Every name and number is invented; the events have the shape the station sends. The runs over everything at once are
tests/choice_sim.py's."""

from __future__ import annotations

import json
import random
import signal
import sqlite3
from collections import Counter

import pytest

from sizeup.cloud import choice as mod
from sizeup.cloud.choice import APPLY, AUTO, DROP, JOIN, KEEP, Choice, unit_of
from sizeup.cloud.hubstore import MonitorDb
from sizeup.fence import FencedWrite
from tests import choice_sim as sim

T0 = 1_800_000_000.0
A, B, C = "st-a", "st-b", "st-c"
FG, PAGE, P25 = "fm:Test 1", "fm:Test Page", "p25:westchester"
OK = {"assigned": True, "working": True, "why": ""}
TONES = [{"kind": "pair", "a_hz": 707.0, "b_hz": 1034.0, "names": ["Dept 1"], "start": 0.0, "end": 4.0}]


def up(**jobs) -> dict:
    return {"connected": True, "reported": True, "jobs": {FG: OK, PAGE: OK, P25: OK, **{k.replace("_", ":"): v for k, v in jobs.items()}}}


UNHEARD = {"connected": False, "reported": True, "jobs": None}
BROKEN = {"connected": True, "reported": True, "jobs": {u: {"assigned": True, "working": False, "why": "no audio"} for u in (FG, PAGE, P25)}}
UNSAID = {"connected": True, "reported": True, "jobs": None}


class Rig:
    def __init__(self, best=None, units=(FG, PAGE, P25), station=AUTO, err=0.05, **kw):
        self.now, self.best, self.lines, self.n, self.err = T0, best or {}, [], 0, err
        self.db = MonitorDb(":memory:")
        self.c = self.make()
        self.views = {A: up(), B: up()}
        self.c.step(self.views, self.now)
        for u in units:
            self.c.set(u, station, **({"order": (A, B)} if station == AUTO else {}), **kw)
        self.tick(30)

    def make(self) -> Choice:
        self.c = Choice(self.db, lambda: A, lambda k: self.best.get(k, {"best": None, "why": ""}), lambda s: self.err,
                        self.lines.append, lambda: self.now)
        return self.c

    def tick(self, secs: float, every: float = 1.0) -> list:
        """Time passes: step() and due() each second; what due() gave is applied."""
        out, end = [], self.now + secs
        while self.now < end:
            self.now = min(end, self.now + every)
            self.c.step(self.views, self.now)
            for d in self.c.due(self.now):
                out.append(d)
                self.c.done(d)
        return out

    def send(self, station: str, kind: str, d: dict, at: float | None = None, audio=None, ok=True):
        got = self.c.decide(station, kind, d, d.get("start") if at is None else at, self.now, audio)
        if got.act == APPLY:
            self.c.done(got, ok)
        return got

    def page(self, station, start, secs=20.0, cid="", tones=TONES, q=20.0, **kw):
        self.n += 1
        d = {"id": cid or f"{station[-1]}{self.n}", "label": "Test Page", "start": start, "end": start + secs, "status": "pending",
             "tones": tones, "q": {"q20": q, "q50": q}}
        return self.send(station, "page", d, **kw)

    def fm(self, station, start, secs=3.0, cid="", kind="traffic", audio=None, **more):
        self.n += 1
        d = {"id": cid or f"{station[-1]}{self.n}", "source": "Test 1", "start": start, "end": start + secs, "radio_id": "",
             "talkgroup": None, "text": "ten four", "status": "done", "q": {"q20": 20.0, "q50": 20.0}, **more}
        return self.send(station, kind, d, audio=audio)

    def p25(self, station, start, secs=3.0, tg=9001, **more):
        return self.fm(station, start, secs, source="TG", talkgroup=tg, **more)


@pytest.fixture
def rig():
    return Rig()


# -- nothing chosen, or one station --------------------------------------------------------------------------------------------

def test_nothing_set_is_the_primary_as_it_came_and_costs_nothing():
    c = Choice(db := MonitorDb(":memory:"), lambda: A)
    for kind in ("page", "traffic", "alarm", "page_text", "retext", "rerun", "heard", "activity", "source_event", "new one"):
        d = {"id": "x"}
        got = c.decide(A, kind, d, None, T0, b"wav")
        assert got.act == APPLY and got.data is d and got.audio == b"wav" and not got.to
        c.done(got)
        assert c.decide(B, kind, d, None, T0).act == DROP
    assert c.step({A: up(), B: UNHEARD}, T0) == [] and list(c.due(T0)) == []
    assert db.db.execute("SELECT count(*) FROM sqlite_master WHERE name = ?", (mod.TABLE,)).fetchone() == (0,)
    assert db.get(mod.KEY) == ""


def test_with_one_station_a_choice_changes_and_writes_nothing():
    r = Rig(units=(FG, PAGE), station=A)
    r.views = {A: up()}
    r.c.step(r.views, r.now)
    n = r.db.db.total_changes
    for i in range(20):
        r.now += 30
        d = {"id": f"a{i}", "source": "Test 1", "start": r.now, "end": r.now + 2}
        got = r.send(A, "traffic", d)
        assert got.act == APPLY and got.data is d
    assert r.db.db.total_changes == n and not r.c._recs


def test_units():
    assert unit_of("page", {"label": "Test Page"}) == PAGE
    assert unit_of("traffic", {"source": "Test 1"}) == FG
    assert unit_of("traffic", {"source": "Tower", "mhz": 120.0}) == "airband:Tower"
    assert unit_of("alarm", {"source": "TG", "talkgroup": 9001}) == unit_of("activity", {"source": P25 + ":9002"}) == P25
    assert unit_of("heard", {"system": "p25", "channel": "TG"}) == P25
    assert unit_of("heard", {"system": "mdc", "channel": "Test 1"}) == FG
    assert unit_of("source_event", {}) is None and unit_of("page", {}) is None
    for bad in ("fm", "p25:westchester:9001", "x:y", ""):
        with pytest.raises(ValueError):
            Rig(units=()).c.set(bad, A)


# -- who carries it --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("a, secs", [(UNHEARD, 1), (BROKEN, 1), (up(fm_Test_1=None), None), (UNSAID, 16)])
def test_down_moves_at_once_and_back_after_ten_minutes(rig, a, secs):
    if secs is None:
        a = {**up(), "jobs": {PAGE: OK, P25: OK}}               # (it doesn't receive it any more)
        secs = 1
    rig.views = {A: a, B: up()}
    rig.tick(secs)
    assert rig.c.carrier(FG) == B
    at = rig.now
    assert rig.c.carrier(FG, at - 20) == A                      # (the timeline)
    rig.tick(300)
    rig.views = {A: up(), B: up()}
    rig.tick(595)
    assert rig.c.carrier(FG) == B
    rig.tick(10)
    assert rig.c.carrier(FG) == A
    moves = next(x for x in rig.c.table() if x["unit"] == FG)["moves"]
    assert [(m["from"], m["to"], m["by"]) for m in moves] == [(B, A, "back"), (A, B, "down")] and all(m["why"] for m in moves)


@pytest.mark.parametrize("b", [UNHEARD, BROKEN, UNSAID])
def test_never_to_one_not_known_to_work(rig, b):
    rig.views = {A: UNHEARD, B: b}
    rig.tick(120)
    assert rig.c.carrier(FG) == A
    rig.views = {A: UNHEARD, B: up()}
    rig.tick(1)
    assert rig.c.carrier(FG) == B


def test_repeated_failures_hold_it_longer(rig):
    for hold in (600, 1800, 3600):
        rig.views = {A: BROKEN, B: up()}
        rig.tick(20)
        rig.views = {A: up(), B: up()}
        rig.tick(hold - 10, every=5)
        assert rig.c.carrier(FG) == B
        rig.tick(20, every=5)
        assert rig.c.carrier(FG) == A


def test_a_hub_just_started_waits_for_the_first_reports(rig):
    c = rig.make()
    c.step({A: dict(UNHEARD, reported=False), B: up()}, rig.now)
    assert c.carrier(FG) == A
    c.step({A: dict(UNHEARD, reported=False), B: up()}, rig.now + 21)
    assert c.carrier(FG) == B


def test_a_pin_moves_only_when_it_may():
    fixed, free = Rig(station=A, failover=False), Rig(station=A)
    for r in (fixed, free):
        r.views = {A: UNHEARD, B: up()}
        r.tick(30)
    assert fixed.c.carrier(FG) == A and free.c.carrier(FG) == B
    assert fixed.fm(B, fixed.now - 3).act == DROP               # (its traffic no, but a page or a button only B heard: always)
    assert fixed.page(B, fixed.now - 25).act == APPLY
    assert fixed.fm(B, fixed.now - 3, kind="alarm", emergency=True, radio_id="1").act == APPLY


def test_the_admin_moves_it_now_or_as_soon_as_it_works(rig):
    rig.c.set(FG, B)
    assert rig.c.carrier(FG) == B
    rig.views = {A: BROKEN, B: up()}
    rig.tick(2)
    rig.c.set(FG, A)
    assert rig.c.carrier(FG) == B
    rig.views = {A: up(), B: up()}
    rig.tick(1)
    assert rig.c.carrier(FG) == A
    rig.c.set(FG, B)
    rig.c.unset(FG)
    assert rig.c.carrier(FG) == A
    assert rig.fm(B, rig.now).act == DROP and rig.fm(A, rig.now + 8).act == APPLY


def test_a_deleted_station_carries_nothing():
    r = Rig(station=B, failover=False)
    assert r.c.carrier(FG) == B
    r.views = {A: up()}
    r.tick(1)
    assert r.c.carrier(FG) == A


def test_reception_moves_it_when_the_comparison_says_so():
    r = Rig(best={FG: {"best": B, "why": "6 dB ahead", B: {"n": 40}}})
    r.tick(500)
    assert r.c.carrier(FG) == A
    r.tick(200)
    assert r.c.carrier(FG) == B and r.c.carrier(PAGE) == A
    r.best = {}                                                 # can't tell any more: left as it is
    r.tick(5000, every=10)
    assert r.c.carrier(FG) == B


def test_a_trunked_system_moves_as_a_whole():
    r = Rig(best={f"{P25}:9001": {"best": B, "why": "", B: {"n": 30}}, f"{P25}:9002": {"best": A, "why": "", A: {"n": 20}}})
    for tg in (9001, 9002):
        r.p25(A, r.now, tg=tg)
    r.tick(900)
    assert r.c.carrier(P25) == A                                # (60 %)
    r.best[f"{P25}:9001"][B]["n"] = 50
    r.tick(900)
    assert r.c.carrier(P25) == B
    d = r.p25(B, r.now, tg=9003)
    assert d.act == APPLY and d.unit == P25


# -- pages and emergencies -------------------------------------------------------------------------------------------------------

def test_the_same_page_from_both_the_carriers_five_seconds_late(rig):
    """One alert, one page, and the better copy is the one kept."""
    t = rig.now
    rig.now = t + 25.2
    first = rig.page(B, t + 0.1, cid="b1", q=12.0, audio=b"weak")
    assert first.act == KEEP
    got = rig.tick(5)
    assert [(d.act, d.data["id"], d.station, d.filled, d.late) for d in got] == [(APPLY, "b1", B, True, False)]
    assert rig.now - (t + 20) < 11
    assert rig.send(B, "page_text", {"id": "b1", "status": "done", "raw": "words"}).act == APPLY
    second = rig.page(A, t, cid="a1", q=20.0, audio=b"good")
    assert (second.act, second.to, second.better, second.audio) == (JOIN, "b1", True, b"good")
    rig.c.done(second)                                          # (the hub took its sound)
    text = rig.send(A, "page_text", {"id": "a1", "status": "done", "raw": "words"})
    assert text.act == JOIN and text.to == "b1"
    assert rig.tick(400) == []


def test_the_carriers_first_then_the_others(rig):
    t = rig.now
    rig.now = t + 25
    assert rig.page(A, t, cid="a1").act == APPLY
    got = rig.page(B, t + 0.2, cid="b1", audio=b"x")
    assert (got.act, got.to, got.better) == (JOIN, "a1", True)  # (the carrier's came without its sound)
    # the first words there are go on the page, whoever's
    got = rig.send(B, "page_text", {"id": "b1", "status": "done", "raw": "words"})
    assert (got.act, got.data["id"]) == (APPLY, "a1")
    assert rig.tick(60) == []


def test_a_page_while_the_carrier_is_down_waits_for_nothing(rig):
    rig.views = {A: UNHEARD, B: UNSAID}
    rig.tick(2)
    assert rig.c.carrier(PAGE) == A
    assert rig.page(B, rig.now - 21).act == APPLY


def test_a_pages_text_follows_it_while_it_waits(rig):
    t = rig.now
    rig.now = t + 25
    assert rig.page(B, t, cid="b1").act == KEEP
    assert rig.send(B, "page_text", {"id": "b1", "status": "done", "raw": "words"}).act == KEEP
    assert [(d.kind, d.data["id"]) for d in rig.tick(5)] == [("page", "b1"), ("page_text", "b1")]


def test_two_pages_in_a_row_that_one_station_took_for_one(rig):
    """The carrier sends the first alone and goes: the second is only in the other's event. It alerts, and says so."""
    t, more = rig.now, [*TONES, {"kind": "pair", "a_hz": 810.0, "b_hz": 1200.0, "names": ["Dept 2"], "start": 21.0, "end": 25.0}]
    rig.now = t + 25
    assert rig.page(A, t, cid="a1").act == APPLY
    rig.now = t + 46
    assert rig.page(B, t, 41.0, cid="b1", tones=more).act == KEEP
    got = rig.tick(6)
    assert [(d.data["id"], d.maybe) for d in got] == [("b1", "a1")]


def test_in_doubt_a_page_alerts_and_traffic_does_not(rig):
    t = rig.now
    rig.now = t + 30
    other = [dict(TONES[0], a_hz=900.0, b_hz=1500.0)]
    assert rig.page(A, t, cid="a1").act == APPLY
    got = rig.page(B, t, cid="b1", tones=other)
    assert (got.act, got.data["id"], got.maybe) == (APPLY, "b1", "a1")
    rig.views = {A: BROKEN, B: up()}
    rig.fm(A, t + 20, 4, cid="a2", radio_id="1")
    rig.tick(1)
    got = rig.fm(B, t + 20, 4, cid="b2", radio_id="2")          # (they disagree on who talked)
    assert (got.act, got.to) == (JOIN, "a2")


def test_a_button_only_the_other_heard_goes_on_the_carriers_transmission(rig):
    t = rig.now
    rig.now = t + 4
    assert rig.fm(A, t, cid="a1").act == APPLY
    got = rig.fm(B, t, cid="b1", kind="alarm", emergency=True, radio_id="7")
    if got.act == KEEP:
        got = rig.tick(3)[0]
    assert (got.act, got.kind, got.data["id"]) == (APPLY, "alarm", "a1")
    assert rig.fm(B, t, cid="b1", emergency=True, radio_id="7").act == JOIN
    # and with no alarm event of its own (it couldn't be applied, say) the transmission still raises it
    rig.now = t + 104
    assert rig.fm(A, t + 100, cid="a2").act == APPLY
    got = rig.fm(B, t + 100, cid="b2", emergency=True, radio_id="7")
    got = rig.tick(3)[0] if got.act == KEEP else got
    assert (got.kind, got.data["id"]) == ("alarm", "a2")


def test_an_alarm_at_the_key_up_then_the_carriers_transmission(rig):
    """The other's alarm is out; the carrier's transmission goes under it, so the app knows it is that one's."""
    t = rig.now
    rig.now = t + 1
    assert rig.fm(B, t, 0.0, cid="b-live", kind="alarm", emergency=True, radio_id="7").act == KEEP
    assert [d.data["id"] for d in rig.tick(3)] == ["b-live"]
    rig.now = t + 9
    assert rig.fm(A, t, 0.5, cid="a-live", kind="alarm", emergency=True, radio_id="7").act == JOIN
    got = rig.fm(A, t, 6, cid="a1", emergency=True, radio_id="7", alarm_key="a-live")
    assert (got.act, got.data["id"], got.data["alarm_key"]) == (APPLY, "b-live", "b-live")
    got = rig.send(A, "retext", {"id": "a1", "text": "x"})
    assert (got.act, got.data["id"]) == (APPLY, "b-live")
    assert rig.fm(B, t, 6, cid="b1", emergency=True, radio_id="7", alarm_key="b-live").act == JOIN


def test_two_radios_buttons_are_two_alarms(rig):
    t = rig.now
    rig.now = t + 8
    assert rig.fm(A, t, kind="alarm", emergency=True, radio_id="7").act == APPLY
    assert rig.fm(B, t + 0.2, cid="b1", kind="alarm", emergency=True, radio_id="8").act == APPLY


# -- gaps and backlogs -------------------------------------------------------------------------------------------------------------

def test_a_gap_is_filled_in_order_and_once(rig):
    t = rig.now
    for i in range(3):
        rig.tick(20)
        assert rig.fm(A, t + 20 * i, cid=f"a{i}").act == APPLY
        assert rig.fm(B, t + 20 * i + 0.1, cid=f"b{i}").act == JOIN
    for i in range(3, 7):                                       # its receiver is dead, its jobs don't say so yet
        rig.tick(20)
        assert rig.fm(B, t + 20 * i + 0.1, cid=f"b{i}").act == KEEP
    rig.views = {A: BROKEN, B: up()}
    got = rig.tick(1)
    # (a dead receiver shows within SILENT_S: what was before that and the carrier's word stays its word)
    assert [d.data["id"] for d in got] == [d.data["id"] for d in sorted(got, key=lambda d: d.heard)]
    assert got and got[-1].data["id"] == "b6" and all(d.filled and not d.late and d.why for d in got)
    assert rig.fm(B, rig.now).act == APPLY


def test_a_silent_recorder_loses_nothing_it_hid(rig):
    """Two minutes until a dead P25 recorder shows: all of it is there at the move."""
    t = rig.now
    rig.tick(4)
    rig.p25(A, t, cid="a0")
    for i in range(1, 12):
        rig.tick(10)
        assert rig.p25(B, t + 10 * i, cid=f"b{i}", tg=9001 + i % 3).act == KEEP
    rig.views = {A: BROKEN, B: up()}
    assert [d.data["id"] for d in rig.tick(1)] == [f"b{i}" for i in range(1, 12)]


def test_a_backlog_doubles_nothing_and_loses_nothing(rig):
    t = rig.now
    rig.views = {A: UNHEARD, B: up()}
    rig.tick(600, every=5)
    rig.now = t + 600
    for i in range(5):
        assert rig.fm(B, t + 100 + 40 * i, cid=f"b{i}").act == APPLY
    rig.page(B, t + 400, cid="bp")
    rig.views = {A: up(), B: up()}
    rig.tick(3)
    for i in range(5):
        assert rig.fm(A, t + 100 + 40 * i, cid=f"a{i}").act == JOIN
    only = rig.fm(A, t + 320, cid="a9")
    assert (only.act, only.filled, only.late, only.data["late"]) == (APPLY, True, True, True)
    assert rig.page(A, t + 400, cid="ap").act == JOIN
    page = rig.page(A, t + 450, cid="aq")
    assert (page.act, page.late, page.heard) == (APPLY, True, t + 450)
    rig.tick(10)
    assert rig.fm(A, rig.now).act == KEEP                       # (back: the standby now)


def test_a_standbys_backlog_is_no_news(rig):
    """It was cut off while the carrier worked: what only it heard is what a standby hears."""
    t = rig.now
    rig.views = {A: up(), B: UNHEARD}
    rig.tick(400, every=5)
    rig.views = {A: up(), B: up()}
    assert rig.fm(B, t + 50, cid="b1").act == KEEP
    assert rig.tick(310) == [] and not rig.c._kept
    assert rig.send(B, "retext", {"id": "b1", "text": "x", "fill": True}, rig.now).act == DROP


def test_an_event_goes_by_when_it_was_said_not_by_when_it_came(rig):
    t = rig.now
    rig.tick(200)
    rig.c.set(FG, B)
    assert rig.fm(A, t + 50).act == APPLY                       # A's then
    rig.tick(100)
    assert rig.fm(A, rig.now - 20).act == KEEP and rig.fm(B, rig.now - 50).act == APPLY


def test_the_seam_of_a_move(rig):
    """Two clocks put it on two sides of the move: each says the other carried it then."""
    rig.tick(100)
    rig.c.set(FG, B)
    t = rig.now
    rig.tick(4)
    assert rig.fm(B, t - 0.1, cid="b1").act == APPLY
    assert rig.fm(A, t + 0.1, cid="a1").act == JOIN


def test_from_before_it_was_chosen_is_not_applied():
    r = Rig(units=())
    t = r.now
    r.tick(100)
    r.c.set(PAGE, AUTO, (A, B))
    assert r.page(B, t).act == DROP and r.page(A, t).act == APPLY


def test_a_transmission_cut_in_two_by_one_station(rig):
    t = rig.now
    rig.now = t + 12
    assert rig.fm(A, t, 10, cid="a1").act == APPLY
    assert rig.fm(B, t, 4, cid="b1").to == rig.fm(B, t + 4.3, 5.6, cid="b2").to == "a1"
    # the other way round, while the one that cut it goes down
    rig.now = t + 42
    assert rig.fm(A, t + 30, 2, cid="a2").act == APPLY
    rig.views = {A: BROKEN, B: up()}
    rig.tick(1)
    got = rig.fm(B, t + 30, 10, cid="b3")
    assert (got.act, got.maybe) == (APPLY, "a2")                # (most of it is new)


def test_a_text_the_applied_ones_station_never_sends(rig):
    t = rig.now
    rig.now = t + 4
    rig.fm(A, t, cid="a1", transcript_pending="station", text="", status="pending")
    rig.fm(B, t, cid="b1", transcript_pending="station", text="", status="pending")
    assert rig.send(B, "retext", {"id": "b1", "text": "x", "status": "done", "fill": True}).act == KEEP
    assert rig.tick(20) == []
    got = rig.tick(40)
    assert [(d.kind, d.station, d.data["id"]) for d in got] == [("retext", B, "a1")]
    assert rig.send(A, "retext", {"id": "a1", "text": "y", "status": "done", "fill": True}).act == APPLY     # (the app keeps one)


def test_radio_ids_and_activity_come_from_the_carrier(rig):
    d = {"system": "p25", "radio_id": "1001", "alias": "", "channel": "TG"}
    assert rig.send(A, "heard", d, rig.now).act == APPLY
    assert rig.send(B, "heard", d, rig.now + 1).act == DROP
    minute = {"source": P25 + ":9009", "minute": int(rig.now // 60), "calls": 2, "radios": []}
    assert rig.send(B, "activity", minute, rig.now).act == KEEP
    rig.views = {A: UNHEARD, B: up()}
    assert [d.kind for d in rig.tick(1)] == ["activity"]
    assert rig.send(A, "activity", minute, rig.now - 1).act == APPLY


def test_events_without_a_usable_time(rig):
    bad = {"id": "x", "source": "Test 1"}
    assert rig.c.decide(A, "traffic", bad, None, rig.now).act == APPLY
    assert rig.c.decide(B, "traffic", bad, None, rig.now).act == DROP
    got = rig.c.decide(B, "page", {"id": "p", "label": "Test Page", "start": None}, None, rig.now)
    assert (got.act, got.maybe) == (APPLY, "?")
    for d in ({}, {"id": ["x"]}, {"id": 5, "label": 3, "start": "x"}):
        for kind in ("page", "traffic", "alarm", "page_text", "retext", "heard", "activity"):
            assert rig.c.decide(A, kind, d, None, rig.now).act == APPLY        # (the app says what is wrong with it, as ever)
            assert rig.c.decide(B, kind, d, None, rig.now).act in (DROP, KEEP)


# -- what a takeover needs ---------------------------------------------------------------------------------------------------------

def test_a_takeover_in_the_middle(rig):
    t = rig.now
    rig.now = t + 25
    rig.page(A, t, cid="a1")
    rig.tick(60)
    assert rig.page(B, rig.now - 21, cid="b9").act == KEEP
    c = rig.make()
    c.step(rig.views, rig.now)
    assert rig.page(B, t, cid="b1").act == JOIN                 # what was applied is known
    assert [d.data["id"] for d in rig.tick(6)] == ["b9"]        # a page that waited is not lost
    assert rig.make() and rig.tick(6) == []
    assert rig.send(A, "page_text", {"id": "a1", "raw": "x"}).act == APPLY
    assert c.carrier(PAGE) == A


def test_a_takeover_keeps_who_carried_it_when(rig):
    t = rig.now
    rig.views = {A: UNHEARD, B: up()}
    rig.tick(300)
    rig.make()
    rig.c.step(rig.views, rig.now)
    assert (rig.c.carrier(FG, t - 1), rig.c.carrier(FG)) == (A, B)
    assert rig.fm(A, t + 150).act == APPLY and rig.fm(A, t - 5).act == APPLY


def test_a_hub_that_dies_before_done_alerts_twice_rather_than_never(rig):
    t = rig.now
    rig.now = t + 25
    rig.page(B, t, cid="b1")
    d = next(iter(rig.c.due(t + 27.5)))
    assert d.act == APPLY                                       # applied, and the hub is gone before done()
    rig.make()
    assert [x.data["id"] for x in rig.tick(3)] == ["b1"]        # the same id: the app knows it if it was written


def test_a_hub_that_may_not_write_moves_and_acks_nothing(rig):
    rig.db.may_write = lambda: False
    rig.views = {A: UNHEARD, B: up()}
    assert rig.c.step(rig.views, rig.now) == [] and rig.c.carrier(FG) == A
    with pytest.raises(FencedWrite):
        rig.page(B, rig.now - 20)
        rig.page(B, rig.now - 5)
    rig.db.may_write = lambda: True
    assert len(rig.c.step(rig.views, rig.now)) == 3


def test_what_could_not_be_applied_is_not_applied(rig):
    t = rig.now
    rig.now = t + 25
    assert rig.page(B, t, cid="b1").act == KEEP
    assert rig.page(A, t, cid="a1", ok=False).act == APPLY
    d = next(d for _ in range(9) for d in rig.c.due(rig.now + 3))
    assert d.data["id"] == "b1"
    rig.c.done(d, False, rig.now + 3)
    assert not list(rig.c.due(rig.now + 4))
    assert [d.data["id"] for d in rig.c.due(rig.now + 9)] == ["b1"]      # tried again


def test_what_is_kept_is_bounded(rig, monkeypatch):
    monkeypatch.setattr(mod, "KEEP_BYTES", 10_000)
    monkeypatch.setattr(mod, "KEEP_N", 20)
    rig.page(B, rig.now, cid="p")
    for i in range(50):
        rig.fm(B, rig.now + 5 * i, cid=f"b{i}", audio=b"x" * 1000)
    assert rig.c._n == 20 and rig.c._bytes <= 10_000 and rig.c.dropped == 31
    assert [e.cid for e in rig.c._kept[PAGE]] == ["p"]                   # never the page
    rig.tick(400, every=20)
    assert rig.c._n == rig.c._bytes == 0


def test_old_rows_go(rig):
    rig.fm(A, rig.now - 5, cid="a1")
    rig.page(A, rig.now - 25, cid="ap")
    rig.now += 25 * 3600
    rig.c.step(rig.views, rig.now)
    assert list(rig.c._recs) == ["ap"]
    assert rig.db.db.execute(f"SELECT id FROM {mod.TABLE}").fetchall() == [("ap",)]
    rig.now += 8 * 86400
    rig.c.step(rig.views, rig.now)
    assert not rig.c._recs and not rig.c._ids and not any(rig.c._at.values())


# -- the review of #1750 ------------------------------------------------------------------------------------------------------------

def alarm(r, station, start, who, cid, secs=3.0, **more):
    return r.fm(station, start, secs, cid=cid, kind="alarm", emergency=True, radio_id=who, **more)


def ids(got, kind="alarm"):
    return [d.data["id"] for d in got if d.act == APPLY and d.kind == kind]


def test_two_radios_press_at_once_and_each_station_gets_one(rig):
    t = rig.now
    rig.now = t + 3.2
    assert alarm(rig, A, t, "7", "a1").act == APPLY
    assert rig.fm(A, t, cid="a1", emergency=True, radio_id="7").act == APPLY
    rig.now = t + 3.3
    got = [alarm(rig, B, t + 0.1, "8", "b1")]
    rig.now = t + 4
    got += [rig.fm(B, t + 0.1, cid="b1", emergency=True, radio_id="8"), *rig.tick(5)]
    assert ids(got) == ["b1"]


@pytest.mark.parametrize("who", ["8", "7, 8"])
def test_the_others_alarm_waits_and_its_traffic_joins_meanwhile(rig, who):
    t = rig.now
    rig.now = t + 3
    assert alarm(rig, B, t, who, "b1").act == KEEP              # (the carrier's may still come)
    assert alarm(rig, A, t, "7", "a1").act == APPLY
    assert rig.fm(A, t, cid="a1", emergency=True, radio_id="7").act == APPLY
    rig.fm(B, t, cid="b1", radio_id="")                         # joins a1
    assert ids(rig.tick(5)) == ["b1"]


def test_one_event_with_two_radios_presses(rig):
    t = rig.now
    rig.now = t + 3
    assert alarm(rig, A, t, "7", "a1").act == APPLY
    got = [alarm(rig, B, t, "7, 8", "b1"), *rig.tick(5)]
    assert ids(got) == ["b1"] and next(d for d in got if d.act == APPLY).maybe == "a1"
    # the other way round, nothing is new in it
    t = rig.now = rig.now + 60
    rig.now = t + 3
    assert alarm(rig, A, t, "7, 8", "a2").act == APPLY
    assert ids([alarm(rig, B, t, "8", "b2"), *rig.tick(5)]) == []


def test_a_button_whose_alarm_event_never_came(rig):
    t = rig.now
    rig.now = t + 4
    assert rig.fm(A, t, cid="a1", emergency=True, radio_id="7").act == APPLY
    got = [rig.fm(B, t, cid="b1", emergency=True, radio_id="8"), *rig.tick(5)]
    assert [(d.kind, d.data["id"], d.data["emergency"]) for d in got if d.act == APPLY] == [("traffic", "b1", True)]


def test_the_radio_that_pressed_when_the_event_says_it(rig):
    t = rig.now
    rig.now = t + 3
    assert alarm(rig, A, t, "7, 9", "a1", emergency_id="7").act == APPLY
    assert ids([alarm(rig, B, t, "7, 8", "b1", emergency_id="7"), *rig.tick(5)]) == []
    assert ids([alarm(rig, B, t, "7, 9", "b2", emergency_id=9), *rig.tick(5)]) == ["b2"]
    c = rig.make()                                              # (kept for a takeover)
    c.step(rig.views, rig.now)
    assert c._recs["a1"].button.ids == {"7"}


@pytest.mark.parametrize("none", [{"status": "no_speech", "raw": ""}, {"status": "no_voice", "raw": ""}, {"status": "done", "raw": " "}])
@pytest.mark.parametrize("first", [True, False])
def test_a_page_whose_applied_copy_has_no_words_takes_the_others(rig, none, first):
    t = rig.now
    rig.now = t + 25
    rig.page(A, t, cid="a1", audio=b"weak")
    assert rig.page(B, t, cid="b1", audio=b"good").act == JOIN
    its = {"id": "b1", "status": "done", "raw": "words"}
    if first:
        rig.send(A, "page_text", {"id": "a1", **none})
        got = rig.send(B, "page_text", its)
        assert (got.act, got.kind, got.data["id"], got.data["raw"]) == (APPLY, "page_text", "a1", "words")
        assert (got.audio, got.better) == (b"good", True)
    else:
        assert rig.send(B, "page_text", its).act == APPLY
        assert rig.send(A, "page_text", {"id": "a1", **none}).act == JOIN       # (never over the words there are)
    assert rig.send(B, "page_text", its).act == JOIN


def test_a_page_of_which_the_carrier_got_a_part(rig):
    t = rig.now
    rig.now = t + 25
    rig.page(A, t, 13.0, cid="a1", audio=b"part")
    rig.send(A, "page_text", {"id": "a1", "status": "done", "raw": "half"})
    got = rig.page(B, t, 20.0, cid="b1", audio=b"all of it")
    assert (got.act, got.to, got.better) == (JOIN, "a1", True)
    rig.c.done(got)
    got = rig.send(B, "page_text", {"id": "b1", "status": "done", "raw": "all the words"})
    assert (got.act, got.data["id"], got.audio) == (APPLY, "a1", b"all of it")
    assert rig.send(A, "page_text", {"id": "a1", "status": "done", "raw": "half"}).act == JOIN


def test_two_pages_in_one_event_without_words_get_both_copies_words(rig):
    t = rig.now
    two = [*TONES, {"kind": "pair", "a_hz": 810.0, "b_hz": 1200.0, "names": ["Dept 2"], "start": 21.0, "end": 25.0}]
    rig.now = t + 46
    rig.page(A, t, 41.0, cid="a1", tones=two)
    rig.send(A, "page_text", {"id": "a1", "status": "no_speech", "raw": ""})
    assert rig.page(B, t, 20.0, cid="b1").act == rig.page(B, t + 21, 20.0, cid="b2", tones=[dict(two[1], start=0.0)]).act == JOIN
    got = [rig.send(B, "page_text", {"id": i, "status": "done", "raw": i}) for i in ("b1", "b2")]
    assert [(d.act, d.data["id"], d.more) for d in got] == [(APPLY, "a1", False), (APPLY, "a1", True)]


def test_the_words_come_with_the_page_that_joins(rig):
    """The carrier's is the other's whole event, text and all (its page never came)."""
    t = rig.now
    rig.now = t + 25
    rig.page(A, t, cid="a1")
    rig.send(A, "page_text", {"id": "a1", "status": "no_speech", "raw": ""})
    d = {"id": "b1", "label": "Test Page", "start": t, "end": t + 20, "status": "done", "raw": "words", "tones": TONES}
    got = rig.send(B, "page_text", d, audio=b"x")
    assert (got.act, got.kind, got.data["id"]) == (APPLY, "page_text", "a1")
    assert rig.send(B, "page_text", d).act == JOIN


@pytest.mark.parametrize("kind", ["page", "alarm"])
def test_what_wakes_people_is_never_given_up(rig, kind):
    t = rig.now
    rig.now = t + 25
    d = {"id": "b1", "start": t, "end": t + 20, "emergency": True, "radio_id": "7", "source": "Test 1", "label": "Test Page", "tones": TONES}
    assert rig.c.decide(B, kind, d, t, t + 20).act == KEEP
    tries, gaps = [], []
    while rig.now < t + 1200:
        rig.now += 1
        for x in rig.c.due(rig.now):
            tries.append(rig.now)
            rig.c.done(x, False, rig.now)
    gaps = [b - a for a, b in zip(tries, tries[1:])]
    assert gaps[0] == 5 and max(gaps) == gaps[-1] == 30 and len(tries) > 38
    rig.make()                                                  # (nor by a takeover)
    assert ids(rig.tick(2), kind) == ["b1"] and rig.tick(100) == []


def test_unset_still_gives_what_waits(rig):
    t = rig.now
    rig.now = t + 24
    assert rig.page(B, t, cid="b1").act == KEEP
    assert alarm(rig, B, t + 21, "7", "b2").act == KEEP
    assert rig.fm(B, t + 18, cid="b3").act == KEEP
    rig.c.unset(PAGE)
    rig.c.unset(FG)
    rig.make()
    assert sorted(d.data["id"] for d in rig.tick(8)) == ["b1", "b2"]


@pytest.mark.parametrize("bad", ["{", "[]", "3", "null", json.dumps({FG: 3, PAGE: {"choice": {}}, P25: {"line": []}}),
                                 json.dumps({PAGE: {"choice": None, "set": 1, "asked": False, "line": [{}], "holes": [], "mute": {}}})])
def test_a_kept_choice_that_cant_be_read_is_none(bad):
    db, lines = MonitorDb(":memory:"), []
    db.put(mod.KEY, bad)
    c = Choice(db, lambda: A, log=lines.append)
    assert c.decide(A, "page", {"id": "p", "label": "Test Page", "start": T0, "end": T0 + 9}, T0, T0 + 20).act == APPLY
    assert c.step({A: up(), B: up()}, T0 + 20) == [] and len(lines) >= 1
    c.set(PAGE, B, now=T0 + 30)
    assert json.loads(db.get(mod.KEY)).keys() == {PAGE}


def test_one_bad_unit_leaves_the_others():
    r = Rig(units=(FG, PAGE))
    kept = json.loads(r.db.get(mod.KEY))
    kept[FG]["line"] = "x"
    r.db.put(mod.KEY, json.dumps(kept))
    assert [x["unit"] for x in r.make().table()] == [PAGE]


def test_a_page_that_cant_be_written_down_still_alerts(rig, monkeypatch):
    def locked(*_a):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(rig.c, "_write", locked)
    t = rig.now
    rig.now = t + 25
    assert rig.page(B, t, cid="b1").act == KEEP
    assert rig.send(B, "page_text", {"id": "b1", "status": "done", "raw": "words"}).act == KEEP
    assert [(d.kind, d.data["id"]) for d in rig.tick(5)] == [("page", "b1"), ("page_text", "b1")]
    assert rig.page(A, t, cid="a1").act == JOIN                 # (and is known to have)


def test_choices_that_cant_be_read_now_hold_up_no_page(rig, monkeypatch):
    c = rig.make()

    def locked(*_a):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(rig.db, "get", locked)
    page = {"id": "p", "label": "Test Page", "start": rig.now, "end": rig.now + 9}
    for s in (A, B):
        assert c.decide(s, "page", page, rig.now, rig.now + 20).act == APPLY
    assert c.decide(B, "traffic", {"id": "x", "source": "Test 1", "start": rig.now, "end": rig.now + 1}, rig.now, rig.now + 2).act == DROP
    monkeypatch.undo()
    assert c.decide(B, "page", page, rig.now, rig.now + 9).act == KEEP


def known(r, n=2):
    """Both stations send a few on two talkgroups."""
    for i in range(n):
        r.tick(5)
        for s in (A, B):
            r.p25(s, r.now - 4, tg=9001 + i % 2, radio_id="1001")
    return r.now


def test_a_carrier_that_says_it_works_and_hears_nothing(rig):
    known(rig)
    seen = []
    for i in range(5):
        rig.tick(5)
        seen.append(f"q{i}")
        assert rig.p25(B, rig.now - 4, cid=f"q{i}", radio_id=str(1002 + i), tg=9001 + i % 2).act == KEEP
    got = rig.tick(15)
    assert rig.c.carrier(P25) == B and rig.c.carrier(FG) == A
    assert [d.data["id"] for d in got] == seen and all(d.filled for d in got)
    table = next(x for x in rig.c.table() if x["unit"] == P25)
    assert table["states"][A][0] is False and "hears nothing" in table["why"]
    rig.make()                                                  # a takeover: its "I work" still counts for nothing
    rig.tick(700, every=5)
    assert rig.c.carrier(P25) == B
    rig.p25(A, rig.now - 4, radio_id="1009")                    # it hears again: back after the hold
    rig.tick(590, every=5)
    assert rig.c.carrier(P25) == B
    rig.tick(20, every=5)
    assert rig.c.carrier(P25) == A


@pytest.mark.parametrize("how", ["no radio ids", "a talkgroup it never sends", "it is only late", "it sent a radio id", "two", "four"])
def test_a_carrier_that_is_not_dead(rig, how):
    known(rig)
    if how == "it is only late":                                # (speech-to-text before it sends)
        for i in range(4):
            rig.tick(30)
            rig.p25(A, rig.now - 25, radio_id="1001")
    for i in range({"two": 2, "four": 4}.get(how, 6)):
        rig.tick(4)
        rig.p25(B, rig.now - 3, radio_id="" if how == "no radio ids" else "1002", tg=9050 if "talkgroup" in how else 9001)
        if how == "it sent a radio id":
            rig.send(A, "heard", {"system": "p25", "radio_id": "1002", "alias": "", "channel": "TG"}, rig.now)
    rig.tick(12)
    assert rig.c.carrier(P25) == A


def test_a_quiet_systems_gap_is_filled_and_says_it_is_old(rig):
    """Five over 100 minutes: all of them, in order, none as new."""
    known(rig)
    rig.views = {A: up(), B: up()}
    for i in range(5):
        assert rig.c.carrier(P25) == A
        rig.tick(1500, every=10)
        rig.p25(B, rig.now - 4, cid=f"q{i}", radio_id=str(1002 + i), text="", status="pending")
        rig.send(B, "retext", {"id": f"q{i}", "text": "ten four", "status": "done", "fill": True})
    got = [d for d in rig.tick(12) if d.kind == "traffic"]
    assert rig.c.carrier(P25) == B
    assert [(d.data["id"], d.late, d.data.get("late", False)) for d in got] == [(f"q{i}", i < 4, i < 4) for i in range(5)]
    assert rig.tick(5) == []


def test_the_same_page_and_more_of_it_is_one(rig):
    """One tone pair, one start, the carrier's cut short: one alert, the longer one's words."""
    t = rig.now
    rig.now = t + 25
    assert rig.page(A, t, 9.0, cid="a1").act == APPLY
    rig.send(A, "page_text", {"id": "a1", "status": "done", "raw": "half"})
    rig.now = t + 40
    assert rig.page(B, t + 0.2, 30.0, cid="b1", audio=b"all").act == JOIN
    got = rig.send(B, "page_text", {"id": "b1", "status": "done", "raw": "all the words"})
    assert (got.act, got.data["id"], got.data["raw"]) == (APPLY, "a1", "all the words") and rig.tick(20) == []


@pytest.mark.parametrize("second", [None, [{"kind": "pair", "a_hz": 810.0, "b_hz": 1200.0, "names": [], "start": 21.0, "end": 25.0}]])
def test_a_second_page_in_one_event_without_a_name_or_tones(rig, second):
    t = rig.now
    rig.now = t + 25
    assert rig.page(A, t, cid="a1").act == APPLY
    rig.now = t + 46
    got = [rig.page(B, t, 41.0, cid="b1", tones=[] if second is None else [*TONES, *second]), *rig.tick(6)]
    assert [(d.data["id"], d.maybe) for d in got if d.act == APPLY] == [("b1", "a1")]


def test_a_page_with_other_tones_alerts_at_once(rig):
    """Not one that may have a second page in it, which waits for the carrier's other one."""
    t = rig.now
    rig.now = t + 28
    assert rig.page(A, t, cid="a1").act == APPLY
    got = rig.page(B, t, cid="b1", tones=[dict(TONES[0], a_hz=900.0, b_hz=1500.0)])
    assert (got.act, got.maybe) == (APPLY, "a1")
    a, ev = rig.c._recs["a1"].copy, got._ev
    assert rig.c._alike(a, ev) == 1


CRY = {"text": "mayday mayday", "status": "done", "fill": True}


def test_a_mayday_only_the_other_heard(rig):
    t = rig.now
    rig.now = t + 4
    assert rig.fm(B, t, cid="b1", text="", status="pending").act == KEEP
    rig.tick(20)
    assert rig.send(B, "retext", {"id": "b1", **CRY}).act == KEEP
    rig.make()                                                  # (acked: a takeover doesn't lose it)
    got = rig.tick(2)
    assert [(d.kind, d.data["id"]) for d in got] == [("traffic", "b1"), ("retext", "b1")] and got[1].data["text"] == CRY["text"]
    assert rig.fm(A, t, cid="a1").act == JOIN


def test_what_is_kept_for_a_gap_survives_a_takeover(rig):
    t = rig.now
    rig.now = t + 4
    assert rig.fm(B, t, cid="b1").act == rig.fm(B, t - 20, cid="b0").act == KEEP
    rig.make()
    rig.views = {A: BROKEN, B: up()}
    assert [d.data["id"] for d in rig.tick(1)] == ["b0", "b1"]


def test_a_new_hub_gives_first_what_the_old_one_was_applying(rig):
    """The other's copy was due as well, and began earlier."""
    t = rig.now
    rig.now = t + 25.5
    assert rig.page(B, t - 0.3, cid="b1").act == KEEP
    d = {"id": "a1", "label": "Test Page", "start": t, "end": t + 20, "tones": TONES}
    assert rig.c.decide(A, "page", d, t, rig.now).act == APPLY  # out, and the hub dies
    rig.make()
    assert [(d.act, d.data["id"]) for d in rig.tick(5)] == [(APPLY, "a1"), (JOIN, "b1")]


def test_a_mayday_in_the_event_itself(rig):
    got = rig.fm(B, rig.now - 9, cid="b1", text="Mayday, mayday")
    assert got.act == APPLY and got.data["id"] == "b1"


@pytest.mark.parametrize("pinned", [True, False])
def test_a_mayday_in_what_was_let_go(pinned):
    r = Rig(station=A, failover=False) if pinned else Rig()
    assert r.fm(B, r.now - 4, cid="b1", text="", status="pending").act == (DROP if pinned else KEEP)
    r.tick(20 if pinned else 400)
    assert not r.c._kept
    assert r.send(B, "retext", {"id": "b1", **CRY}).act == KEEP
    assert [(d.kind, d.data["id"]) for d in r.tick(2)] == [("traffic", "b1"), ("retext", "b1")]


@pytest.mark.parametrize("own", ["before", "after", "never"])
def test_a_mayday_the_carriers_copy_reads_badly(rig, own):
    t = rig.now
    rig.now = t + 4
    rig.fm(A, t, cid="a1", text="", status="pending", transcript_pending="station")
    assert rig.fm(B, t, cid="b1", text="", status="pending", transcript_pending="station").act == JOIN
    bad = {"id": "a1", "text": "may they", "status": "done", "fill": True}
    if own == "before":
        rig.send(A, "retext", bad)
    got = rig.send(B, "retext", {"id": "b1", **CRY})
    assert (got.act, got.kind, got.data["id"], got.data["text"], got.data["fill"]) == (APPLY, "retext", "a1", CRY["text"], True)
    if own == "after":
        assert rig.send(A, "retext", bad).act == APPLY
    assert rig.send(B, "retext", {"id": "b1", **CRY}).act == JOIN


@pytest.mark.parametrize("how", ["in the event", "after it joined", "the carrier's second", "not written yet"])
@pytest.mark.parametrize("a, b", [("7", "8"), ("7", "7, 8"), ("", "")])
def test_two_peoples_maydays_are_two(rig, a, b, how):
    t = rig.now
    rig.now = t + 4
    one, two = {**CRY, "text": "mayday ladder two roof is gone"}, {**CRY, "text": "mayday engine five lost in the cellar"}
    if how == "in the event":
        rig.fm(A, t, cid="a1", radio_id=a, text=one["text"])
        got = [rig.fm(B, t, cid="b1", radio_id=b, text=two["text"]), *rig.tick(3)]
    else:
        rig.fm(A, t, cid="a1", radio_id=a, text="", status="pending")
        rig.fm(B, t, cid="b1", radio_id=b, text="", status="pending", audio=b"its sound")
        first, then = ((B, "b1", two), (A, "a1", one)) if how == "the carrier's second" else ((A, "a1", one), (B, "b1", two))
        got = [rig.send(first[0], "retext", {"id": first[1], **first[2]})]
        got += [rig.send(then[0], "retext", {"id": then[1], **then[2]})]
        if how == "not written yet":                            # (acked: a takeover has it)
            rig.make()
        got += rig.tick(3)
    got = [d for d in got if d.act == APPLY]
    assert [d.maybe for d in got if d.kind == "traffic" and d.data["id"] == "b1"] == ["a1"]
    words = {d.data["id"]: d.data["text"] for d in got if d.data.get("text")}
    assert words["b1"] == two["text"] and words.get("a1", one["text"]) == one["text"]


def test_a_second_mayday_behind_the_first_in_one_event(rig):
    t = rig.now
    rig.now = t + 4
    rig.fm(A, t, cid="a1", text="mayday ladder two roof")
    rig.fm(B, t, cid="b1", text="", status="pending")
    assert rig.send(B, "retext", {"id": "b1", **CRY, "text": "mayday ladder two roof mayday engine five cellar"}).act == KEEP
    assert [d.data["id"] for d in rig.tick(3)] == ["b1", "b1"]


@pytest.mark.parametrize("who", ["8", "7, 8"])
@pytest.mark.parametrize("sound", [b"better", None])
def test_a_copy_with_anothers_mayday_and_a_better_sound(rig, who, sound):
    """done() of its JOIN used to go round for ever."""
    t = rig.now
    rig.now = t + 4
    rig.fm(A, t, cid="a1", radio_id="7", text="ten four")
    got = [rig.fm(B, t, cid="b1", radio_id=who, text="mayday engine five", audio=sound)]
    if got[0].act == JOIN:
        limited(rig.c.done, got[0])
    got += rig.tick(3)
    assert [(d.kind, d.data["id"]) for d in got if d.act == APPLY] == [("traffic", "b1")]


@pytest.mark.parametrize("who", ["8", "7, 8"])
@pytest.mark.parametrize("own", ["ten four", "mayday ladder two roof"])
@pytest.mark.parametrize("more", [True, False])
def test_the_others_mayday_before_the_carriers_copy(rig, who, own, more):
    t = rig.now
    rig.now = t + 4
    rig.fm(B, t, cid="b1", radio_id=who, text="", status="pending")
    rig.send(B, "retext", {"id": "b1", **CRY, "text": "mayday engine five cellar"})
    if more:
        rig.send(B, "retext", {"id": "b1", **CRY, "text": "mayday engine five in the cellar"})
    assert rig.fm(A, t, cid="a1", radio_id="7", text=own).act == APPLY
    got = rig.tick(3)
    assert [(d.kind, d.data["id"]) for d in got] == [("traffic", "b1")] + [("retext", "b1")] * (1 + more)


@pytest.mark.parametrize("a, b, secs, words, two", [
    ("7, 8", "8", 3, "engine five cellar", True), ("7, 8", "8", 3, "ladder two roof", False),
    ("7", "7", 3, "engine five cellar", False), ("7", "7", 9, "ladder two roof", True),
    ("7", "7", 9, "ladder two roof engine five cellar", True)])
def test_a_radio_id_alone_doesnt_say_who_called(rig, a, b, secs, words, two):
    t = rig.now
    rig.now = t + 10
    rig.fm(A, t, cid="a1", radio_id=a, text="mayday ladder two roof")
    rig.fm(B, t, secs, cid="b1", radio_id=b, text="", status="pending")
    rig.send(B, "retext", {"id": "b1", **CRY, "text": f"mayday {words}"})
    assert [d.data["id"] for d in rig.tick(3)] == (["b1", "b1"] if two else [])


def test_words_nobody_noted_as_done_come_again(rig):
    t = rig.now
    rig.now = t + 25
    rig.page(B, t, cid="b1")
    rig.send(B, "page_text", {"id": "b1", "status": "done", "raw": "words"})
    rig.now = t + 28
    rig.c.done(next(iter(rig.c.due(rig.now))))                  # the page
    for _ in range(3):                                          # (due() without done())
        assert [d.data["id"] for d in rig.c.due(rig.now)][-1:] == ["b1"]
    assert [(d.kind, d.data["id"]) for d in rig.tick(3)] == [("page_text", "b1")]
    assert rig.tick(5) == []


@pytest.mark.parametrize("a, b, text", [("7", "7", "something else altogether now"), ("", "", "mayday ladder too roof gone"),
                                        ("7, 8", "8", "mayday"), ("", "", "mayday mayday")])
def test_one_persons_mayday_read_twice_is_one(rig, a, b, text):
    t = rig.now
    rig.now = t + 4
    rig.fm(A, t, cid="a1", radio_id=a, text="mayday ladder two roof is gone")
    rig.fm(B, t, cid="b1", radio_id=b, text="", status="pending")
    assert rig.send(B, "retext", {"id": "b1", **CRY, "text": f"mayday {text}"}).act == JOIN and rig.tick(3) == []


def test_a_mayday_in_the_event_that_joins(rig):
    t = rig.now
    rig.now = t + 4
    rig.fm(A, t, cid="a1", text="may they")
    got = rig.fm(B, t, cid="b1", text="mayday")
    assert (got.act, got.kind, got.data["id"], got.data["text"]) == (APPLY, "retext", "a1", "mayday")
    got = rig.fm(B, t, cid="b1", text="mayday")
    assert got.act == JOIN


def test_the_words_of_an_alarm_come_from_the_alarms_rule():
    asked = []
    c = Choice(MonitorDb(":memory:"), lambda: A, distress=lambda text: asked.append(text) or "help" in text)
    c.set(FG, A, now=T0)
    d = {"id": "b1", "source": "Test 1", "start": T0 + 9, "end": T0 + 12, "text": "send help"}
    assert c.decide(B, "traffic", d, T0 + 9, T0 + 20).act == APPLY and asked


def test_old_rows_go_with_one_statement(rig):
    for i in range(50):
        rig.fm(A, rig.now - 300 + 5 * i, cid=f"a{i}")
    rig.now += 25 * 3600
    write, n = rig.c._write, []
    rig.c._write = lambda *a: n.append(a[0]) or write(*a)
    rig.c.step(rig.views, rig.now)
    assert len(n) == 1 and not rig.c._recs
    assert rig.db.db.execute(f"SELECT count(*) FROM {mod.TABLE}").fetchone() == (0,)


def test_two_hours_of_flapping_keep_a_short_table(rig):
    for i in range(480):
        rig.views = {A: BROKEN if i % 2 else up(), B: up() if i % 2 else BROKEN}
        rig.tick(15, every=5)
    u = rig.c._units[FG]
    assert len(u["holes"]) <= mod.HOLES_N + 1 and len(u["line"]) <= mod.LINE_N
    assert len(rig.db.get(mod.KEY)) < 120_000
    assert rig.fm(B, rig.now - 7000, cid="old").act == APPLY    # (what was folded still counts as a gap)


def test_far_apart_holes_are_capped():
    u = {"line": [{"at": 0.0}], "holes": [{"from": 100.0 * i, "to": 100.0 * i + 5, "who": (A, B, None)[i % 3]} for i in range(200)]}
    u["holes"].append({"from": 30000.0, "to": None, "who": A})
    had = [dict(h) for h in u["holes"]]
    mod._tidy(u)
    assert len(u["holes"]) == mod.HOLES_N and u["holes"][-1]["to"] is None
    for h in had:                                               # (never less than before)
        assert any(x["who"] in (None, h["who"]) and x["from"] <= h["from"] and (x["to"] is None or x["to"] >= (h["to"] or 0)) for x in u["holes"])


@pytest.mark.parametrize("dies", ["before it is applied", "before done()", "before the ack"])
@pytest.mark.parametrize("kind", ["page", "alarm"])
def test_a_hub_that_dies_on_the_way_alerts_once(rig, kind, dies):
    """The new hub gets the other station's copy first."""
    t, app = rig.now, []
    d = {"start": t, "end": t + 20, "emergency": True, "radio_id": "7", "source": "Test 1", "label": "Test Page", "tones": TONES}
    rig.now = t + 30

    def take(station, cid):
        got = rig.c.decide(station, kind, {**d, "id": cid}, t, rig.now)
        return [got] if got.act == APPLY else []
    (got,) = take(A, "a1")
    if dies != "before it is applied":
        app.append(got.data["id"])
    if dies == "before the ack":
        rig.c.done(got)
    rig.make()
    rig.c.step(rig.views, rig.now)
    for x in rig.c.due(rig.now):
        app.append(x.data["id"])
        rig.c.done(x)
    for station, cid in ((B, "b1"), (A, "a1")):
        for x in take(station, cid):
            app.append(x.data["id"])
            rig.c.done(x)
    app += [x.data["id"] for x in rig.tick(20)]
    assert set(app) == {"a1"}                                   # (the same id: the app has it)


def test_what_follows_a_kept_page_survives_a_hub_that_dies(rig):
    t = rig.now
    rig.now = t + 25
    rig.page(B, t, cid="b1")
    rig.send(B, "page_text", {"id": "b1", "status": "done", "raw": "words"})
    rig.now = t + 28
    first = next(iter(rig.c.due(rig.now)))
    rig.c.done(first)
    rig.make()                                                  # the page is out, its words aren't
    assert ("page_text", "b1") in [(d.kind, d.data["id"]) for d in rig.tick(3)]
    assert rig.tick(20) == [] and not rig.db.db.execute(f"SELECT 1 FROM {mod.TABLE} WHERE kind = 'kept'").fetchall()


def test_the_primarys_own_around_an_unset(rig):
    """The standby carried both then, and its copies never came."""
    rig.views = {A: BROKEN, B: up()}
    rig.tick(5)
    rig.views = {A: up(), B: up()}
    t = rig.now
    rig.now = t + 25
    rig.c.unset(PAGE)
    rig.c.unset(FG)
    rig.c.step(rig.views, rig.now)
    assert rig.c.carrier(PAGE, t) == B and rig.c.carrier(PAGE) == A
    got = [rig.page(A, t, cid="a1"), alarm(rig, A, t, "7", "a2"), rig.fm(A, t + 9, cid="a3", text="mayday"),
           rig.c.decide(A, "page", {"id": "a4", "label": "Test Page"}, None, rig.now), *rig.tick(8)]
    assert sorted(d.data["id"] for d in got if d.act == APPLY) == ["a1", "a2", "a3", "a4"]


@pytest.mark.parametrize("n", range(1, 9))
@pytest.mark.parametrize("how", ["its words", "another's mayday", "what was let go", "done()"])
def test_a_write_refused_in_the_middle_changes_nothing(rig, how, n):
    """The nth question whether it may write is answered no: the same call again does all of it."""
    t, left = rig.now, [n]

    def may():
        left[0] -= 1
        return left[0] != 0

    def again(call):
        rig.db.may_write = may
        try:
            return call()
        except FencedWrite:
            return call()
        finally:
            rig.db.may_write = lambda: True
    rig.now = t + 4
    pending, cry = {"text": "", "status": "pending"}, {**CRY, "text": "mayday engine five cellar"}
    if how == "what was let go":
        rig.c.set(FG, A, failover=False, now=t - 20)
        assert rig.fm(B, t, cid="b1", **pending).act == DROP
    elif how != "done()":
        rig.fm(A, t, cid="a1", radio_id="7", text="mayday ladder two roof")
        rig.c.decide(B, "traffic", {"id": "b1", "source": "Test 1", "start": t, "end": t + 3, "radio_id": "8", **pending}, t, rig.now, b"x")
    got = []
    if how == "done()":
        rig.now = t + 6
        d = rig.c.decide(B, "traffic", {"id": "b1", "source": "Test 1", "start": t, "end": t + 3, "text": cry["text"]}, t, rig.now)
        got += [d]
        again(lambda: rig.c.done(d))
        assert rig.fm(A, t, cid="a1", text=cry["text"]).act == JOIN
    else:
        assert again(lambda: rig.send(B, "retext", {"id": "b1", **cry})).act == KEEP
    got += rig.tick(3)
    assert [(d.kind, d.data["id"]) for d in got] == [("traffic", "b1")] + [("retext", "b1")] * (how != "done()")
    rig.make()
    assert rig.tick(3) == []


def test_what_could_not_be_written_is_written_later(rig, monkeypatch):
    """A disk that is full for a while: a call turns only its own rows into text, the rest follows in pieces, all of it soon."""
    full, asked, sizes, write, dumps = [True], [], [], rig.c._write, json.dumps

    def disk(*todo):
        if full[0]:
            raise sqlite3.OperationalError("database or disk is full")
        sizes.append(len(todo))
        write(*todo)
    monkeypatch.setattr(rig.c, "_write", disk)
    monkeypatch.setattr(mod.json, "dumps", lambda *a, **kw: asked.append(1) or dumps(*a, **kw))
    lines, t, most = len(rig.lines), rig.now, 0
    for i in range(700):
        rig.now = t + 0.1 * i
        asked.clear()
        assert rig.fm(A, rig.now - 4, cid=f"a{i}").act == APPLY
        most = max(most, len(asked))
        if i % 10 == 0:
            asked.clear()
            rig.c.step(rig.views, rig.now)
            assert len(asked) <= mod.LATE_N
    assert rig.page(B, rig.now - 22, cid="b1").act == KEEP
    assert most <= 3 and len(rig.lines) - lines <= 3
    full[0] = False
    assert rig.fm(A, rig.now - 1, cid="last").act == APPLY and max(sizes) <= 3      # (its own, at once)
    for _ in range(mod.FULL_S.__ceil__() + 4):
        rig.now += 1
        rig.c.step(rig.views, rig.now)
    assert max(sizes) == mod.LATE_N and not rig.c._late
    monkeypatch.undo()
    rig.make()
    assert [d.data["id"] for d in rig.tick(6)] == ["b1"]
    assert len(rig.c._recs) == 702


def test_a_page_comes_out_before_a_backlog():
    """Its carrier is down as well, and the wiring takes only so much at a time."""
    units = [f"fm:Test {i}" for i in range(1, 7)]
    jobs = {u.replace(":", "_"): OK for u in units}
    r = Rig(units=(*units, PAGE))
    r.views = {A: up(**jobs), B: up(**jobs)}
    r.tick(700, every=50)
    t = r.now
    for i in range(3000):
        r.fm(B, t - 200 + i / 20, 0.5, cid=f"b{i}", source=units[i % 6][3:])
    r.page(B, t - 22, cid="p")
    assert r.fm(B, t - 1, cid="m", source="Test 6", text="", status="pending").act == KEEP
    assert r.send(B, "retext", {"id": "m", **CRY}).act == KEEP      # (a mayday only now: Test 6 goes before the others too)
    assert r.c._urgent == {PAGE: 1, "fm:Test 6": 1}
    r.views = {A: UNHEARD, B: up(**jobs)}
    r.now = t + 1
    r.c.step(r.views, r.now)
    got, due = [], r.c.due(r.now)
    for _ in range(3):
        got.append(d := next(due))
        r.c.done(d)
    assert [(d.kind, d.data["id"]) for d in got] == [("page", "p"), ("traffic", "m"), ("retext", "m")] and not r.c._urgent


def test_one_row_that_cant_be_written_costs_the_others_nothing(rig):
    write = rig.c._write

    def bad(*todo):
        if any("bad" in str(args) for _sql, args in todo):
            raise ValueError
        write(*todo)
    t = rig.now
    rig.now = t + 4
    for cid in ("a1", "bad", "a3"):
        rig.c._write = lambda *_a: (_ for _ in ()).throw(sqlite3.OperationalError("full"))
        rig.fm(A, t - (9 if cid == "bad" else 0) - (20 if cid == "a3" else 0), cid=cid)
        rig.c._write = bad
    rig.c.step(rig.views, rig.now + 9)
    assert not rig.c._late and sorted(r[0] for r in rig.db.db.execute(f"SELECT id FROM {mod.TABLE}")) == ["a1", "a3"]


def test_an_alarm_nobody_said_was_applied_holds_up_no_other(rig):
    """One station's is out and done() never comes: the others' wait a few seconds, not for ever."""
    t = rig.now
    rig.now = t + 6
    rig.fm(A, t, cid="a1", radio_id="7, 8")
    d = {"source": "Test 1", "start": t, "end": t + 3, "emergency": True}
    assert rig.c.decide(B, "alarm", {**d, "id": "b1", "radio_id": "7"}, t, rig.now).act == APPLY     # (under a1)
    rig.views = {A: up(), B: up(), C: up()}
    assert rig.c.decide(C, "alarm", {**d, "id": "c1", "radio_id": "8"}, t, rig.now).act == KEEP
    got = []
    for _ in range(8):                                          # (nobody says how any of them went)
        rig.now += 1
        got += [(x.station, rig.now - t - 6) for x in rig.c.due(rig.now)]
    assert min(at for s, at in got if s == C) <= 6


@pytest.mark.parametrize("dies", [False, True])
def test_words_after_an_event_nobody_said_was_applied(rig, dies):
    t = rig.now
    rig.now = t + 4
    d = {"id": "a1", "source": "Test 1", "start": t, "end": t + 3, "text": "", "status": "pending"}
    assert rig.c.decide(A, "traffic", d, t, rig.now).act == APPLY       # done() never comes
    assert rig.send(A, "retext", {"id": "a1", **CRY}).act == KEEP
    if dies:
        rig.make()
    assert [(x.kind, x.data["id"]) for x in rig.tick(7)] == [("traffic", "a1"), ("retext", "a1")]
    assert rig.tick(10) == []


@pytest.mark.parametrize("dies", [False, True])
def test_words_that_wait_for_the_carriers_own_survive_a_hub_that_dies(rig, dies):
    t = rig.now
    rig.now = t + 4
    rig.fm(A, t, cid="a1", text="", status="pending", transcript_pending="station")
    assert rig.fm(B, t, cid="b1", text="", status="pending").act == JOIN
    assert rig.send(B, "retext", {"id": "b1", "text": "ten four", "status": "done", "fill": True}).act == KEEP
    if dies:
        rig.make()
    assert [(d.kind, d.data["id"], d.data["text"]) for d in rig.tick(60)] == [("retext", "a1", "ten four")]


def test_given_again_is_the_same_again(rig):
    """A button alarmed on already isn't alarmed on again, and what may be a repeat still says so."""
    t = rig.now
    rig.now = t + 30
    alarm(rig, B, t, "7", "b1", secs=20.0)
    d = {"id": "a1", "source": "Test 1", "start": t, "end": t + 12, "radio_id": "7", "emergency": True, "text": "ten four"}
    got = rig.c.decide(A, "traffic", d, t, rig.now)
    assert (got.act, got.data["emergency"], got.maybe) == (APPLY, False, "b1")
    rig.make()                                                  # before done()
    (again,) = rig.tick(2)
    assert (again.data["id"], again.data["emergency"], again.maybe) == (got.data["id"], got.data["emergency"], got.maybe)


@pytest.mark.parametrize("seed", [91732, 101259, 127327])
def test_sequences_that_lost_one(seed):
    """Two stations' alarms under one id, and a mayday whose done() was refused and that came again."""
    assert sequence(seed, True) == []


# -- short sequences, in any order -----------------------------------------------------------------------------------------------

class TooLong(Exception):
    pass


def limited(call, *args, secs=2.0, **kw):
    """A call that may take so much CPU time (a busy machine doesn't count)."""
    def stop(*_a):
        raise TooLong
    was = signal.signal(signal.SIGVTALRM, stop)
    signal.setitimer(signal.ITIMER_VIRTUAL, secs)
    try:
        return call(*args, **kw)
    finally:
        signal.setitimer(signal.ITIMER_VIRTUAL, 0)
        signal.signal(signal.SIGVTALRM, was)


def sequence(seed: int, rough: bool = False, never: float = 0.0) -> list[str]:
    """2 to 8 events of two stations about one moment, done() late, never or failing, hubs that die. rough: also two
    moments, pins and unset() in the middle, writes that fail or are refused, a hub that dies with things open.
    never: the share of done() left out, in a hub that lives on. -> what is wrong."""
    rng, log = random.Random(seed), []
    r = Rig(units=(FG,))
    t = r.now
    queue, past = {A: [], B: []}, {A: [], B: []}
    heard, pressed, left = {}, {}, rng.randint(2, 8)            # a radio -> the copies that say so
    dropped, unsaid, gone = set(), set(), set()                 # copies let go; those nobody can ask for any more
    apart = rng.choice((5, 30)) if rough else 5
    bad_writes = rng.choice((0.0, 0.1, 0.3)) if rough else 0.0
    calls = {w for w in "78" if rng.random() < 0.6}             # the radios that call a mayday
    push = {w for w in "78" if rng.random() < 0.4}
    for s in rng.sample((A, B), 2):
        for n in range(rng.randint(1, 2)):
            if left <= 0:
                break
            who = rng.choice(("7", "8", "78", "78"))
            shown = "" if rng.random() < 0.25 else ", ".join(who)
            start, secs = t + apart * n + rng.uniform(0, 0.3), rng.choice((3.0, 3.2, 8.0))
            cry = "mayday " + " ".join(f"{w}one {w}two {w}three" for w in who if w in calls) if calls & set(who) else ""
            how = rng.choice(("first", "retext", "none", "both"))
            d = {"id": f"{s[-1]}{n}", "source": "Test 1", "start": start, "end": start + secs, "radio_id": shown, "talkgroup": None,
                 "q": {"q20": rng.choice((8.0, 24.0)), "q50": 24.0}, "text": "", "status": "pending"}
            if how in ("first", "both"):
                d.update(text=cry or "ten four", status="done")
            hit = push & set(who)
            if hit:
                d["emergency"] = True
                if shown:
                    for w in who:                               # (which of them isn't said: each may have)
                        pressed.setdefault(w, set()).add(d["id"])
                if rng.random() < 0.7:
                    queue[s].append(("alarm", d, None))
                    left -= 1
            queue[s].append(("traffic", d, rng.choice((None, b"x" * 100))))
            left -= 1
            if how in ("retext", "both"):
                queue[s].append(("retext", {"id": d["id"], "text": cry or "ten four", "status": "done", "fill": True}, None))
                left -= 1
            if cry and how != "none":
                for w in calls & set(who):
                    heard.setdefault(w, set()).add(d["id"])
    log += [f"{s} {k} {d['id']} [{d.get('radio_id')}] {d.get('emergency', '')} {d['text']}" for s in (A, B) for k, d, _w in queue[s]]
    words: dict[str, str] = {}                                  # the app: an id's mayday words, the radios of its alarm
    alarms: dict[str, set] = {}
    there: set[str] = set()
    open_, r.now = [], t + 12                                   # [(a Decision, its station, its place in what that sent)]
    run = r.db.db.execute

    def execute(sql, *args):
        if sql.split()[0] in ("BEGIN", "CREATE", "INSERT", "DELETE", "COMMIT") and rng.random() < bad_writes / 2:
            raise sqlite3.OperationalError("database is locked")
        return run(sql, *args)
    if rough:
        r.db.db.execute = execute
        r.db.may_write = lambda: rng.random() >= bad_writes / 2

    def back(station, n) -> None:
        """Not acked: it sends from there again."""
        queue[station], past[station] = past[station][n:] + queue[station], past[station][:n]
        open_[:] = [x for x in open_ if x[1] != station or x[2] < n]

    def dies() -> None:
        for s in (A, B):
            if (n := min((n for _d, x, n in open_ if x == s), default=None)) is not None:
                back(s, n)
        open_.clear()
        gone.update(dropped, unsaid)                            # (acked without done(), and nothing of it written)
        log.append(f"{r.now - t:.0f} a new hub")
        limited(r.make)
        limited(r.c.step, r.views, r.now)

    def done(d, ok, station=None, n=0) -> None:
        try:
            limited(r.c.done, d, ok, r.now)
        except FencedWrite:
            log.append(f"{r.now - t:.0f} done() of {d.kind} {d.data['id']} refused")
            if station:
                back(station, n)

    def app(d) -> None:
        rid = d.data["id"]
        log.append(f"{r.now - t:.0f} {d.act} {d.kind} {d.station} {rid} {d.data.get('text', '')} {d.maybe}")
        if d.act != APPLY:
            return
        # (as the hub: an alarm's text isn't read, nor a second transmission under one id)
        if "mayday" in d.data.get("text", "") and d.kind != "alarm" and not (d.kind == "traffic" and rid in there):
            words[rid] = (words.get(rid, "") if rough or never else "") + d.data["text"]     # (one alarmed on stays alarmed)
        if d.kind == "traffic":
            there.add(rid)
        if d.kind == "alarm" or d.kind == "traffic" and d.data.get("emergency"):
            alarms.setdefault(rid, {w for w in d.data["radio_id"] if w in "78"})

    def settle(d, station=None) -> None:
        how, n = rng.random(), len(past[station]) - 1 if station else 0
        if how < 0.15 and d.act == APPLY and (d.kind != "traffic" or d.data["id"] not in there):
            # it failed (one the app has can't): the station sends it again
            done(d, False)
            if station:
                back(station, n)
            return
        app(d)
        if never and rng.random() < never:
            unsaid.add(d.cid)
            return
        if how < 0.3:
            open_.append((d, station, n))
        else:
            done(d, True, station, n)
        assert r.c._urgent == Counter(e.unit for rows in r.c._kept.values() for e in rows if e.urgent)

    def due(well=False) -> None:
        try:
            limited(lambda: [settle(x) if not well else (app(x), r.c.done(x, True, r.now)) for x in r.c.due(r.now)])
        except FencedWrite:
            log.append(f"{r.now - t:.0f} due() refused")
    while queue[A] or queue[B]:
        s = rng.choice([x for x in (A, B) if queue[x]])
        past[s].append(item := queue[s].pop(0))
        try:
            d = limited(r.c.decide, s, item[0], dict(item[1]), item[1].get("start"), r.now, item[2])
        except FencedWrite:
            log.append(f"{r.now - t:.0f} {s} {item[0]} {item[1]['id']} refused")
            back(s, len(past[s]) - 1)
        else:
            if item[0] == "traffic":
                (dropped.add if d.act == DROP else dropped.discard)(d.data["id"])
                if d.act == DROP and s == B and ("mayday" in d.data["text"] or d.data.get("emergency")):
                    gone.add(d.data["id"])                      # (nobody chose anything: what B hears is nobody's)
            settle(d, s)
        what = rng.random()
        if what < 0.4:
            due()
        elif what < 0.5:
            r.now += rng.choice((1, 3, 20))
        elif what < 0.55:
            r.views = rng.choice(({A: up(), B: up()}, {A: UNHEARD, B: up()}, {A: up(), B: BROKEN}))
            limited(r.c.step, r.views, r.now)
        elif what < 0.6 and (rough or not open_) and not r.c._late:     # (what couldn't be written yet dies with it)
            dies()
        elif rough and what < 0.7:
            log.append(f"{r.now - t:.0f} chosen anew")
            try:
                rng.choice((lambda: r.c.unset(FG, r.now), lambda: r.c.set(FG, B, failover=False, now=r.now),
                            lambda: r.c.set(FG, A, now=r.now), lambda: r.c.set(FG, AUTO, (A, B), now=r.now)))()
            except (FencedWrite, sqlite3.OperationalError):
                pass
        if open_ and rng.random() < 0.5:
            d, s, n = open_.pop(rng.randrange(len(open_)))
            done(d, True, s, n)
        if not (queue[A] or queue[B]):
            bad_writes = 0.0
            for d, s, n in open_[:]:
                done(d, True, s, n)
            open_.clear()
    for _ in range(50):
        r.now += 1
        limited(r.c.step, r.views, r.now)
        due(well=True)
    bad = [f"mayday of {w} lost" for w, by in sorted(heard.items()) if by - gone and not any(f"{w}one {w}two" in x for x in words.values())]
    bad += [f"button of {w} lost" for w, by in sorted(pressed.items()) if by - gone and not any(w in x or not x for x in alarms.values())]
    # (an alarm without a radio id is out for whoever pressed then)
    if r.c._texts or any(e.urgent for rows in r.c._kept.values() for e in rows):
        bad.append("something still waits")
    return [f"seed {seed}: {bad}", *log] if bad else []


@pytest.mark.parametrize("rough, never", [(False, 0.0), (True, 0.0), (False, 0.2), (True, 0.2)])
@pytest.mark.parametrize("part", range(4))
def test_any_short_sequence_ends_and_loses_no_mayday_and_no_button(part, rough, never):
    for seed in range(1000 * part, 1000 * part + 1000):
        try:
            bad = sequence(seed, rough, never)
        except TooLong:
            pytest.fail(f"seed {seed}: a call that doesn't end")
        assert not bad, "\n".join(bad)


# -- everything at once ------------------------------------------------------------------------------------------------------------

def checked(rows: list[dict]) -> tuple:
    n, bad, waits = sim.total(rows)
    print("\n" + sim.shown(n, waits))
    for k in ("pages lost", "pages twice", "page words lost", "buttons lost", "buttons twice", "maydays lost", "maydays twice"):
        assert n[k] == 0, k
    assert n["twice"] <= n["crashes"] / 50                      # (only a hub that died between applying one and done())
    return n, bad, waits


def test_two_stations_with_everything_that_goes_wrong():
    n, _bad, waits = checked([sim.run(i) for i in range(12)])
    assert n["moves"] > 20 and n["crashes"] > 20 and n["maydays"] > 20 and n["pages"] > 200 and n["in an outage"] > 100
    assert n["the carrier's lost"] <= 0.001 * n["said"]         # (a short one, inside an event whose rest was there)


def test_without_a_takeover_an_outage_that_shows_loses_nothing():
    n, bad, waits = checked([sim.run(i, takeovers=False, crashes=False) for i in range(20, 30)])
    assert n["in an outage"] > 50 and n["in an outage, lost"] == 0 and bad == []
    assert waits[len(waits) // 2] < 60 and waits[-1] < 300


def test_two_healthy_stations():
    n, bad, _waits = checked([sim.run(i, faults=False, takeovers=False, deaf=0.0, crashes=False) for i in range(6)])
    assert n["only the standby heard"] == n["heard by nobody"] == 0 and bad == []
