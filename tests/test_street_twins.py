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
    "Samplewood St": (MAIN, {21: (40.99030, -73.66800), 37: (40.99038, -73.66750)}),
    "Samplewoode St": (MAIN, {12: (40.99015, -73.66900)}),                       # the same ground: one street
    "Exampleton Rd": ([(-73.660, 40.9950), (-73.657, 40.9950)], {21: (40.99505, -73.6590)}),
    "Exampletown Rd": ([(-73.660, 41.0050), (-73.657, 41.0050)], {21: (41.00505, -73.6590)}),   # 1.1 km off: two
    "Modelham Ave": ([(-73.650, 40.9900), (-73.647, 40.9900)], {21: (40.99005, -73.6490)}),
    "Modelhaw Ave": ([(-73.650, 40.9909), (-73.647, 40.9909)], {21: (40.99085, -73.6490)}),     # 90 m off: two
}
PAGE = ("Port Chester Fire Department, Engine 60, Ladder 31, respond to 21 {}, CO alarm negative symptoms.")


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


# -- joining ---------------------------------------------------------------------------------------------------------


def rigged(tmp_path, gaz) -> Rig:
    """A CAD over the made-up map; a page is placed by its house number's address point."""
    rig = Rig(tmp_path)
    rig.cad.street_source, rig.cad.ground_source = gaz.streets_by_town, gaz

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
        rig.page("p1", PAGE.format("Samplewoode Street"))
        rig.at(6)
    a = feed_event(rig, "A1", "21 SAMPLEWOOD ST PORT_CHESTER", ("E60", "L31"), typ="INVEST/CO-NO", dt=0)
    if not page_first:
        rig.at(6)
        rig.page("p1", PAGE.format("Samplewoode Street"))
    open_ = open_incidents(rig)
    assert len(open_) == 1 and "Samplewood St" in open_[0]["address"] and "Samplewoode" not in open_[0]["address"]
    if not page_first:
        assert joined(rig, a)
        assert any("attached" in x for x in rig.feed_lines(a))


@pytest.mark.parametrize("page_first", [False, True])
def test_one_spot_joins_without_the_ground_saying_twins(tmp_path, gaz, page_first):
    """The map has both spellings as streets of their own (no twins known): the same number, one letter, two rigs
    shared and both points within SAME_SPOT_M."""
    rig = rigged(tmp_path, gaz)
    rig.cad.ground_source = None
    if page_first:
        rig.page("p1", PAGE.format("Modelhaw Avenue"))
        rig.at(6)
    feed_event(rig, "A1", "21 MODELHAM AVE PORT_CHESTER", ("E60", "L31"), typ="INVEST/CO-NO")
    if not page_first:
        rig.at(6)
        rig.page("p1", PAGE.format("Modelhaw Avenue"))
    assert len(open_incidents(rig)) == 1


@pytest.mark.parametrize("page, units", [
    (PAGE.format("Exampletown Road"), ("E60", "L31")),                                   # far apart
    (PAGE.format("Modelhaw Avenue"), ("E60",)),                                          # one rig shared
    (PAGE.format("Modelhaw Avenue").replace("21 ", "23 "), ("E60", "L31")),              # another number
])
def test_near_names_that_stay_two_calls(tmp_path, gaz, page, units):
    rig = rigged(tmp_path, gaz)
    street = "EXAMPLETON RD" if "Exampletown" in page else "MODELHAM AVE"
    feed_event(rig, "A1", f"21 {street} PORT_CHESTER", units, typ="INVEST/CO-NO")
    rig.at(6)
    rig.page("p1", page)
    assert len(open_incidents(rig)) == 2


def test_two_calls_that_qualify_are_a_persons_to_pick(tmp_path, gaz):
    rig = rigged(tmp_path, gaz)
    rig.cad.ground_source = None
    a = feed_event(rig, "A1", "21 MODELHAM AVE PORT_CHESTER", ("E60", "L31"), typ="INVEST/CO-NO")
    b = feed_event(rig, "A2", "21 MODELHAM AVE PORT_CHESTER", ("E60", "L31"), typ="ALARM/COMM")
    rig.at(6)
    rig.page("p1", PAGE.format("Modelhaw Avenue"))
    assert len(open_incidents(rig)) == 3 and paging_on(rig) not in (a, b)


# -- a further page ----------------------------------------------------------------------------------------------------

FIRST = "Port Chester Fire Department, Engine 60, respond to an odor of smoke. 21 Samplewood Street."
MORE = "Port Chester Fire Department, Rye Brook added to the assignment 21 Samplewood Street."


def two_pages(tmp_path, gaz, second: str, at: float = 210):
    rig = rigged(tmp_path, gaz)
    a = feed_event(rig, "A1", "21 SAMPLEWOOD ST PORT_CHESTER", ("E60", "L31"), typ="INVEST/INSIDE")
    rig.at(20)
    rig.page("p1", FIRST)
    rig.at(at)
    rig.page("p2", second, fresh=True)
    return rig, a


def test_a_further_page_with_no_type_is_the_same_call(tmp_path, gaz):
    rig, a = two_pages(tmp_path, gaz, MORE, at=330 - 40)
    assert [i["id"] for i in open_incidents(rig)] == [a]


@pytest.mark.parametrize("second, at", [
    (MORE.replace("added to the assignment", "second alarm"), 210),
    (MORE.replace("added to the assignment", "person not breathing"), 210),
    (MORE.replace("added to the assignment", "gas leak"), 210),                  # a type of its own
    (MORE.replace("21 ", "37 "), 210),
    (MORE, 900),                                                                 # long after the county's dispatch
])
def test_a_further_page_that_may_be_another_call_stays_apart(tmp_path, gaz, second, at):
    rig, a = two_pages(tmp_path, gaz, second, at)
    others = [i["id"] for i in open_incidents(rig) if i["id"] != a]
    if second == MORE.replace("added to the assignment", "gas leak"):
        assert others and possibly(rig, others[0], a)
    else:
        assert others


# -- CO alarms ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("text, want", [
    ("CO alarm negative symptoms", ("INVEST", "CO-NO")),
    ("CO alarm, no symptoms", ("INVEST", "CO-NO")),
    ("residential CO alarm no reported symptoms", ("INVEST", "CO-NO")),
    ("CO alarm, occupants asymptomatic", ("INVEST", "CO-NO")),
    ("CO alarm with symptoms", ("INVEST", "CO-YES")),
    ("CO alarm, positive symptoms", ("INVEST", "CO-YES")),
    ("residential CO alarm", ("ALARM", "CO-RESD")),
    ("CO alarm", ("ALARM", "")),
])
def test_a_co_alarm_pages_type(text, want):
    assert runcards.from_page("CO alarm", "hazard", text)[:2] == want
