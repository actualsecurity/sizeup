"""Which station a channel is taken from, and what becomes of the other's events (sizeup/cloud/choice.py, #1071 step 3).
Every name and number is invented; the events have the shape the station sends. The runs over everything at once are
tests/choice_sim.py's."""

from __future__ import annotations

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
    assert ("st-b", "p") in rig.c._kept_ids                     # never the page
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


# -- everything at once ------------------------------------------------------------------------------------------------------------

def checked(rows: list[dict]) -> tuple:
    n, bad, waits = sim.total(rows)
    print("\n" + sim.shown(n, waits))
    for k in ("pages lost", "pages twice", "buttons lost", "buttons twice", "twice"):
        assert n[k] == 0, k
    return n, bad, waits


def test_two_stations_with_everything_that_goes_wrong():
    n, _bad, waits = checked([sim.run(i) for i in range(12)])
    assert n["moves"] > 20 and n["pages"] > 200 and n["in an outage"] > 100
    assert n["the carrier's lost"] <= 0.001 * n["said"]         # (a short one, inside an event whose rest was there)


def test_without_a_takeover_an_outage_that_shows_loses_nothing():
    n, bad, waits = checked([sim.run(i, takeovers=False) for i in range(20, 30)])
    assert n["in an outage"] > 50 and n["in an outage, lost"] == 0 and bad == []
    assert waits[len(waits) // 2] < 60 and waits[-1] < 300


def test_two_healthy_stations():
    n, bad, _waits = checked([sim.run(i, faults=False, takeovers=False, deaf=0.0) for i in range(6)])
    assert n["only the standby heard"] == n["heard by nobody"] == 0 and bad == []
