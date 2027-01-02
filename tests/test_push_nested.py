"""One card per call (#1228) on a phone, over the real matching code: a page shown inside a county call is that call.
One alert and no second sound, whichever came first; a page taken out as maybe another call is told as its own.
Invented streets."""
from __future__ import annotations

import contextlib
import json
import threading
import time

import pytest

from sizeup.cad import service as cad_service
from sizeup.push import sources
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


def watch_mid_way(nest, monkeypatch) -> list:
    """A watcher that looks (its own thread, as on a hub) as soon as the merge has made its first write."""
    store, started = nest.rig.cad.store, []
    tx = store.tx

    @contextlib.contextmanager
    def seen():
        with tx() as db:
            yield db
        if not started:
            started.append(threading.Thread(target=nest.hub.tick))
            started[0].start()
            started[0].join(0.3)
            started.append(started[0].is_alive())
    monkeypatch.setattr(store, "tx", seen)
    return started


@pytest.mark.parametrize("how", ["a person merges it", "read again, it is proven the call"])
def test_a_nested_page_merged_into_its_call_sends_no_second_alert(nest, monkeypatch, how):
    call = nest.county()
    nest.look()
    page = nest.page()
    nest.look()
    assert inside(nest, page) == call and sounds(nest.hub) == [True]
    sources = nest.rig.cad.sources
    started = watch_mid_way(nest, monkeypatch)
    if how == "a person merges it":
        sources.merge_page(page, call, "Lt. Test", nested=True)
    else:
        rep = nest.rig.cad.store.one("SELECT * FROM source_reports WHERE source = 'paging' AND incident_id = ?", (page,))
        data = json.loads(rep["data"])
        got = sources.rematch_page(rep["ref"], page, data["at"], FEED_AT, data["units"], data)
        assert got == ("attached", call)
    started[0].join(5)
    assert started[1] is True                      # the watcher waited: it never reads the page half moved
    for _ in range(3):
        nest.look()
    assert nest.rig.cad.store.incident(page)["status"] == "dismissed"
    assert sounds(nest.hub).count(True) == 1 and "Cancelled" not in titles(nest.hub), titles(nest.hub)


# -- what is new goes at once (#1764) ------------------------------------------------------------------------------

@contextlib.contextmanager
def looking_at_every_commit(nest):
    """The watcher's first look as soon as it can after each commit, on a thread of its own, as on a hub."""
    svc, woken, stop = nest.hub.svc, threading.Event(), threading.Event()

    def run():
        while not stop.is_set():
            if woken.wait(0.05):
                woken.clear()
                svc._first()
    nest.rig.cad.store.db.watch = (sources.WATCHED, woken.set)
    t = threading.Thread(target=run, daemon=True)
    t.start()
    try:
        yield
        while woken.is_set():
            time.sleep(0.01)
    finally:
        stop.set()
        t.join(60)


@pytest.mark.parametrize("first", ["page", "county"])
def test_a_page_and_its_county_call_in_one_burst_are_one_notification(nest, first):
    with looking_at_every_commit(nest):
        for what in (("page", "county") if first == "page" else ("county", "page")):
            getattr(nest, what)()
            time.sleep(0.1)
    for _ in range(5):
        nest.look()
    sent = nest.hub.sns.sent
    assert sum("sound" in p["aps"] for _, p, _ in sent) == 1
    assert len({a["AWS.SNS.MOBILE.APNS.COLLAPSE_ID"] for *_, a in sent}) == 1
    assert not nest.hub.svc.problem


def test_an_upgrade_pages_card_says_upgrade_at_its_first_send(nest, monkeypatch):
    real, looks = cad_service.Cad._page_upgraded, []

    def upgraded(self, *a, **kw):
        nest.hub.svc._first()
        looks.append(len(nest.hub.sns.sent))
        return real(self, *a, **kw)
    monkeypatch.setattr(cad_service.Cad, "_page_upgraded", upgraded)
    nest.rig.page("p1", "Port Chester Fire Department, this is an upgrade of your last alarm, full department response "
                        "to 47 Dummerford Avenue for a structure fire. Time out 1431.")
    nest.hub.svc._first()
    assert looks == [0]
    assert nest.hub.sns.sent[0][1]["aps"]["alert"]["title"].startswith("Upgrade: ")
