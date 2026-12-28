"""One street under two spellings (the county's address data lists some twice): the map's lines and address points say
which (sources.TWINS), and matching reads them as one. Also: a page one letter off on the same spot, a further page with
no type, and a CO alarm page that says whether anyone has symptoms.

Synthetic only: made-up streets, numbers, places and times."""

from __future__ import annotations

import json
import sqlite3

import pytest

from sizeup.cad import runcards
from sizeup.cad import sources as src
from sizeup.geo.gazetteer import SCHEMA, Gazetteer
from sizeup.incidents import IncidentStore
from tests.test_incident_sources import Rig
from tests.test_page_feed_score import paging_on
from tests.test_street_only import feed_event, open_incidents, possibly

TOWN = "Port Chester"
MAIN = [(-73.670, 40.9900), (-73.667, 40.9905)]
# name: (centreline, {house number: (lat, lon)})
STREETS = {
    "Samplewood St": (MAIN, {21: (40.99030, -73.66800), 37: (40.99038, -73.66750), 45: (40.99040, -73.66730)}),
    "Samplewoode St": (MAIN, 
                       {12: (40.99015, -73.66900), 21: (40.99028, -73.66802)}),  # the same ground: one street
    "Exampleton Rd": ([(-73.660, 40.9950), (-73.657, 40.9950)], {21: (40.99505, -73.6590)}),
    "Exampletown Rd": ([(-73.660, 41.0050), (-73.657, 41.0050)], {21: (41.00505, -73.6590)}),   # 1.1 km off: two
    "Modelham Ave": ([(-73.650, 40.9900), (-73.647, 40.9900)], {21: (40.99005, -73.6490)}),
    "Modelhaw Ave": ([(-73.650, 40.9909), (-73.647, 40.9909)], {21: (40.99085, -73.6490)}),     # 90 m off: two
    # a short street along a long near-named one, numbering itself: two streets
    "Mockford St": ([(-73.640, 40.9900), (-73.628, 40.9900)],
                    {1: (40.99005, -73.640), 101: (40.99005, -73.634), 199: (40.99005, -73.628)}),
    "Mockforde St": ([(-73.635, 40.9902), (-73.633, 40.9902)], {1: (40.99025, -73.635), 5: (40.99025, -73.633)}),
    # ... and one whose numbers are the long one's: one street
    "Fauxham St": ([(-73.620, 40.9900), (-73.608, 40.9900)],
                   {1: (40.99005, -73.620), 101: (40.99005, -73.614), 199: (40.99005, -73.608)}),
    "Fauxhame St": ([(-73.615, 40.9900), (-73.613, 40.9900)], {99: (40.99005, -73.6145), 103: (40.99005, -73.6135)}),
    # both directions of a street, each with its own pair
    "N Pretend St": ([(-73.600, 40.9900), (-73.597, 40.9900)], {3: (40.99005, -73.599), 5: (40.99005, -73.598)}),
    "N Pretende St": ([(-73.600, 40.9900), (-73.597, 40.9900)], {7: (40.99005, -73.5985)}),
    "S Pretend St": ([(-73.600, 40.9800), (-73.597, 40.9800)], {3: (40.98005, -73.599)}),
    "S Pretende St": ([(-73.600, 40.9800), (-73.597, 40.9800)], {7: (40.98005, -73.5985), 9: (40.98005, -73.598)}),
}
PAGE = ("Port Chester Fire Department, Engine 60, Ladder 31, respond to 21 {}, CO alarm negative symptoms.")
# one rig named: on main nothing but the twins can join this page to the call
ONE_RIG = "Port Chester Fire Department, Engine 60, respond to 21 {}, CO alarm negative symptoms."


def build(path) -> Gazetteer:
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    for i, (name, (line, numbers)) in enumerate(STREETS.items(), 1):
        db.execute("INSERT INTO streets VALUES (?,?,?)", (i, name.lower(), name))
        db.execute("INSERT INTO lines VALUES (?,?,?)", (i, TOWN, json.dumps(line)))
        db.executemany("INSERT INTO addresses VALUES (?,?,?,?,?,?,?)",
                       [(i, n, "", TOWN, lat, lon, 1) for n, (lat, lon) in numbers.items()])
    db.commit()
    db.close()
    return Gazetteer(path)


