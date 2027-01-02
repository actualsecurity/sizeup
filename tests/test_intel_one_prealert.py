"""One job, one pre-alert (#1759): a job that is two categories raises one intel event, led by the most serious.

Synthetic only (this repository is public): invented streets and radio text, fake talkers; the tests' own clock."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from sizeup.intel import rules as rules_mod
from sizeup.intel.engine import IntelEngine, LiveSink
from sizeup.intel.events import SqlEvents
from sizeup.intel.model import Event, Place
from sizeup.intel.policy import join_kind
from sizeup.push import sources as push_sources
from tests.test_intel import Clock, engine, example_locate, row

BOTH = "respond to 100 Example Ave, barricaded subject, emotionally disturbed"
EDP = "respond to 100 Example Ave for an emotionally disturbed male"
BARRICADE = "barricaded subject at 100 Example Ave"


def kinds(ev):
    return [ev.category, *ev.also]


def pushed(sink):
    return [d for _e, d in sink.pushes if d.would_push]


def only(e):
    [ev] = e.events.all()
    return ev


def test_one_transmission_that_is_two_kinds_raises_one_led_by_the_more_serious():
    e, sink = engine()
    e.feed(row("t1", BOTH, 1000))
    ev = only(e)
    assert kinds(ev) == ["barricade", "edp"] and ev.priority == 5
    [d] = pushed(sink)
    assert d.message["title"] == "PD · Barricade · EDP · Port Chester"
    assert {h.category: h.event_id for h in sink.hits if h.category != "*"} == {"barricade": ev.id, "edp": ev.id}
    score = ev.what_score
    e.feed(row("t1", BOTH, 1000))                       # again: nothing changes
    assert only(e).what_score == score and len(pushed(sink)) == 1
    # the kinds of one transmission never raise each other: the score is the lead's own
    alone, _s = engine()
    alone.feed(row("t1", "respond to 100 Example Ave, barricaded subject", 1000))
    assert score == only(alone).what_score


def test_a_later_more_serious_kind_takes_the_lead_and_alerts_once():
    clock = Clock()
    e, sink = engine(clock=clock)
    e.feed(row("t1", EDP, 1000))
    first = only(e)
    assert kinds(first) == ["edp"]
    clock.t = 1070
    e.feed(row("t2", BARRICADE, 1060))                  # within repush_min: a kind rising alerts all the same
    ev = only(e)
    assert ev.id == first.id and kinds(ev) == ["barricade", "edp"] and ev.priority == 5
    assert [d.message["title"] for d in pushed(sink)][1] == "PD · Barricade · EDP · Port Chester"
    clock.t = 1100
    e.feed(row("t3", BARRICADE, 1090))
    assert len(pushed(sink)) == 2 and len(e.events.all()) == 1


def test_a_later_less_serious_kind_adds_its_word_silently():
    clock = Clock()
    e, sink = engine(clock=clock)
    e.feed(row("t1", BARRICADE, 1000))
    before = only(e)
    score, level = before.what_score, before.level
    clock.t = 1070
    e.feed(row("t2", EDP, 1060))
    ev = only(e)
    assert kinds(ev) == ["barricade", "edp"] and (ev.what_score, ev.level, ev.priority) == (score, level, 5)
    assert len(pushed(sink)) == 1 and sink.events[-1][1] == "updated"


@pytest.mark.parametrize("second", [
    "respond to Sample St and Test Rd for an emotionally disturbed male",        # another place
    "emotionally disturbed male, respond to the high school",                    # a fresh dispatch, place unknown
    "another call, emotionally disturbed male",
    "emotionally disturbed male when you clear",
])
def test_another_job_stays_its_own_event_and_pushes(second):
    clock = Clock()
    e, sink = engine(clock=clock)
    e.feed(row("t1", BARRICADE, 1000))
    clock.t = 1070
    e.feed(row("t2", second, 1060))
    assert sorted(kinds(x) for x in e.events.all()) == [["barricade"], ["edp"]] and len(pushed(sink)) == 2


def test_two_places_in_one_transmission_stay_two_events():
    e, _sink = engine()
    e.feed(row("t1", "barricaded subject at 100 Example Ave. Emotionally disturbed male at Sample St and Test Rd", 1000))
    assert len(e.events.all()) == 2 and not any(x.also for x in e.events.all())


def test_a_kind_that_would_push_is_never_swallowed_by_a_held_one():
    clock = Clock()
    # the barricade only logs (an admin's setting): the EDP on the same job still pushes, on its own event
    e, sink = engine(settings={"intel_packs": {"police": {"categories": {"barricade": {"mode": "log"}}}}}, clock=clock)
    e.feed(row("t1", BOTH, 1000))
    assert sorted(kinds(x) for x in e.events.all()) == [["barricade"], ["edp"]]
    assert [d.message["title"] for d in pushed(sink)] == ["PD · EDP · Port Chester"]


def test_a_shadow_kind_never_joins():
    e, sink = engine(settings={"intel_packs": {"police": {"categories": {"edp": {"mode": "shadow"}}}}})
    e.feed(row("t1", BOTH, 1000))
    assert sorted(kinds(x) for x in e.events.all()) == [["barricade"], ["edp"]]
    assert pushed(sink)[0].message["title"] == "PD · Barricade · Port Chester"


def test_a_safety_kind_that_joined_keeps_a_nameless_disregard_from_ending_it():
    e, _sink = engine()
    e.feed(row("t1", BOTH, 1000))
    e.feed(row("t2", "disregard", 1030))
    assert only(e).status == "open" and only(e).note == "possibly cancelled"


def test_a_retext_that_drops_the_lead_leaves_the_kind_still_said():
    e, _sink = engine()
    e.feed(row("t1", BOTH, 1000))
    e.feed(row("t1", EDP, 1000))
    ev = only(e)
    assert kinds(ev) == ["edp"] and ev.status == "open" and ev.priority == 3 and ev.note != "source withdrawn"


def test_independent_sources_combine_one_source_does_not():
    ev = Event(category="train", source_key="mta:alerts", what_score=0.5, priority=3, first_at=1000.0)
    join_kind(ev, "barricade", 0.6, 5, "p25:mrrs:9211", 1010.0, lead=True)
    assert (ev.category, ev.also, ev.priority) == ("barricade", ["train"], 5)
    assert ev.what_score == pytest.approx(0.8) and ev.level == "high"
    join_kind(ev, "edp", 0.9, 3, "p25:mrrs:9211", 1010.0)          # the radio's second kind: no raise
    assert ev.what_score == pytest.approx(0.8) and ev.also == ["train", "edp"]
    assert ev.parts["train"] == {"score": 0.5, "priority": 3, "source": "mta:alerts", "at": 1000.0}


# -- the store, the app's list and the phones --------------------------------------------------------------------------

def test_the_store_keeps_the_kinds_and_the_app_and_phone_have_one_row(tmp_path):
    from sizeup.api.v1.prealerts import intel_row, intel_words
    from tests.test_cad import make_cad
    clock = Clock()
    cad = make_cad(tmp_path, clock=clock)
    e = IntelEngine(settings={}, events=SqlEvents(cad.store), locate=example_locate, thread=False, clock=clock,
                    store=cad.store)
    e.sink = LiveSink(e)
    e.feed(row("t1", EDP, 1000))
    cad.intel = e
    [a] = push_sources.radio(cad, clock(), 0)
    clock.t = 1070
    e.feed(row("t2", BARRICADE, 1060))
    [ev] = e.events.open_events()
    assert kinds(ev) == ["barricade", "edp"] and ev.parts["edp"]["score"] > 0
    assert e.events.bound("t1", "police", "edp") and e.events.bound("t2", "police", "barricade")
    [r] = e.events.told(0, 10)
    pack = e.pack(r["pack"])
    name, what = intel_words(pack, r)
    got = intel_row(r, name, what, r["status"], None, None, None, ["EDP"])
    assert (got["id"], got["kind"], got["also"]) == (f"radio:{ev.id}", "barricade", ["edp"])
    assert got["title"] == "PD · Barricade · EDP · Port Chester"


def test_an_older_table_gets_the_columns(tmp_path):
    from tests.test_cad import make_cad
    cad = make_cad(tmp_path)
    SqlEvents(cad.store)
    for c in ("also", "parts"):
        cad.store.db.execute(f"ALTER TABLE intel_events DROP COLUMN {c}")
    ev = SqlEvents(cad.store).save(Event(pack="police", category="edp", status="open"))
    assert SqlEvents(cad.store).get(ev.id).also == []


def test_through_the_push_service_one_alert_sounds_again_only_for_a_more_serious_kind(tmp_path):
    from sizeup.push import service
    from tests.test_push import Hub
    hub = Hub(tmp_path)
    clock, cad = hub.clock, hub.cad
    e = IntelEngine(settings={}, events=SqlEvents(cad.store), locate=example_locate, thread=False, clock=clock,
                    store=cad.store)
    e.sink, cad.intel = LiveSink(e), e
    e.sink.push = lambda ev, d: True                   # ntfy took it (no notifier here)
    hub.phone("d1", "lee@example.org")
    hub.svc.set_choices("lee@example.org", {**service.DEFAULT_CHOICES, "radio": "ordinary"})

    def say(tid, text, api=False):
        clock.t += service.QUIET_AFTER_LOUD_S + 1
        e.feed(row(tid, text, clock.t - 5))
        hub.tick()
        return [(p["sizeup"]["id"], p["aps"]["alert"]["title"], "sound" in p["aps"]) for _e, p, _a in hub.sns.sent]

    try:
        [(alert, title, sound)] = say("t1", EDP)
        assert sound and title == "PD · EDP · Port Chester"
        sent = say("t2", BARRICADE)                     # more serious: the same notification, one more sound
        assert sent[1:] == [(alert, "PD · Barricade · EDP · Port Chester", True)]
        assert len(say("t3", BARRICADE)) == 2
        [ev] = e.events.open_events()
        assert alert == f"radio:{ev.id}"
        # a less serious kind on an open one: its words change silently
        other = say("t4", "barricaded subject at Sample St and Test Rd")[-1]
        assert other[0] != alert
        n = len(hub.sns.sent)
        after = say("t5", "emotionally disturbed male at Sample St and Test Rd")
        assert after[n:] == [(other[0], "PD · Barricade · EDP · Rye", False)]
        assert len(hub.svc.store.q("SELECT id FROM push_alerts WHERE kind = 'radio'")) == 2
    finally:
        hub.svc.store.close()


def test_the_api_lists_one_row_that_keeps_its_id(tmp_path):
    from sizeup.api.v1.prealerts import Prealerts
    from tests.test_cad import make_cad
    clock = Clock()
    cad = make_cad(tmp_path, clock=clock)
    e = IntelEngine(settings={}, events=SqlEvents(cad.store), locate=example_locate, thread=False, clock=clock,
                    store=cad.store)
    e.sink, cad.intel = LiveSink(e), e
    api = Prealerts(cad, clock, lambda m: None)
    e.feed(row("t1", EDP, 1000))
    [before] = api.build()[0].rows
    assert before["kind"] == "edp" and "also" not in before
    clock.t = 1070
    e.feed(row("t2", BARRICADE, 1060))
    [after] = api.build()[0].rows
    assert (after["id"], after["kind"], after["also"]) == (before["id"], "barricade", ["edp"])
    assert after["title"] == "PD · Barricade · EDP · Port Chester" and after["rev"] != before["rev"]
