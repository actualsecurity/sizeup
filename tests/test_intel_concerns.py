"""Does an intel event concern us (#1765, sizeup/intel/concerns.py): ours, affects us, elsewhere or not known, with its
reason, kept on the event and given to the page. Recorded only: the same events are pushed and held as before.

Synthetic only (this repository is public): invented sentences and places; town names are the public list's."""

from __future__ import annotations

import pytest

from sizeup.intel import concerns
from sizeup.intel import rules as rules_mod
from sizeup.intel.concerns import judge
from sizeup.intel.model import Event, Place
from tests.test_cad import make_cad
from tests.test_intel import KEY, engine, row

OURS = ("Port Chester", "Rye Brook")
SHARED = ("Port Chester", "Rye", "Rye Brook")                # a channel of several towns


@pytest.mark.parametrize("known, want", [
    # a confirmed point decides, whatever town is named
    ({"distance_m": 0, "confirmed": True}, ("ours", "inside")),
    ({"distance_m": 0, "confirmed": True, "said": {"harrison"}}, ("ours", "inside")),
    ({"distance_m": 229.6, "confirmed": True}, ("affects", "near:230")),
    ({"distance_m": 400, "confirmed": True}, ("affects", "near:400")),
    ({"distance_m": 401, "confirmed": True}, ("elsewhere", "far")),
    ({"distance_m": 5000, "confirmed": True, "said": {"port chester"}}, ("elsewhere", "far")),
    # an unconfirmed one: the town said beside it
    ({"distance_m": 0}, ("ours", "inside")),
    ({"distance_m": 0, "said": {"harrison"}}, ("unknown", "conflict")),
    ({"distance_m": 100, "said": {"greenwich"}}, ("affects", "near:100")),
    ({"distance_m": 5000, "said": {"port chester"}}, ("ours", "said:Port Chester")),
    ({"distance_m": 5000, "said": {"harrison"}}, ("elsewhere", "said:Harrison")),
    # no point: the town said, then the place's / the talker's, then the channel's only one
    ({"said": {"port chester"}, "town": "Rye"}, ("ours", "said:Port Chester")),
    ({"said": {"harrison"}, "town": "Port Chester"}, ("elsewhere", "said:Harrison")),
    ({"said": {"harrison", "rye brook"}}, ("unknown", "conflict")),
    ({"town": "Rye Brook"}, ("ours", "town:Rye Brook")),
    ({"town": "Rye", "source_towns": SHARED}, ("elsewhere", "town:Rye")),
    ({"source_towns": ["Port Chester"]}, ("ours", "source:Port Chester")),
    ({"source_towns": SHARED}, ("unknown", "nowhere")),
    ({}, ("unknown", "nowhere")),
    # our district's shape not known now: a point says nothing, the town does
    ({"distance_m": float("inf"), "confirmed": True}, ("unknown", "nowhere")),
    ({"distance_m": float("inf"), "confirmed": True, "town": "Rye Brook"}, ("ours", "town:Rye Brook")),
    # mutual aid to or from us
    ({"asks": True, "distance_m": 9000, "confirmed": True}, ("affects", "asks")),
    ({"asks": True}, ("affects", "asks")),
    ({"asks": True, "distance_m": 0}, ("ours", "inside")),
])
def test_the_rule(known, want):
    assert judge(ours=OURS, **known) == want


def test_how_near_is_a_setting():
    assert judge(distance_m=600, confirmed=True, ours=OURS, near_m=600) == ("affects", "near:600")
    assert judge(distance_m=1, confirmed=True, ours=OURS, near_m=0) == ("elsewhere", "far")


def test_every_reason_has_words():
    for why, text in (("near:230", "230 m from our district"), ("said:Rye Brook", "Said: Rye Brook"), ("inside", "In our district"),
                      ("", ""), ("a later one:1", "")):
        assert concerns.reason(why) == text
    assert concerns.shown({"concerns": "ours", "concerns_why": "inside"}) == {
        "concerns": {"what": "ours", "label": "ours", "why": "In our district"}}
    assert concerns.shown({"concerns": ""}) == concerns.shown({}) == {"concerns": None}


# -- on the event --------------------------------------------------------------------------------------------------------

SMOKE = "respond to 100 Example Ave, smoke coming from the house"


def at(distance: dict, settings=None, confirmed=True):
    """An engine that hears every address at one point, this far from our district."""
    place = Place("address", 41.0, -73.66, 40.0, "100 Example Ave", "", confirmed, 0.9)
    e, sink = engine(settings or {}, locate=lambda text, scope: place if "Example" in text else None)
    e.our_towns = OURS
    e.district_m = lambda lat, lon: distance["m"]
    return e, sink