@pytest.fixture
def gaz(tmp_path):
    return build(tmp_path / "gaz.sqlite")


@pytest.fixture(autouse=True)
def restore():
    old, twins = src.STREETS, getattr(src, "TWINS", {})
    yield
    src.STREETS, src.TWINS = old, twins


@pytest.fixture
def mapped(gaz):
    src.set_streets(gaz.streets_by_town(), gaz)


def k(s):
    return src.place_key(s)


# -- which names are one street --------------------------------------------------------------------------------------


def test_twins_are_near_names_on_the_same_ground_only(mapped):
    assert src.same_place("21 Samplewood St", "21 SAMPLEWOODE ST, Port Chester")
    assert src.same_place("21 Samplewood St", "21 Samplewoode Street")
    assert not src.same_place("21 Exampleton Rd", "21 Exampletown Rd")           # two streets far apart
    assert not src.same_place("21 Modelham Ave", "21 Modelhaw Ave")              # ... and two close by
    assert not src.same_place("21 Samplewood St", "23 Samplewoode St")
    assert not src.same_place("21 Samplewood St", "21 Samplewoode Ave")
    assert not src.same_place("21 N Samplewood St", "21 S Samplewoode St")
    a, b = src.street_of("Samplewood St")[1], src.street_of("Samplewoode St")[1]
    assert src.twin_names(a, b, ("Port Chester",)) and not src.twin_names(a, b, ("Rye Brook",))   # a town's own


def test_the_countys_spelling_is_the_one_snapped_to(mapped):
    how, st = src.snap_street("21 Samplewoode St", "Port Chester")               # (two address points against one)
    assert how == "snap" and st[2] == k("1 Samplewood St")[4]
    assert src.heard_place("21 Samplewoode St", "21 SAMPLEWOOD ST", ("Port Chester",)) == ""   # one street: strict rules
    assert src.street_of("Samplewoode St")[1][2] != src.street_of("Samplewood St")[1][2]
    assert src._same_street(src.street_of("Samplewoode St")[1], src.street_of("Samplewood St")[1])


def test_without_the_ground_there_are_no_twins(gaz):
    src.set_streets(gaz.streets_by_town())
    assert not src.same_place("21 Samplewood St", "21 Samplewoode St")


def test_a_short_street_along_a_long_one_is_its_own(mapped):
    assert not src.same_place("5 Mockford St", "5 Mockforde St")
    assert src.same_place("103 Fauxham St", "103 Fauxhame St")


def test_each_direction_has_its_own_twins(mapped):
    assert src.same_place("7 N Pretend St", "7 N Pretende St") and src.same_place("7 S Pretend St", "7 S Pretende St")
    assert not src.same_place("7 N Pretend St", "7 S Pretende St")


# -- joining ---------------------------------------------------------------------------------------------------------


def rigged(tmp_path, gaz) -> Rig:
    """A CAD over the made-up map; a page is placed by its house number's address point."""
    rig = Rig(tmp_path)
    rig.cad.street_source, rig.cad.ground_source = gaz.streets_by_town, gaz
    rig.cad.sources.load_streets()
    rig.cad.sources.twins_thread.join(60)             # (worked out behind the calls: tests/test_street_twins_start.py)

    def place(q: str) -> list[dict]:
        return [{k: getattr(m, k) for k in ("label", "lat", "lon", "kind", "municipality", "precision")}
                | {"confidence": round(float(m.confidence), 2)} for m in gaz.candidates(q)[:20]]

    def seen(d, *_):
        m = place(d.location)
        return dict(m[0], confirmed=True, town=TOWN) if m else None

    rig.cad.geocoder = place
    rig.monitor = IncidentStore({"Port Chester FD", "Rye Brook FD"}, geocode=seen)
    return rig


def joined(rig, a: int) -> bool:
    return paging_on(rig) == a and len(open_incidents(rig)) == 1


