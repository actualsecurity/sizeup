"""A page that got here long after it was heard (#1594: a station cut off from the hub, its backlog): its card is made and
dated when it was heard, and no phone is told of a new dispatch. test_push's phone and fake SNS over the real matching
code; the invented streets of test_page_nest."""
from __future__ import annotations

import pytest

from sizeup.cad import service
from sizeup.dispatch import parse
from sizeup.incidents import IncidentStore
from tests.test_incident_sources import T0
from tests.test_page_nest import say, streets  # noqa: F401 - the invented street map
from tests.test_push import sounds, titles
from tests.test_push_nested import WHERE, Nest, inside
from tests.test_street_only import feed_event

MIN = 60.0
ELSEWHERE = "9 Sampleford Avenue"


@pytest.fixture
def nest(tmp_path):
    return Nest(tmp_path)


def page(n, ago: float, where=WHERE, tail="commercial alarm", pid="p1", stamp: float | None = None):
    """A page heard `ago` seconds ago reaches the hub now (stamp: its time as the station wrote it)."""
    monitor = IncidentStore({"Port Chester FD", "Rye Brook FD"}, geocode=lambda d: None)
    at = n.rig.clock.t - ago if stamp is None else stamp
    return n.rig.cad.from_monitor(monitor.on_page(pid, ["Port Chester FD"], parse(say(where, tail)), at=at))


def looks(n, times=4):
    for _ in range(times):
        n.look()


def told(n, iid) -> list[str]:
    return [e["text"] for e in n.rig.cad.store.q("SELECT text FROM events WHERE incident_id = ? AND text LIKE '%first seen%'", (iid,))]


@pytest.mark.parametrize("ago", [21 * MIN, 70 * MIN, 26 * 3600])
def test_an_old_page_makes_its_card_dated_when_heard_and_alerts_nobody(nest, ago):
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
    ev = page(nest, ago)
    assert ev["created_at"] == nest.rig.clock.t and told(nest, ev["id"]) == []
    looks(nest)
    assert sounds(nest.hub) == [True]


def test_only_the_new_one_of_a_backlog_alerts(nest):
    old = page(nest, 60 * MIN, pid="p1")
    new = page(nest, 10, ELSEWHERE, pid="p2")
    looks(nest)
    assert old["id"] != new["id"] and sounds(nest.hub) == [True]
    assert nest.hub.svc.store.one("SELECT skipped FROM push_alerts WHERE id = ?", (f"dispatch:{new['id']}",))["skipped"] == ""


# -- a station's clock that is wrong: a new page is never taken for an old one -------------------------------------------


def test_a_station_whose_clock_is_behind(nest):
    nest.rig.cad.station_skew, nest.rig.cad.station_clock_known = lambda: 40 * MIN, lambda: True
    ev = page(nest, 40 * MIN + 5)                                        # just heard; its clock says 40 minutes ago
    assert ev["created_at"] == nest.rig.clock.t
    looks(nest)
    assert sounds(nest.hub) == [True]


def test_a_late_page_of_a_station_whose_clock_is_ahead_is_dated_by_our_clock(nest):
    nest.rig.cad.station_skew, nest.rig.cad.station_clock_known = lambda: -30 * MIN, lambda: True
    heard = nest.rig.clock.t - 45 * MIN
    ev = page(nest, 0, stamp=heard + 30 * MIN)
    assert ev["created_at"] == pytest.approx(heard)
    looks(nest)
    assert nest.hub.sns.sent == []


@pytest.mark.parametrize("why", ["not compared yet", "years off", "trouble"])
def test_a_time_that_cannot_be_trusted_alerts(nest, why):
    cad, ago = nest.rig.cad, 60 * MIN
    if why == "not compared yet":
        cad.station_skew, cad.station_clock_known = lambda: 0.0, lambda: False
    elif why == "years off":
        ago = service.PAGE_LATE_MAX_S + 60
    else:
        cad.station_skew = lambda: 1 / 0
    ev = page(nest, ago)
    assert ev["created_at"] == nest.rig.clock.t
    looks(nest)
    assert sounds(nest.hub) == [True]


# -- with the county's call ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("first", ["page", "county"])
def test_an_old_page_and_its_old_county_call_are_silent(nest, first):
    nest.rig.at(65 * MIN)                                                # both dispatched at T0, both here an hour later
    steps = {"page": lambda: page(nest, 0, stamp=T0 + 40), "county": lambda: feed_event(nest.rig, "A1", WHERE.upper(), ("PCFD",),
                                                                                        typ="ALARM/COMM")}
    for name in (first, "county" if first == "page" else "page"):
        steps[name]()
        looks(nest, 2)
    left = [i for i in nest.rig.incidents() if i["status"] != "dismissed" and not inside(nest, i["id"])]
    assert nest.hub.sns.sent == [], titles(nest.hub)
    if first == "page":                                                  # the county's report finds the card made late
        assert len(left) == 1


@pytest.mark.parametrize("first", ["page", "county"])
def test_an_old_emergency_page_on_an_old_non_emergency_call_is_silent(nest, first):
    nest.rig.at(65 * MIN)
    steps = {"page": lambda: page(nest, 0, tail="structure fire", stamp=T0 + 40),
             "county": lambda: feed_event(nest.rig, "A1", WHERE.upper(), ("PCFD",), typ="SERVICE")}
    for name in (first, "county" if first == "page" else "page"):
        steps[name]()
        looks(nest, 2)
    looks(nest)
    assert True not in sounds(nest.hub), titles(nest.hub)


def test_an_old_page_never_answers_a_phone_ringing_now(nest):
    seen = []
    nest.rig.cad.prealert = type("P", (), {"match": lambda self, inc: seen.append(inc["created_at"])})()
    page(nest, 60 * MIN)
    assert seen == [pytest.approx(nest.rig.clock.t - 60 * MIN)]
