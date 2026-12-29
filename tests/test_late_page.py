"""A page that got here long after it was heard (#1594: a station cut off from the hub, its backlog): its card is made and
dated when it was heard, and no phone is told of a new dispatch. A page just heard always alerts. test_push's phone and
fake SNS over the real matching code, the hub's own judge of an outage (sizeup/cloud/cutoff.py), invented streets."""
from __future__ import annotations

import json
import time

import pytest

from sizeup.cloud.cutoff import BEFORE_S, FRESH_S, GAP_S, CutOff
from sizeup.dispatch import parse
from sizeup.incidents import IncidentStore
from tests.test_incident_sources import T0
from tests.test_page_nest import say, streets  # noqa: F401 - the invented street map
from tests.test_channels import fake_aws  # noqa: F401 - a fixture
from tests.test_page_second_reading import hubs  # noqa: F401 - a real hub
from tests.test_push import sounds, titles
from tests.test_push_nested import FEED_AT, WHERE, Nest, inside
from tests.test_street_only import feed_event

MIN = 60.0
ELSEWHERE = "9 Sampleford Avenue"


class Station:
    """The station as the hub sees it: its state posts, with its own clock `ahead` of ours."""

    def __init__(self, clock, kept=""):
        self.clock, self.ahead, self.boot, self.steps, self.kept = clock, 0.0, "b1", 0, [kept]
        self.start()

    def start(self):                                                    # a hub (re)started
        self.cut = CutOff(lambda: self.kept[-1], self.kept.append)

    def post(self):
        self.cut.posted(self.clock(), self.clock() + self.ahead, self.boot, self.steps)

    def outage(self, minutes: float):
        self.post()
        self.clock.t += minutes * MIN
        self.post()


@pytest.fixture
def nest(tmp_path):
    n = Nest(tmp_path)
    n.station = Station(n.rig.clock)
    n.rig.cad.heard_cut_off = lambda heard, now: n.station.cut.late(heard, now)
    return n


def monitor():
    return IncidentStore({"Port Chester FD", "Rye Brook FD"}, geocode=lambda d: None)


def page(n, ago: float, where=WHERE, tail="commercial alarm", pid="p1", stamp: float | None = None, store=None):
    """A page heard `ago` seconds ago reaches the hub now (stamp: its time as the station wrote it)."""
    at = n.rig.clock.t + n.station.ahead - ago if stamp is None else stamp
    return n.rig.cad.from_monitor((store or monitor()).on_page(pid, ["Port Chester FD"], parse(say(where, tail)), at=at))


def looks(n, times=4):
    for _ in range(times):
        n.look()


def told(n, iid) -> list[str]:
    return [e["text"] for e in n.rig.cad.store.q("SELECT text FROM events WHERE incident_id = ? AND text LIKE '%first seen%'", (iid,))]


def new(n):
    n.hub.sns.sent.clear()


@pytest.mark.parametrize("ago", [21 * MIN, 70 * MIN, 26 * 60 * MIN])
def test_an_old_page_makes_its_card_dated_when_heard_and_alerts_nobody(nest, ago):
    nest.station.outage(ago / MIN + 2)
    heard = nest.rig.clock.t - ago
    ev = page(nest, ago)
    assert ev["status"] == "queued" and ev["created_at"] == pytest.approx(heard)
    assert len(told(nest, ev["id"])) == 1 and "no phone alert" in told(nest, ev["id"])[0]
    looks(nest)
    assert nest.hub.sns.sent == [], titles(nest.hub)
    nest.rig.cad.store.accept(ev["id"])                                  # a person takes it: still nothing to sound
    looks(nest)
    assert nest.hub.sns.sent == [], titles(nest.hub)


@pytest.mark.parametrize("ago", [0, 5 * MIN, 19 * MIN])
def test_a_page_from_a_short_outage_alerts_as_ever(nest, ago):
    nest.station.outage(25)
    ev = page(nest, ago)
    assert ev["created_at"] == nest.rig.clock.t and told(nest, ev["id"]) == []
    looks(nest)
    assert sounds(nest.hub) == [True]


def test_only_the_new_one_of_a_backlog_alerts(nest):
    nest.station.outage(70)
    old = page(nest, 60 * MIN, pid="p1")
    fresh = page(nest, 10, ELSEWHERE, pid="p2")
    looks(nest)
    assert old["id"] != fresh["id"] and sounds(nest.hub) == [True]
    assert nest.hub.svc.store.one("SELECT skipped FROM push_alerts WHERE id = ?", (f"dispatch:{fresh['id']}",))["skipped"] == ""