@pytest.mark.parametrize("page_first", [False, True])
def test_a_page_in_the_other_spelling_joins_the_feeds_call(tmp_path, gaz, page_first):
    rig = rigged(tmp_path, gaz)
    if page_first:
        rig.page("p1", ONE_RIG.format("Samplewoode Street"))
        rig.at(6)
    a = feed_event(rig, "A1", "21 SAMPLEWOOD ST PORT_CHESTER", ("E60",), typ="INVEST/CO-NO", dt=0)
    if not page_first:
        rig.at(6)
        rig.page("p1", ONE_RIG.format("Samplewoode Street"))
    open_ = open_incidents(rig)
    assert len(open_) == 1
    if not page_first:                       # (a page's own card keeps the spelling its page was placed by)
        assert "Samplewood St" in open_[0]["address"]
        assert joined(rig, a)
        assert any("attached" in x for x in rig.feed_lines(a))


@pytest.mark.parametrize("page_first", [False, True])
@pytest.mark.parametrize("page", [
    PAGE.format("Modelhaw Avenue"),                                                      # 90 m off, both rigs shared
    "Port Chester Fire Department, Engine 60, Ladder 31, respond to a working structure fire 21 Modelhaw Avenue.",
    PAGE.format("Exampletown Road"),                                                     # far apart
])
def test_near_names_stay_two_calls_noted(tmp_path, gaz, page, page_first):
    rig = rigged(tmp_path, gaz)
    street = "EXAMPLETON RD" if "Exampletown" in page else "MODELHAM AVE"
    if page_first:
        rig.page("p1", page)
        rig.at(6)
    a = feed_event(rig, "A1", f"21 {street} PORT_CHESTER", ("E60", "L31"), typ="INVEST/CO-NO")
    if not page_first:
        rig.at(6)
        rig.page("p1", page)
    calls = open_incidents(rig)
    assert len(calls) == 2
    (other,) = [i for i in calls if i["id"] != a]
    assert (other["type"] == "STRU") == ("structure fire" in page)
    assert (rig.cad.store.incident(a)["type"], rig.cad.store.incident(a)["subtype"]) == ("INVEST", "CO-NO")
    assert possibly(rig, other["id"], a) or possibly(rig, a, other["id"])


# -- twins are never looser than the same spelling -------------------------------------------------------------------

SCENARIOS = {
    "structure fire": "respond to a working structure fire",
    "not breathing": "respond to a person not breathing",
    "second alarm": "second alarm",
    "gas leak": "respond to a gas leak",
    "car accident": "respond to a car accident",
}


def outcome(tmp_path, gaz, words: str, spelled: str, page_first: bool):
    rig = rigged(tmp_path, gaz)
    page = f"Port Chester Fire Department, Engine 60, Ladder 31, {words} 21 {spelled}."
    if page_first:
        rig.page("p1", page)
        rig.at(6)
    a = feed_event(rig, "A1", "21 SAMPLEWOOD ST PORT_CHESTER", ("E60", "L31"), typ="INVEST/CO-NO")
    if not page_first:
        rig.at(6)
        rig.page("p1", page)
    feed = rig.cad.store.incident(a) or {}
    return (sorted((i["type"], i["subtype"]) for i in open_incidents(rig)), feed.get("status"), feed.get("type"))


@pytest.mark.parametrize("page_first", [False, True])
@pytest.mark.parametrize("name", SCENARIOS)
def test_a_twin_join_is_never_looser_than_the_same_spelling(tmp_path, gaz, name, page_first):
    same = outcome(tmp_path / "a", gaz, SCENARIOS[name], "Samplewood Street", page_first)
    twin = outcome(tmp_path / "b", gaz, SCENARIOS[name], "Samplewoode Street", page_first)
    assert len(twin[0]) >= len(same[0]) and (len(twin[0]) > len(same[0]) or twin == same)


# -- a further page ----------------------------------------------------------------------------------------------------

FIRST = "Port Chester Fire Department, Engine 60, respond to an odor of smoke. 21 Samplewood Street."
# nothing the call hasn't: boilerplate, its rig, its address, the dispatcher's time and number
MORE = "60 Control, Port Chester Fire Department, Engine 60, respond to 21, 21 Samplewood Street. 1845 691."


def two_pages(tmp_path, gaz, second: str, at: float = 210):
    rig = rigged(tmp_path, gaz)
    a = feed_event(rig, "A1", "21 SAMPLEWOOD ST PORT_CHESTER", ("E60", "L31"), typ="INVEST/INSIDE")
    rig.at(20)
    rig.page("p1", FIRST)
    rig.at(at)
    rig.page("p2", second, fresh=True)
    return rig, a


