"""The police pack's map_only_towns (engine._town_hold): a non-safety pre-alert whose only town is a map-only town
stays on the map ("town", no push) unless it is near our district. Every place and unit is invented."""

from __future__ import annotations

import json

from sizeup.intel import eventlog
from sizeup.intel import rules as rules_mod
from sizeup.intel.model import Place
from tests.test_intel import engine, row

PUNCH = "Can you respond to {a}, the bartender says a patron was punched, the suspect is still inside."
MACHETE = "Car 12, can you respond to {a}, a male waving a machete outside the deli."
FAR, NEAR, PC = "12 Sample Rd", "14 Sample Rd", "16 Sample Rd"
PLACES = {FAR.lower(): (41.05, "Rye"), NEAR.lower(): (41.002, "Rye"), PC.lower(): (40.99, "Port Chester")}


def locate(text, scope):
    low = text.lower()
    for k, (lat, town) in PLACES.items():
        if k in low:
            return Place("address", lat, -73.66, 25.0, f"{k.title()}, {town}", town, True, 0.9)
    return None


def district_m(lat, lon):
    return max(0.0, lat - 41.0) * 110_574.0          # the district ends at lat 41.0


def run(text, settings=None, packs=None):
    e, sink = engine(settings=settings, locate=locate, packs=packs)
    e.district_m = district_m
    evs = e.feed(row("t1", text, 1000))
    pushed = [ev.id for ev, d in sink.pushes if d.would_push]
    return e, evs, pushed


def test_a_rye_only_non_safety_event_stays_on_the_map():
    _e, [ev], pushed = run(PUNCH.format(a=FAR))
    assert ev.town == "Rye" and ev.mode == "map" and ev.suppressed == "town" and pushed == []


def test_a_rye_safety_event_pushes():
    _e, [ev], pushed = run(MACHETE.format(a=FAR))
    assert ev.category == "weapons" and ev.suppressed == "" and pushed == [ev.id]


def test_a_rye_event_near_our_district_pushes():
    _e, [ev], pushed = run(PUNCH.format(a=NEAR))
    assert ev.suppressed == "" and pushed == [ev.id]


def test_the_near_distance_is_the_packs_setting():
    ov = {"intel_packs": {"police": {"map_only_near_m": 100}}}
    _e, [ev], pushed = run(PUNCH.format(a=NEAR), ov)
    assert ev.suppressed == "town" and pushed == []


def test_a_port_chester_event_pushes():
    _e, [ev], pushed = run(PUNCH.format(a=PC))
    assert ev.town == "Port Chester" and ev.suppressed == "" and pushed == [ev.id]


def test_no_town_known_is_never_held():
    e, sink = engine(locate=lambda t, s: None)
    e.district_m = district_m
    [ev] = e.feed(row("t1", PUNCH.format(a="a bar on Elm St"), 1000))
    assert ev.suppressed != "town"


def test_an_empty_list_in_settings_turns_it_off():
    _e, [ev], pushed = run(PUNCH.format(a=FAR), {"intel_packs": {"police": {"map_only_towns": []}}})
    assert ev.suppressed == "" and pushed == [ev.id]


def test_a_district_not_known_is_never_held_blind():
    e, sink = engine(locate=locate)
    e.district_m = lambda lat, lon: float("inf")
    [ev] = e.feed(row("t1", PUNCH.format(a=FAR), 1000))
    assert ev.suppressed == ""


def test_another_pack_without_the_setting_is_unaffected():
    raw = json.loads((rules_mod.DATA / "police.json").read_text())
    raw.pop("map_only_towns")
    _e, [ev], pushed = run(PUNCH.format(a=FAR), packs=rules_mod.load_packs([raw]))
    assert ev.suppressed == "" and pushed == [ev.id]


def test_the_label_exists():
    assert "town" in eventlog.SUPPRESSED and "town" in eventlog.ENGINE_HOLDS


def pushes(sink):
    return [ev.id for ev, d in sink.pushes if d.would_push]


def test_a_policy_hold_is_replaced_by_the_town_hold():
    """An event held by the push switch / quiet hours when it was raised, then placed in a map-only town: "town"
    replaces the policy label, so putting the switch back on never pushes it."""
    for held in ("off", "quiet", "rate", "merged", "unsent"):
        e, _sink, ev = held_event()
        ev.suppressed, ev.mode = held, "push"
        e._hold(e.pack("police"), ev, "push")
        assert ev.suppressed == "town" and ev.mode == "map", held
    e, _sink, ev = held_event()
    ev.suppressed = "fd_late"                               # an engine hold of its own is left as it is
    e._town_hold(e.pack("police"), ev)
    assert ev.suppressed == "fd_late"


def held_event():
    e, sink = engine(locate=locate)
    e.district_m = district_m
    [ev] = e.feed(row("t1", PUNCH.format(a=FAR), 1000))
    return e, sink, e.events.get(ev.id)


def test_a_later_move_near_the_district_releases_it_with_one_push():
    e, sink, ev = held_event()
    assert ev.suppressed == "town" and pushes(sink) == []
    ev.set_place(locate(NEAR, None))
    e._hold(e.pack("police"), ev, "push")
    assert ev.suppressed == "" and ev.mode == "push"
    e._after(e.pack("police"), ev, "updated", 1100, None, moved=True)
    assert pushes(sink) == [ev.id] and ev.pushed_at == 1100
    e._hold(e.pack("police"), ev, "push")
    e._after(e.pack("police"), ev, "updated", 1130, None)
    assert pushes(sink) == [ev.id]                           # once


def test_a_safety_event_at_the_same_place_pushes_once_and_the_held_one_stays_held():
    e, sink, ev = held_event()
    got = e.feed(row("t2", MACHETE.format(a=FAR), 1030))
    wp = next(x for x in got if x.category == "weapons")
    assert pushes(sink) == [wp.id]
    assert e.events.get(ev.id).suppressed == "town"


def test_no_corridor_or_a_failing_district_is_never_held():
    e, sink = engine(locate=locate)                          # no district_m, no corridor
    [ev] = e.feed(row("t1", PUNCH.format(a=FAR), 1000))
    assert ev.suppressed == "" and pushes(sink) == [ev.id]

    def boom(lat, lon):
        raise RuntimeError("no district")
    e, sink = engine(locate=locate)
    e.district_m = boom
    [ev] = e.feed(row("t1", PUNCH.format(a=FAR), 1000))
    assert ev.suppressed == "" and pushes(sink) == [ev.id]