# -- a page just heard is never taken for an old one -----------------------------------------------------------------------


def clock_put_right_while_cut_off(s):
    s.ahead = -30 * MIN
    s.post()
    s.clock.t += 40 * MIN
    s.ahead, s.steps = 0.0, 1                                            # (its page of a moment ago is stamped by the old one)
    s.post()


def clock_put_right_while_connected(s):
    s.outage(40)
    s.ahead = -30 * MIN
    s.post()
    s.ahead, s.steps = 0.0, 1
    s.post()


def rebooted_while_cut_off(s):
    s.ahead = -30 * MIN
    s.post()
    s.clock.t += 40 * MIN
    s.ahead, s.boot = 0.0, "b2"
    s.post()


def another_clock_while_the_hub_was_down(s):
    s.post()
    s.clock.t += 40 * MIN
    s.steps = 1
    s.start()
    s.post()


def clock_put_right_then_a_new_hub(s):
    s.ahead = -30 * MIN
    s.post()                                                             # (its page of a moment ago is stamped by this clock)
    s.clock.t += 5
    s.ahead, s.steps = 0.0, 1
    s.post()
    s.clock.t += 20
    s.start()                                                            # a deploy, before the page's text was there
    s.post()


def a_clock_kept_without_its_time(s):
    s.kept.append("b1:0")
    s.start()
    s.post()


def clock_put_right_and_no_post_has_shown_it(s):
    s.ahead = 30 * MIN
    s.outage(60)
    s.clock.t += 20                                                      # (its state posts are stuck, its events are not)


def no_state_post_since(s):
    s.ahead = 30 * MIN
    s.post()
    s.clock.t += 40 * MIN
    s.ahead = 0.0


def never_cut_off(s):
    for _ in range(100):
        s.post()
        s.clock.t += 30
    s.post()


def a_station_that_cannot_tell(s):
    s.boot = None
    s.outage(40)


@pytest.mark.parametrize("how", [clock_put_right_while_cut_off, clock_put_right_while_connected, rebooted_while_cut_off,
                                 another_clock_while_the_hub_was_down, clock_put_right_then_a_new_hub,
                                 a_clock_kept_without_its_time, clock_put_right_and_no_post_has_shown_it,
                                 no_state_post_since, never_cut_off,
                                 a_station_that_cannot_tell], ids=lambda f: f.__name__)
def test_a_page_whose_time_is_not_sure_alerts(nest, how):
    how(nest.station)
    ev = page(nest, 0, stamp=nest.rig.clock.t - 30 * MIN)
    assert ev["created_at"] == nest.rig.clock.t
    looks(nest)
    assert sounds(nest.hub) == [True]


def test_any_trouble_asking_alerts(nest):
    nest.rig.cad.heard_cut_off = lambda heard, now: 1 / 0
    page(nest, 60 * MIN)
    looks(nest)
    assert sounds(nest.hub) == [True]


@pytest.mark.parametrize("ahead", [-40 * MIN, 30 * MIN])
def test_a_clock_that_is_steadily_wrong_is_allowed_for(nest, ahead):
    nest.station.ahead = ahead
    nest.station.outage(70)
    old, fresh = page(nest, 50 * MIN), page(nest, 5, ELSEWHERE, pid="p2")
    assert old["created_at"] == pytest.approx(nest.rig.clock.t - 50 * MIN) and fresh["created_at"] == nest.rig.clock.t
    looks(nest)
    assert sounds(nest.hub) == [True]


def test_a_hub_that_started_during_the_outage_knows_the_clock_by_what_was_kept():
    clock = type("C", (), {"t": T0, "__call__": lambda self: self.t})()
    s = Station(clock)
    s.post()                                                             # a first post ever: nothing to compare it with
    assert s.cut.late(clock.t - 60 * MIN, clock.t) is None
    clock.t += 90 * MIN
    s.start()
    s.post()
    assert s.cut.late(clock.t - 60 * MIN, clock.t) == clock.t - 60 * MIN
    s.clock.t += FRESH_S + 1                                             # nothing from it since: not sure any more
    assert s.cut.late(clock.t - 60 * MIN, clock.t) is None


def test_what_counts_as_cut_off():
    clock = type("C", (), {"t": T0, "__call__": lambda self: self.t})()
    s = Station(clock, kept="b1:0|0")
    s.post()
    clock.t += 3600
    gap = clock.t - 3600, clock.t
    s.post()
    late = lambda t: s.cut.late(t, clock.t)                              # noqa: E731
    s2 = clock.t
    assert late(s2 - 60) is not None and late(gap[0] - BEFORE_S + 1) is not None
    clock.t += GAP_S - 1                                                 # a slow post is no outage
    s.post()
    assert late(clock.t - 1) is None