def test_a_further_page_that_says_nothing_new_is_the_same_call(tmp_path, gaz):
    rig, a = two_pages(tmp_path, gaz, MORE, at=290)
    assert [i["id"] for i in open_incidents(rig)] == [a]


def test_a_direction_said_in_full_is_nothing_new(tmp_path, gaz):
    rig = rigged(tmp_path, gaz)
    a = feed_event(rig, "A1", "3 N PRETEND ST PORT_CHESTER", ("E60",), typ="INVEST/INSIDE")
    rig.at(20)
    rig.page("p1", FIRST.replace("21 Samplewood", "3 North Pretend"))
    rig.at(200)
    rig.page("p2", MORE.replace("21, 21 Samplewood", "3, 3 North Pretend"), fresh=True)
    assert [i["id"] for i in open_incidents(rig)] == [a]


@pytest.mark.parametrize("second, at", [
    *((MORE.replace("respond to", f"{words}"), 210) for words in (
        "for a lift assist at", "apartment 4B at", "for a second call at", "an additional call at",
        "for a reactivation of the alarm at", "general alarm", "working job", "all hands", "second alarm",
        "person not breathing", "gas leak", "added to the assignment", "10 75")),
    (MORE.replace("Engine 60", "Engine 60, Engine 61"), 210),                    # a rig that isn't on the call
    (MORE.replace("Engine 60, ", ""), 210),                                      # no rig named
    (MORE.replace("21", "37"), 210),
    (MORE, 900),                                                                 # long after the county's dispatch
])
def test_a_further_page_that_may_be_another_call_stays_apart(tmp_path, gaz, second, at):
    rig, a = two_pages(tmp_path, gaz, second, at)
    assert [i for i in open_incidents(rig) if i["id"] != a]


# -- CO alarms ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("text, want", [
    ("CO alarm negative symptoms", ("INVEST", "CO-NO")),
    ("CO alarm, no symptoms", ("INVEST", "CO-NO")),
    ("residential CO alarm no reported symptoms", ("INVEST", "CO-NO")),
    ("CO alarm, occupants asymptomatic", ("INVEST", "CO-NO")),
    ("CO alarm with symptoms", ("INVEST", "CO-YES")),
    ("CO alarm, positive symptoms", ("INVEST", "CO-YES")),
    ("CO alarm negative symptoms, now one with symptoms", ("INVEST", "CO-YES")),
    ("CO alarm with symptoms, others without symptoms", ("INVEST", "CO-YES")),
    ("CO alarm, no symptoms, resident reporting a headache and symptoms", ("INVEST", "CO-YES")),
    ("CO alarm, nobody with symptoms", ("INVEST", "CO-NO")),
    ("CO alarm, no one is symptomatic", ("INVEST", "CO-NO")),
    ("CO alarm, no, is reporting symptoms", ("INVEST", "CO-YES")),
    ("CO alarm, no. Occupant with symptoms", ("INVEST", "CO-YES")),
    ("CO alarm, no co, symptoms of headache", ("INVEST", "CO-YES")),
    ("CO alarm, not negative symptoms", ("INVEST", "CO-YES")),
    ("CO alarm, occupants are not asymptomatic", ("INVEST", "CO-YES")),
    ("CO alarm, unknown symptoms", ("INVEST", "CO-YES")),
    ("CO alarm, negative symptoms", ("INVEST", "CO-NO")),
    ("CO alarm. Negative symptoms", ("INVEST", "CO-NO")),
    ("CO alarm, no symptoms", ("INVEST", "CO-NO")),
    ("CO alarm, no reported symptoms", ("INVEST", "CO-NO")),
    ("CO alarm, nobody has symptoms", ("INVEST", "CO-NO")),
    ("CO alarm without symptoms", ("INVEST", "CO-NO")),
    ("CO alarm, occupant denies symptoms", ("INVEST", "CO-NO")),
    ("CO alarm negative symptoms, CO alarm, negative symptoms", ("INVEST", "CO-NO")),
    ("CO alarm. negative symptoms. CO alarm negative symptoms", ("INVEST", "CO-NO")),
    ("residential CO alarm", ("ALARM", "CO-RESD")),
    ("CO alarm", ("ALARM", "")),
])
def test_a_co_alarm_pages_type(text, want):
    assert runcards.from_page("CO alarm", "hazard", text)[:2] == want
