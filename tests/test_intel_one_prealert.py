"""One job, one pre-alert (#1759): a job that is two categories raises one intel event, led by the most serious.

Synthetic only (this repository is public): invented streets and radio text, fake talkers; the tests' own clock."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from sizeup.intel import rules as rules_mod
from sizeup.intel.engine import IntelEngine, LiveSink, RecordingSink, _defers
from sizeup.intel.events import SqlEvents
from sizeup.intel.model import Event, Place
from sizeup.intel.policy import join_kind
from sizeup.push import sources as push_sources
from tests.test_intel import Clock, engine, example_locate, row

BOTH = "respond to 100 Example Ave, barricaded subject, emotionally disturbed"
EDP = "respond to 100 Example Ave for an emotionally disturbed male"
BARRICADE = "barricaded subject at 100 Example Ave"
EDP_HERE = "emotionally disturbed male at 100 Example Ave"     # no "respond": the same job, not a new dispatch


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


def test_a_later_less_serious_kind_at_the_same_place_alerts_once_at_its_own_priority():
    clock = Clock()
    e, sink = engine(clock=clock)
    e.feed(row("t1", BARRICADE, 1000))
    first = only(e)
    score, level = first.what_score, first.level
    clock.t = 1070
    e.feed(row("t2", EDP_HERE, 1060))                        # within repush_min: all the same
    ev = only(e)
    assert ev.id == first.id and kinds(ev) == ["barricade", "edp"] and (ev.what_score, ev.level, ev.priority) == (score, level, 5)
    d = pushed(sink)[-1]
    assert len(pushed(sink)) == 2 and d.priority == d.message["priority"] == 3
    assert d.message["title"] == "PD · Barricade · EDP · Port Chester"
    clock.t = 1100
    e.feed(row("t3", EDP_HERE, 1090))                        # heard again: no further alert
    assert len(pushed(sink)) == 2 and len(e.events.all()) == 1


def test_a_later_kind_that_would_not_push_only_adds_its_word():
    clock = Clock()
    e, sink = engine(settings={"intel_packs": {"police": {"categories": {"edp": {"mode": "log"}}}}}, clock=clock)
    e.feed(row("t1", BARRICADE, 1000))
    clock.t = 1070
    e.feed(row("t2", EDP_HERE, 1060))
    assert kinds(only(e)) == ["barricade", "edp"] and len(pushed(sink)) == 1


@pytest.mark.parametrize("first, second, kind", [
    (BARRICADE, "shots fired at 100 Example Ave", "weapons"),
    (f"car 3, {BARRICADE}", "car 3, officer down", "officer"),
    (BARRICADE, "officer down", "officer"),
    (f"car 3, {BARRICADE}", "car 3, smoke showing", "fire_report"),
    (BARRICADE, "smoke showing", "fire_report"),
    (BARRICADE, "smoke showing at 100 Example Ave", "fire_report"),
    (f"car 3, {BARRICADE}", "car 3, emotionally disturbed male", "edp"),
])
def test_after_a_pushed_barricade_the_next_thing_heard_still_alerts(first, second, kind):
    clock = Clock()
    e, sink = engine(clock=clock)
    e.feed(row("t1", first, 1000))
    clock.t = 1070
    e.feed(row("t2", second, 1060))
    assert len(pushed(sink)) == 2
    assert any(kind in kinds(x) for x in e.events.all())


def test_a_second_job_beside_an_open_one_of_both_kinds_raises_and_pushes():
    clock = Clock()
    e, sink = engine(clock=clock)
    e.feed(row("t1", BOTH, 1000))
    clock.t = 1070
    e.feed(row("t2", "barricaded subject at 100 Example Ave. Also respond to Sample St and Test Rd for an "
                     "emotionally disturbed male", 1060))
    assert sorted(kinds(x) for x in e.events.all()) == [["barricade", "edp"], ["edp"]]
    assert len(pushed(sink)) == 2 and "EDP" in pushed(sink)[-1].message["title"]


@pytest.mark.parametrize("second", ["male with a gun at 30 Test Avenue", "male being assaulted at 30 Test Avenue"])
def test_a_kind_that_is_not_the_fds_never_goes_out_as_its_fyi(second):
    from tests.test_intel_fd_present import NOW, SCHOOL, inc
    from tests.test_intel_fd_present import engine as fd_engine
    e, sink = fd_engine(inc(n=42, label="30 Test Ave", dlat=0.02, typ="ALARM", fd="dispatched"))
    e.feed(row("t1", f"{SCHOOL}, an employee is still inside", NOW))
    assert pushed(sink)[-1].message["title"].startswith("FYI · ")
    e.clock.t = NOW + 70
    e.feed(row("t2", second, NOW + 60))
    ev = only(e)
    d = pushed(sink)[-1]
    assert len(pushed(sink)) == 2 and ev.fd == "" and ev.category in ("weapons", "dispute")
    assert not d.message["title"].startswith("FYI") and "FD " not in d.message["body"]
    assert d.priority == ev.priority == (5 if ev.category == "weapons" else 3)


@pytest.mark.parametrize("second", ["shots fired at 100 Example Ave",
                                    "emotionally disturbed male at 100 Example Ave"])
def test_a_new_kind_heard_after_a_nameless_disregard_clears_possibly_cancelled(second):
    clock = Clock()
    e, sink = engine(clock=clock)
    e.feed(row("t1", BARRICADE, 1000))
    clock.t = 1040
    e.feed(row("t2", "disregard", 1030))
    assert only(e).note == "possibly cancelled"
    clock.t = 1070
    e.feed(row("t3", second, 1060))
    assert only(e).note != "possibly cancelled" and len(pushed(sink)) == 2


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


@pytest.mark.parametrize("old_table", [False, True])
def test_after_a_restart_a_new_kind_still_alerts_once(tmp_path, old_table):
    from tests.test_cad import make_cad
    clock = Clock()
    cad = make_cad(tmp_path, clock=clock)

    def start():
        sink = RecordingSink()
        return IntelEngine(settings={}, events=SqlEvents(cad.store), locate=example_locate, thread=False, clock=clock,
                           sink=sink, store=cad.store), sink
    e, sink = start()
    e.feed(row("t1", BARRICADE, 1000))
    [first] = e.events.open_events()
    assert len(pushed(sink)) == 1
    if old_table:                                       # a row written before the new columns
        for c in ("also", "parts"):
            cad.store.db.execute(f"ALTER TABLE intel_events DROP COLUMN {c}")
    e, sink = start()
    clock.t = 1070
    e.feed(row("t2", "shots fired at 100 Example Ave", 1060))
    [ev] = e.events.open_events()
    assert ev.id == first.id and kinds(ev) == ["barricade", "weapons"] and len(pushed(sink)) == 1
    e, sink = start()
    clock.t = 1100
    e.feed(row("t3", "shots fired at 100 Example Ave", 1090))
    e.feed(row("t4", BARRICADE, 1095))
    assert pushed(sink) == []


# -- every pair of pushing kinds --------------------------------------------------------------------------------------

# words that push each police kind on its own (the rules' own phrases)
PHRASE = {"weapons": "shots fired", "officer": "officer down", "barricade": "barricaded subject",
          "water_rescue": "person in the water", "fire_report": "smoke showing",
          "fire_call": "smell of smoke, notify the fd", "mva_injury": "accident with injuries", "hazmat": "odor of gas",
          "wires_down": "wires down", "pursuit": "in pursuit", "edp": "emotionally disturbed male",
          "dispute": "male being assaulted", "assault": "caller states i was assaulted", "alarm": "fire alarm activation"}
FIRE_PAIR = {"fire_report", "fire_call"}             # one is the other (defer_to): never a second alert, as before


# pd.assault stays silent beside "officer down" and an assault in progress: these two pairs are built otherwise
TOGETHER = {("assault", "officer"): "officer needs help at 100 Example Ave, the victim was punched, caller states i was assaulted",
            ("assault", "dispute"): "domestic has turned physical at 100 Example Ave, caller states i was assaulted"}


def two_streets(text, scope):
    if "200 sample" in text.lower():
        return Place("address", 41.05, -73.61, 25.0, "200 Sample St, Port Chester", "Port Chester", True, 0.9)
    return example_locate(text, scope)


def pair_engine(clock):
    e, sink = engine(clock=clock, locate=two_streets)
    e.policy.cfg.update(per_hour=100, per_category_hour=100)
    return e, sink


def test_the_phrases_are_every_pushing_police_kind():
    e, _sink = engine()
    pack = e.pack("police")
    assert set(PHRASE) == {k for k in pack.categories if pack.category(k).get("mode") == "push"}


@pytest.mark.parametrize("where", [" at 100 Example Ave", " at 200 Sample St", ""])
def test_every_kind_after_every_other_still_alerts(where):
    silent = []
    for a in PHRASE:
        for b in PHRASE:
            if a == b:
                continue
            clock = Clock()
            e, sink = pair_engine(clock)
            e.feed(row("t1", f"{PHRASE[a]} at 100 Example Ave", 1000))
            n = len(pushed(sink))
            clock.t = 1070
            e.feed(row("t2", PHRASE[b] + where, 1060))
            if not (n == 1 and len(pushed(sink)) == 2):
                silent.append((a, b))
    # a burning smell with no place is held for one, and one job's fire is not raised twice: both as before
    expect = {(a, b) for a in PHRASE for b in PHRASE
              if a != b and ((b == "fire_call" and where == "") or ({a, b} == FIRE_PAIR and where != " at 200 Sample St"))}
    assert set(silent) == expect


def test_every_pair_in_one_transmission_is_one_alert_naming_both():
    wrong = []
    for a in PHRASE:
        for b in PHRASE:
            if a >= b:
                continue
            e, sink = pair_engine(Clock())
            e.feed(row("t1", TOGETHER.get((a, b)) or f"{PHRASE[a]} at 100 Example Ave, {PHRASE[b]}", 1000))
            pack = e.pack("police")
            # a kind that defers to the other (the pack's own pairs) is not named: one call, as before
            names = [pack.category(k)["label"] for k, o in ((a, b), (b, a))
                     if o not in _defers(pack, k)]
            got = [d.message["title"] for d in pushed(sink)]
            if len(got) != 1 or len(e.events.all()) != 1 or not all(n in got[0] for n in names):
                wrong.append((a, b, got))
    assert wrong == []


def test_an_older_table_gets_the_columns(tmp_path):
    from tests.test_cad import make_cad
    cad = make_cad(tmp_path)
    SqlEvents(cad.store)
    for c in ("also", "parts"):
        cad.store.db.execute(f"ALTER TABLE intel_events DROP COLUMN {c}")
    ev = SqlEvents(cad.store).save(Event(pack="police", category="edp", status="open"))
    assert SqlEvents(cad.store).get(ev.id).also == []


def test_through_the_push_service_one_alert_sounds_once_more_for_each_new_kind(tmp_path):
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
        # a less serious kind on an open one: the same notification, one more sound; heard again, none
        other = say("t4", "barricaded subject at Sample St and Test Rd")[-1]
        assert other[0] != alert
        n = len(hub.sns.sent)
        after = say("t5", "emotionally disturbed male at Sample St and Test Rd")
        assert after[n:] == [(other[0], "PD · Barricade · EDP · Rye", True)]
        assert len(say("t6", "emotionally disturbed male at Sample St and Test Rd")) == len(after)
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


# -- re-reads, kinds built over two transmissions, kinds heard again ---------------------------------------------------

AT_100, AT_SAMPLE = " at 100 Example Ave", " at Sample St and Test Rd"


@pytest.mark.parametrize("first, again, kind, street", [
    ("barricaded subject" + AT_100, "officer needs help" + AT_100, "officer", "100 Example"),
    ("shots fired" + AT_100, "officer needs help" + AT_SAMPLE, "officer", "Sample St"),
    ("barricaded subject" + AT_100, "barricaded subject" + AT_100 + ", shots fired", "weapons", "100 Example"),
])
def test_a_re_read_that_adds_or_changes_a_kind_alerts_where_it_says(first, again, kind, street):
    clock = Clock()
    e, sink = engine(clock=clock)
    e.feed(row("t1", first, 1000))
    e.feed(row("t1", again, 1000))
    assert len(pushed(sink)) == 2
    [d] = pushed(sink)[1:]
    assert street in d.message["body"]
    [ev] = [x for x in e.events.open_events() if kind in kinds(x)]
    assert street in ev.label_full
    e.feed(row("t1", again, 1000))                      # the same text again: nothing
    assert len(pushed(sink)) == 2


def test_a_kind_built_from_two_transmissions_alerts_beside_an_open_event():
    clock = Clock()
    e, sink = engine(clock=clock)
    e.feed(row("t1", BARRICADE, 1000))
    clock.t = 1050
    e.feed(row("t2", "there is a burning smell" + AT_100, 1040))
    assert len(pushed(sink)) == 1
    clock.t = 1070
    e.feed(row("t3", "notify the fire department to 100 Example Ave", 1060))
    assert len(pushed(sink)) == 2 and any("fire_call" in kinds(x) for x in e.events.open_events())


@pytest.mark.parametrize("again", [EDP_HERE, BARRICADE])
def test_a_kind_heard_again_long_after_alerts_though_other_talk_kept_the_event_open(again):
    clock = Clock()
    e, sink = engine(clock=clock)
    e.feed(row("t1", BARRICADE, 1000))
    clock.t = 1070
    e.feed(row("t2", EDP_HERE, 1060))
    keep = EDP_HERE if again == BARRICADE else BARRICADE
    for i in range(1, 5):                               # only the other kind is heard, ten minutes apart
        clock.t = 1070 + 600 * i
        e.feed(row(f"k{i}", keep, clock.t - 5))
    n = len(pushed(sink))
    assert n == 2 and len(e.events.open_events()) == 1
    clock.t += 60
    e.feed(row("l", again, clock.t - 5))
    assert len(pushed(sink)) == n + 1
    clock.t += 60
    e.feed(row("m", again, clock.t - 5))                # and only once
    assert len(pushed(sink)) == n + 1


# -- a host that cannot push, and a kind's place from its own rows ----------------------------------------------------

def limited(**limits):
    clock = Clock()
    e, sink = engine(clock=clock)
    e.policy.cfg.update(limits)

    def say(tid, text, at):
        clock.t = at + 10
        e.feed(row(tid, text, at))
        return [(d.message["title"], d.message["body"]) for d in pushed(sink)]
    return say


def test_a_kind_is_not_put_into_a_new_event_the_limit_holds():
    say = limited(per_category_hour=1)
    say("t1", "shots fired at 100 Example Ave", 1000)
    got = say("t2", "respond to Sample St and Test Rd, shots fired, emotionally disturbed male", 2800)
    assert any("EDP · Rye" in title for title, _b in got[1:])


def test_a_kind_is_not_put_into_an_event_already_held_by_the_limit():
    say = limited(per_category_hour=1)
    say("t1", "shots fired at 100 Example Ave", 1000)
    assert len(say("t2", "shots fired at Sample St and Test Rd", 2800)) == 1        # held: the hour's one is spent
    got = say("t3", "another caller, emotionally disturbed male", 2900)
    assert len(got) == 2 and "EDP" in got[-1][0]


def test_two_kinds_due_on_one_event_are_not_both_held_by_the_ones_limit():
    say = limited(per_category_hour=1)
    say("t0", "shots fired at Sample St and Test Rd", 1000)
    say("t1", "barricaded subject at 100 Example Ave", 2800)
    got = say("t2", "shots fired at 100 Example Ave, emotionally disturbed male", 2900)
    assert any("EDP" in title for title, _b in got[2:])


def test_a_place_only_kind_over_two_rows_pushes_with_the_place_they_name():
    say = limited()
    assert "location not heard" in say("t1", "car 3, wires down", 1000)[0][1]
    say("t2", "car 9, notify the fire department, unresponsive male at 100 Example Ave", 1060)
    got = say("t3", "another caller, odor of smoke at the high school", 1120)
    assert any("Burning smell" in title and "100 Example Ave" in body for title, body in got)


def test_a_joined_kinds_place_heard_later_is_pushed():
    say = limited()
    say("t1", "respond to accident with injuries at the high school", 1000)
    say("t2", "another caller reporting shots fired", 1060)
    got = say("t3", "another caller reporting accident with injuries at 100 Example Ave", 1065)
    assert len(got) == 3 and got[-1][1].startswith("100 Example Ave")


def test_a_word_that_never_alerted_keeps_its_rows_for_its_own_event():
    say = limited()
    say("t1", "another caller reporting shots fired, smell of smoke, notify the fd at the high school", 1000)
    got = say("t2", "respond to notify the fire department at 100 Example Ave", 1060)
    assert any("Burning smell" in title and body.startswith("100 Example Ave") for title, body in got[1:])


def test_a_re_read_adding_a_kind_at_another_place_is_not_taken_by_the_kinds_event():
    say = limited()
    say("t1", "barricaded subject at Sample St and Test Rd", 1000)
    say("t2", "another caller reporting male being assaulted at the high school", 1060)
    got = say("t2", "another caller, barricaded subject, person in the water at 100 Example Ave", 1060)
    assert any("Barricade" in title and body.startswith("100 Example Ave") for title, body in got)


def test_a_kind_beside_a_chase_at_another_address_is_its_own_event():
    say = limited()
    say("t0", "respond to fire alarm activation at Sample St and Test Rd", 1000)
    say("t1", "another caller reporting emotionally disturbed male, in pursuit at 100 Example Ave", 1020)
    got = say("t0", "respond to fire alarm activation at Sample St and Test Rd, emotionally disturbed male", 1000)
    assert any("EDP" in title and body.startswith("Sample St") for title, body in got)


def test_a_kind_that_would_not_push_gives_the_event_no_place_of_its_own_push():
    say = limited(per_hour=2)
    say("t1", "another caller, officer needs help", 1000)
    got = say("t2", "another caller reporting notify the fire department, unresponsive male at Sample St and Test Rd", 1060)
    got = say("t3", "respond to odor of smoke at 100 Example Ave", 2860)
    assert any("Burning smell" in title and body.startswith("100 Example Ave") for title, body in got)


# -- places and rows of the kinds beside the lead --------------------------------------------------------------------

def test_a_row_a_silent_word_brought_still_counts_for_its_own_event():
    say = limited()
    say("t0", "wires down at 100 Example Ave", 1000)
    say("t0", "wires down at 100 Example Ave, person in the water", 1000)
    say("t2", "another caller, notify the fire department, unresponsive male at the high school", 1070)
    got = say("t3", "odor of smoke at Sample St and Test Rd", 1090)
    assert any("Burning smell" in title and body.startswith("Sample St") for title, body in got)


def test_a_re_read_that_drops_the_silent_word_leaves_its_rows_countable():
    say = limited()
    say("t0", "car 3, fire alarm activation at 100 Example Ave", 1000)
    say("t1", "another caller reporting notify the fire department, unresponsive male at 100 Example Ave", 1070)
    say("t1", "car 3, smell of smoke, notify the fd", 1070)
    got = say("t3", "odor of smoke at Sample St and Test Rd", 1140)
    assert any("Burning smell" in title and body.startswith("Sample St") for title, body in got)


def test_the_place_of_a_kind_already_told_is_pushed_when_it_is_heard():
    say = limited()
    say("t0", "male being assaulted, barricaded subject at the high school", 1000)
    got = say("t1", "car 8, male being assaulted at 100 Example Ave", 1120)
    assert any(body.startswith("100 Example Ave") for _title, body in got)


@pytest.mark.parametrize("fd", [False, True])          # True: the lead is the FD's FYI, outranked by the second kind
def test_no_commit_of_a_new_event_shows_only_some_of_its_transmissions_kinds(tmp_path, fd):
    from tests.test_cad import make_cad
    from tests.test_intel_fd_present import LAUNDROMAT, NOW, inc, locate
    clock = Clock(NOW) if fd else Clock()
    cad = make_cad(tmp_path, clock=clock)
    events = SqlEvents(cad.store)
    e = IntelEngine(settings={}, events=events, locate=locate if fd else example_locate, thread=False, clock=clock,
                    store=cad.store)
    if fd:                                      # the FD is on its way: the alarm alone would go out as an FYI
        e.fire_incidents = lambda _o, _c: [inc(n=42, label="15 Sample St", dlat=0.01, typ="HAZARD")]
    e.sink = LiveSink(e)
    e.sink.push = lambda ev, d: d.would_push
    cad.intel = e
    seen, save = [], events.save

    def watched(ev):
        out = save(ev)
        rows = cad.store.q("SELECT id, category, also, label_full, pushed_at FROM intel_events")
        seen.append(({r["id"]: ({r["category"], *json.loads(r["also"])}, r["label_full"]) for r in rows},
                     [a.title for a in push_sources.radio(cad, clock(), 0)]))
        return out
    events.save = watched
    text = f"{LAUNDROMAT}, an employee is still inside, emotionally disturbed male" if fd else BOTH
    e.feed(row("t1", text, clock.t - 5))
    [ev] = e.events.open_events()
    whole = ({ev.category, *ev.also}, ev.label_full)
    assert len(whole[0]) == 2 and seen
    assert all(rows == {ev.id: whole} for rows, _titles in seen)
    titles = [t for _rows, ts in seen for t in ts]
    assert titles and len(set(titles)) == 1
