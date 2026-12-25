"""One card per call (#1228) on a phone, over the real matching code: a page shown inside a county call is that call.
One alert and no second sound, whichever came first; a page taken out as maybe another call is told as its own.
Invented streets."""
from __future__ import annotations

import pytest

from tests.test_incident_sources import T0, Rig
from tests.test_page_nest import FEED_AT, say, streets  # noqa: F401 - the invented street map
from tests.test_street_only import feed_event
from tests.test_push import Hub, sounds, titles

WHERE = "47 Dummerford Avenue"


class Nest:
    """test_push's phone and fake SNS, on test_incident_sources' county feed and page decoder."""

    def __init__(self, tmp_path):
        self.rig = Rig(tmp_path / "rig")
        self.hub = Hub(tmp_path / "push", cad=self.rig.cad, clock=self.rig.clock)
        self.hub.phone()
        self.rig.clock.t += 1

    def look(self, dt: float = 1):
        self.rig.clock.t += dt
        self.hub.tick()

    def county(self, typ="ALARM/COMM"):
        return feed_event(self.rig, "A1", FEED_AT, ("PCFD",), typ=typ)

    def page(self, tail="commercial alarm"):
        return self.rig.page("p1", say(WHERE, tail))["id"]


    def critical(self) -> int:
        return sum(p["aps"]["interruption-level"] == "critical" for _, p, _ in self.hub.sns.sent)


@pytest.fixture
def nest(tmp_path):
    return Nest(tmp_path)


def inside(n, page) -> int:
    row = n.rig.cad.store.one("SELECT into_id FROM page_merges WHERE card_id = ? AND nested = 1", (page,))
    return row["into_id"] if row else 0


def test_a_page_nested_into_a_call_that_alerted_adds_no_alert_and_no_sound(nest):
    call = nest.county()
    nest.look()
    page = nest.page()
    for _ in range(3):
        nest.look()
    assert inside(nest, page) == call
    assert sounds(nest.hub) == [True], titles(nest.hub)


def test_a_county_call_that_takes_in_a_page_that_alerted_does_not_sound_again(nest):
    page = nest.page()
    nest.look()
    assert sounds(nest.hub) == [True]
    call = nest.county()
    for _ in range(3):
        nest.look()
    assert inside(nest, page) == call
    assert sounds(nest.hub).count(True) == 1 and "Cancelled" not in titles(nest.hub), titles(nest.hub)


def test_a_look_between_the_pages_card_and_its_nesting_sends_nothing_of_its_own(nest, monkeypatch):
    nest.county()
    nest.look()
    real = nest.rig.cad.sources.created_by_page

    def looked_first(*a, **kw):
        nest.look(0)
        return real(*a, **kw)

    monkeypatch.setattr(nest.rig.cad.sources, "created_by_page", looked_first)
    nest.page()
    nest.look()
    assert sounds(nest.hub) == [True], titles(nest.hub)


def test_an_emergency_page_nested_in_a_non_emergency_call_sounds_critically_once(nest):
    call = nest.county()
    with nest.rig.cad.store.tx() as db:
        db.execute("UPDATE incidents SET emergency = 0 WHERE id = ?", (call,))
    nest.look()
    assert nest.critical() == 0
    page = nest.page()
    for _ in range(3):
        nest.look()
    assert inside(nest, page) == call and nest.critical() == 1 and len(nest.hub.sns.sent) == 2, titles(nest.hub)


def test_a_page_taken_out_as_maybe_another_call_is_told_as_its_own(nest):
    nest.county()
    page = nest.page()
    nest.look()
    before = sounds(nest.hub).count(True)
    feed_event(nest.rig, "A2", "47 PATTERNWOOD AVE", ("PCFD",), typ="ALARM/RESD", dt=75)     # a second it could be
    for _ in range(3):
        nest.look()
    assert not inside(nest, page)
    assert sounds(nest.hub).count(True) == before + 2, titles(nest.hub)     # the new county call, and the page


def test_a_page_taken_out_because_its_call_is_over_makes_no_new_alert(nest):
    nest.county()
    page = nest.page()
    nest.look()
    nest.rig.feed.events.clear()
    nest.rig.feed.put("A1", type="ALARM/COMM", location=FEED_AT, units=("PCFD",),
                      times={"dispatched": T0, "in_service": T0 + 200})
    nest.rig.at(200)
    nest.rig.poll()
    for _ in range(3):
        nest.look()
    assert not inside(nest, page)
    assert sounds(nest.hub).count(True) == 1, titles(nest.hub)