def test_an_event_says_it_and_it_changes_no_push():
    for m, want in ((0, "ours"), (300, "affects"), (9000, "elsewhere")):
        e, sink = at({"m": m})
        ev = e.feed(row("a", SMOKE, e.clock()))[0]
        assert ev.concerns == want
        assert [d.would_push for _e, d in sink.pushes] == [True]                # as before, wherever it is


def test_the_border_distance_is_read_from_settings():
    e, _ = at({"m": 300}, {"intel": {"concern_near_m": 200}})
    assert e.feed(row("a", SMOKE, e.clock()))[0].concerns == "elsewhere"


def test_it_is_judged_again_when_the_place_comes_later():
    e, _ = at({"m": 0})
    ev = e.feed(row("a", "smoke coming from the house", e.clock()))[0]
    assert (ev.concerns, ev.concerns_why) == ("unknown", "nowhere")
    e.clock.t += 20
    e.feed(row("b", SMOKE, e.clock()))
    assert [(x.concerns, x.concerns_why) for x in e.events.all()] == [("ours", "inside")]


def test_an_old_event_without_its_words_keeps_what_it_was():
    e, _ = at({"m": 0})
    pack = e.pack("police")
    ev = Event(pack="police", category="fire_report", source_key=KEY, traffic_ids=["gone"], concerns="ours", concerns_why="said:Port Chester")
    e._concern(pack, ev)
    assert (ev.concerns, ev.concerns_why) == ("ours", "said:Port Chester")


def test_mutual_aid_is_marked_by_its_rule_and_an_aircraft_is_never_judged():
    packs = {p.name: p for p in rules_mod.load_packs()}
    assert [r.id for p in packs.values() for r in p.rules if r.src.get("asks_us")] == ["fire.mutual_aid_us"]
    e, _ = at({"m": 0})
    ev = Event(pack="airport", category="aircraft", lat=41.0, lon=-73.7, precision="landmark")
    e._concern(packs["airport"], ev)
    assert ev.concerns == ""


def test_our_towns_name_as_one_word_and_our_companies_called_for():
    for said, want in (("Portchester", "Port Chester"), ("Rybrook", "Rye Brook"), ("RYEBROOK", "Rye Brook"),
                       ("Port Chesterton", "Port Chester"), ("Westchester", "Westchester"), ("Eastchester", "Eastchester"), ("Rochester", "Rochester")):
        assert concerns.respell(f"a fall at {said}, EMS", OURS) == f"a fall at {want}, EMS"
    e, _ = at({"m": 9000})
    fire = {"source": "p25:westchester:307", "system": "westchester", "service": "fire", "tier": "", "talkgroup": 307}
    text = "Respond to 100 Example Ave, working fire, {}, your rescue, relocate to the firehouse."
    for i, (town, want) in enumerate((("Port Chester", ("affects", "asks")), ("Portchester", ("affects", "asks")),
                                      ("Sampleville", ("elsewhere", "far")))):
        e, _ = at({"m": 9000})
        evs = [x for x in e.feed(row(f"t{i}", text.format(town), e.clock(), **fire)) if x.category == "working_fire"]
        assert [(x.concerns, x.concerns_why) for x in evs] == [want], town


@pytest.mark.parametrize("text, ours", [
    ("units responding to Port Chester, use caution", True),
    ("we have a 10 minute ETA Port Chester", True),
    ("respond to Port Chester station, track 3", True),
    ("the platform at the Rye Brook station", True),
    ("show us on the train to Port Chester", False),
    ("transporting one to Port Chester", False),
    ("Port Chester, Rye, Rye", False),
    ("responding from Port Chester", False),
])
def test_units_sent_to_our_town_or_its_station(text, ours):
    assert bool(concerns.sent_to([text], OURS)) is ours


# -- kept and shown ---------------------------------------------------------------------------------------------------------

def test_it_is_kept_in_the_store_and_a_table_from_before_gets_the_columns(tmp_path):
    cad = make_cad(tmp_path)
    ev = Event(pack="police", category="fire_report", subject="x", source_key=KEY, first_at=1.0, last_at=1.0, until=2.0,
               concerns="affects", concerns_why="near:230")
    cad.intel.events.save(ev)
    got = cad.intel.events.rows()[0]
    assert (got["concerns"], got["concerns_why"]) == ("affects", "near:230")
    assert cad.intel_admin.shown(got)["concerns"] == {"what": "affects", "label": "affects us", "why": "230 m from our district"}
    from sizeup.intel.events import SqlEvents
    for c in ("concerns", "concerns_why"):
        cad.store.db.execute(f"ALTER TABLE intel_events DROP COLUMN {c}")
    again = SqlEvents(cad.store).rows()[0]
    assert (again["concerns"], again["concerns_why"]) == ("", "")
    assert cad.intel_admin.shown(again)["concerns"] is None