# -- with the county's call ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("page_ago, sent_ago", [(21, 2), (25, 6.5), (30, 11), (20.1, 0.5)])
@pytest.mark.parametrize("accepted", [False, True])
def test_a_new_county_call_at_the_old_pages_address_is_a_new_call(nest, page_ago, sent_ago, accepted):
    nest.station.outage(60)
    old = page(nest, page_ago * MIN)
    if accepted:
        nest.rig.cad.store.accept(old["id"])
    looks(nest, 1)
    assert nest.hub.sns.sent == []
    feed_event(nest.rig, "A1", WHERE.upper(), ("PCFD",), typ="ALARM/COMM", dt=nest.rig.clock.t - sent_ago * MIN - T0)
    looks(nest)
    assert sounds(nest.hub).count(True) == 1, titles(nest.hub)


def both(nest, first):
    """The page and the county's call were both at T0 and are here an hour later, in this order."""
    nest.rig.at(0)
    nest.station.outage(65)
    ids = {}

    def county():
        ids["county"] = feed_event(nest.rig, "A1", WHERE.upper(), ("PCFD",), typ="ALARM/COMM")

    def paged():
        ids["page"] = page(nest, 0, stamp=T0 + 40)["id"]
    steps = [paged, county] if first == "page" else [county, paged]
    for step in steps:
        step()
    return ids


@pytest.mark.parametrize("first", ["page", "county"])
def test_an_old_page_and_its_old_county_call_are_silent(nest, first):
    both(nest, first)
    looks(nest)
    left = [i for i in nest.rig.incidents() if i["status"] != "dismissed" and not inside(nest, i["id"])]
    assert nest.hub.sns.sent == [], titles(nest.hub)
    if first == "page":                                                  # the county's report finds the card made late
        assert len(left) == 1


def urgent(nest, iid):
    return nest.rig.cad.store.one("SELECT at, late FROM incident_page_emergencies WHERE incident_id = ?", (iid,))


def quiet_call(nest):
    """An open non-emergency county call everybody was told of an hour ago."""
    nest.rig.at(0)
    call = feed_event(nest.rig, "A1", WHERE.upper(), ("PCFD",), typ="ALARM/COMM")
    with nest.rig.cad.store.tx() as db:
        db.execute("UPDATE incidents SET emergency = 0 WHERE id = ?", (call,))
    looks(nest, 2)
    new(nest)
    return call


def test_an_old_emergency_page_on_a_non_emergency_call_does_not_sound_and_a_new_one_does(nest):
    call = quiet_call(nest)
    nest.station.outage(65)
    page(nest, 0, stamp=T0 + 40)
    assert urgent(nest, call)["late"] == 1 and urgent(nest, call)["at"] == pytest.approx(T0 + 40)
    looks(nest)
    assert True not in sounds(nest.hub), titles(nest.hub)
    with nest.rig.cad.store.tx() as db:                                  # an emergency page heard now, on the same call
        nest.rig.cad.store.page_emergency(db, call, "STRU", "", nest.rig.clock.t)
    looks(nest)
    assert sounds(nest.hub).count(True) == 1, titles(nest.hub)


def quiet(nest):
    """A non-emergency call typed in now, and told."""
    call = nest.rig.cad.store.create_incident(type="ALARM", subtype="COMM", emergency=False, address="12 Oakmont Lane")
    looks(nest, 2)
    new(nest)
    return call


def test_an_old_emergency_card_folded_into_a_non_emergency_call_does_not_sound(nest):
    nest.station.outage(65)
    old = page(nest, 60 * MIN, ELSEWHERE)
    call = quiet(nest)
    st = nest.rig.cad.store
    with st.tx() as db:
        st._merged(db, old["id"], call, nest.rig.clock.t)
    assert urgent(nest, call)["late"] == 1
    looks(nest)
    assert True not in sounds(nest.hub), titles(nest.hub)


def test_a_late_page_never_hides_a_newer_one_on_the_same_call(nest):
    """(two emergency pages of one call: kept on it, and on a card nested in it)"""
    st, now = nest.rig.cad.store, nest.rig.clock.t
    call = quiet(nest)
    with st.tx() as db:
        st.page_emergency(db, call, "ALARM", "COMM", now - 60 * MIN, True)
    card = st.create_incident(type="STRU", subtype="", emergency=True, address="12 Oakmont Lane")
    with st.tx() as db:
        db.execute("INSERT INTO page_merges (card_id, into_id, ref, offered_at, nested) VALUES (?, ?, 'p9', ?, 1)", (card, call, now))
    got = st.page_emergencies([call])[call]
    assert (got["late"], got["type"]) == (0, "STRU")


def test_another_old_page_still_on_the_call_stays_an_old_one_when_a_card_is_taken_out(nest):
    call = quiet(nest)
    st, now = nest.rig.cad.store, nest.rig.clock.t
    left = {"f": {"type": "ALARM", "subtype": "COMM"}}
    with st.tx() as db:
        st.page_emergency(db, call, "ALARM", "COMM", now - 60 * MIN, True)
        db.execute("INSERT INTO source_reports (source, ref, rank, incident_id, data, first_seen, updated_at) VALUES (?, 'p8', 9, ?, ?, ?, ?)",
                   ("paging", call, json.dumps(left), now, now))
    nest.rig.cad.sources._page_urgency_undone(call, {"type": "ALARM", "subtype": "COMM"}, "p7")
    assert urgent(nest, call)["late"] == 1


def test_an_old_page_taken_out_of_its_call_does_not_sound(nest):
    nest.rig.at(0)
    call = feed_event(nest.rig, "A1", FEED_AT, ("PCFD",), typ="ALARM/COMM")
    looks(nest, 2)
    new(nest)
    nest.station.outage(65)
    old = page(nest, 0, stamp=T0 + 40)["id"]
    looks(nest)
    assert inside(nest, old) == call
    nest.rig.cad.sources._pop(old, "separated")
    looks(nest)
    assert not inside(nest, old) and nest.hub.sns.sent == [], titles(nest.hub)


def test_an_old_card_the_county_takes_does_not_make_its_call_sound(nest):
    """The card first, then the county's call its page joins afterwards (Cad._page_swept)."""
    nest.station.outage(65)
    old = page(nest, 60 * MIN, ELSEWHERE)
    call = quiet(nest)
    nest.rig.cad._page_swept(old, call, {"lines": ["60 Control page 14:31: invented"]})
    assert urgent(nest, call)["late"] == 1
    looks(nest)
    assert True not in sounds(nest.hub), titles(nest.hub)


def test_a_repeat_makes_a_page_as_new_as_the_repeat(nest):
    nest.station.outage(65)
    store = monitor()
    store.on_page("p1", ["Port Chester FD"], parse(say(WHERE)), at=nest.rig.clock.t - 22 * MIN)
    ev = page(nest, 18 * MIN, pid="p2", store=store)                     # (its first reading made no card)
    assert ev["created_at"] == nest.rig.clock.t
    looks(nest)
    assert sounds(nest.hub) == [True]


def test_an_old_page_never_answers_a_phone_ringing_now(nest):
    seen = []
    nest.rig.cad.prealert = type("P", (), {"match": lambda self, inc: seen.append(inc["created_at"])})()
    nest.station.outage(65)
    page(nest, 60 * MIN)
    assert seen == [pytest.approx(nest.rig.clock.t - 60 * MIN)]


def test_an_old_alert_1_page_raises_no_standby(nest, monkeypatch):
    said = []
    monkeypatch.setattr(nest.rig.cad.airport_watch, "standby", lambda *a, **k: said.append(a))
    text = "Port Chester Fire Department, Westchester County Airport, Alert 1. Time out 1431."
    monkeypatch.setattr(nest.rig.cad, "page_type", lambda *a, **k: ("AIRPORT", "ALERT-1", ""), raising=False)
    nest.station.outage(65)
    for pid, ago in (("p1", 60 * MIN), ("p2", 5)):
        nest.rig.cad.from_monitor(monitor().on_page(pid, ["Port Chester FD"], parse(text), at=nest.rig.clock.t - ago))
    assert len(said) == 1


# -- on a real hub ---------------------------------------------------------------------------------------------------------


def test_the_hub_judges_it_from_the_stations_posts(hubs):  # noqa: F811
    h = hubs()
    hub, now = h.app.hub, time.time()
    assert h.app.cad.heard_cut_off(now - 3600, now) is None
    h.app.mdb.put("station_clock", "b1:0|0")                                # (as the hub before this one kept it)
    hub._state(json.dumps({"at": now, "boot_id": "b1", "wall_steps": 0}).encode())
    assert h.app.cad.heard_cut_off(now - 3600, time.time()) == pytest.approx(now - 3600, abs=2)
