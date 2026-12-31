"""A 60 Control page joins the county feed's incident for the same call when the apparatus it names are the ones the
county dispatched there (sizeup/cad/pagematch.py "units"), and its own guesses never keep them apart: a unit's name
read as the type ("Rescue 7" is a rig, not a rescue), "CO" heard as words, a house number said twice and run together
("24, 24" as 2424), a border street's other town. Guards: two calls on one street at once, one engine in common, a
unit the county didn't send with another number, a town that is not the page's.

Synthetic only: made-up streets, numbers, units and times."""

from __future__ import annotations

import json
import sqlite3

import pytest

from sizeup.cad import pagematch, runcards
from sizeup.cad import sources as src
from sizeup.dispatch import heard_co, parse
from sizeup.geo.gazetteer import SCHEMA, Gazetteer
from sizeup.geo.pagegeo import halved_number, locate_page
from tests.test_incident_sources import Rig
from tests.test_street_only import feed_event, open_incidents

UNITS = ("E61", "E62", "L31", "R7")
SAID = "Engine 61, Engine 62, Ladder 31, Rescue 7"


def page(where="2424 Example Drive", units=SAID, what="commercial see oh alarm"):
    return (f"60 Control, {units}, Port Chester, respond to {where}, near Sample Street, {what}. "
            f"Again, {units}, {where}, {what}. Time out 1432.")


def paging_on(rig):
    r = rig.cad.store.one("SELECT incident_id FROM source_reports WHERE source = 'paging'")
    return r["incident_id"] if r else None


def towns(monkeypatch, *names):
    for name in ("TOWN_OF", "TOWN_NAME", "LISTED", "TOWNS"):               # module state: put back after
        monkeypatch.setattr(src, name, getattr(src, name))
    src.set_towns(list(names))


# -- the page's own words ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("text, sub", [
    ("Engine 61, Rescue 7, 9 Example Drive, a residential seal on", "CO-RESD"),
    ("Rescue 7, Squad 5, Engine 61, 9 Example Drive, a commercial CO", "CO-COMM"),
    ("Engine 61, Rescue 7, 9 Example Drive, see oh alarm", ""),
])
def test_a_unit_named_never_sets_the_type_and_co_is_read_back(text, sub):
    d = parse(text)
    assert d.incident_type == "CO alarm" and "Rescue 7" in d.units
    assert runcards.from_page(d.incident_type, d.category, text)[:2] == ("ALARM", sub)


def test_a_rescue_unit_alone_is_no_rescue_and_a_real_one_still_is():
    assert parse("Engine 61, Rescue 7, 9 Example Drive. Time out 1432.").incident_type != "Rescue"
    assert parse("Engine 61, Rescue 7, 9 Example Drive, water rescue").incident_type == "Rescue"
    # a street's name is no water: a rescue near Sample River Road is not a water rescue
    text = "Rescue 7, 9 Example Drive near Sample River Road, confined space"
    d = parse(text)
    assert d.incident_type == "Rescue" and runcards.from_page(d.incident_type, d.category, text)[:2] == ("RESCUE", "")
    assert runcards.from_page("Rescue", "rescue", "Rescue 7, a boat in the water off the pier")[:2] == ("RESCUE", "WATER")


def test_heard_co_only_beside_a_co_call():
    assert heard_co("a residential seal on") == "a residential co"
    assert heard_co("commercial see oh, engine 61") == "commercial co, engine 61"
    assert heard_co("sea oh detector activation") == "co detector activation"
    assert heard_co("check the seal on the door") == "check the seal on the door"     # anywhere else: as heard
    assert heard_co("see oh") == "see oh"


def test_halved_number():
    assert halved_number("2424") == 24 and halved_number("4545") == 45 and halved_number("1111") == 11
    assert halved_number("2425") is None and halved_number("0505") is None
    assert halved_number("24") is None and halved_number("412412") is None and halved_number("24a") is None


# -- the page locator: "2424" read as 24 only where 2424 is no address and 24 is -------------------------------------


@pytest.fixture(scope="module")
def gaz(tmp_path_factory):
    pc, lat, lon = "Port Chester", 41.0, -73.68
    path = tmp_path_factory.mktemp("gaz") / "synthetic.sqlite"
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    db.execute("INSERT INTO meta VALUES ('sources', '[]')")
    db.executemany("INSERT INTO streets VALUES (?,?,?)", [(1, "example dr", "Example Dr"), (2, "sample st", "Sample St"),
                                                         (3, "specimen ave", "Specimen Ave")])
    db.executemany("INSERT INTO addresses VALUES (?,?,?,?,?,?,?)",
                   [(1, n, "", pc, lat + 0.0001, lon + n * 0.00002, 1) for n in range(2, 40, 2)]
                   + [(2, n, "", pc, lat + n * 0.0002, lon, 1) for n in range(1, 60, 2)]
                   + [(3, n, "", pc, lat - 0.004, lon + n * 0.000002, 1) for n in range(2300, 2500, 2)])
    db.executemany("INSERT INTO lines VALUES (?,?,?)",
                   [(1, pc, json.dumps([[lon, lat], [lon + 0.002, lat]])),
                    (2, pc, json.dumps([[lon, lat - 0.002], [lon, lat + 0.012]])),
                    (3, pc, json.dumps([[lon, lat - 0.004], [lon + 0.004, lat - 0.004]]))])
    db.execute("INSERT INTO intersections VALUES (?,?,?,?,?)", (1, 2, lat, lon, pc))
    db.commit()
    db.close()
    return Gazetteer(path)


def test_a_number_said_twice_is_placed_at_its_half(gaz):
    pg = locate_page(gaz, "Port Chester fire, 2424 Example Drive near Sample Street, a commercial CO alarm",
                     ["Port Chester FD"])
    assert pg.best is not None and pg.best.match.label == "24 Example Dr, Port Chester"


def test_a_real_four_digit_number_stays_as_heard(gaz):
    pg = locate_page(gaz, "Port Chester fire, 2424 Specimen Avenue, a commercial CO alarm", ["Port Chester FD"])
    assert pg.best is not None and pg.best.match.label == "2424 Specimen Ave, Port Chester"


# -- the join -----------------------------------------------------------------------------------------------------------


def test_the_page_joins_the_feeds_co_call_whatever_it_guessed(tmp_path):
    """The county's CO alarm at 24 Example Dr; the page names the same four rigs, says the number twice and CO as
    words: no card of its own, the feed's type stands."""
    rig = Rig(tmp_path)
    a = feed_event(rig, "A1", "24 EXAMPLE DR PORT_CHESTER", UNITS, typ="ALARM/CO-COMM")
    rig.at(45)
    assert rig.page("p1", page())["id"] == a and paging_on(rig) == a
    assert [i["id"] for i in open_incidents(rig)] == [a]
    inc = rig.cad.store.incident(a)
    assert (inc["type"], inc["subtype"]) == ("ALARM", "CO-COMM")


def test_a_wrong_type_guess_never_keeps_them_apart_when_the_units_agree(tmp_path):
    """The page reads as a water rescue (its words garbled), the county has a CO alarm: the four rigs decide."""
    rig = Rig(tmp_path)
    a = feed_event(rig, "A1", "24 EXAMPLE DR PORT_CHESTER", UNITS, typ="ALARM/CO-COMM")
    rig.at(45)
    assert rig.page("p1", page(what="a water rescue"))["id"] == a
    assert rig.cad.store.incident(a)["type"] == "ALARM"


def test_the_feed_after_the_page_joins_its_card(tmp_path):
    """The page first (its own card, typed as it guessed), the county a moment later: one incident, the feed's type."""
    rig = Rig(tmp_path)
    p = rig.page("p1", page(what="a water rescue"))["id"]
    rig.at(40)
    a = feed_event(rig, "A1", "24 EXAMPLE DR PORT_CHESTER", UNITS, typ="ALARM/CO-COMM", dt=10)
    assert [i["id"] for i in open_incidents(rig)] == [a] and paging_on(rig) == a
    assert (rig.cad.store.incident(a)["type"], rig.cad.store.incident(a)["subtype"]) == ("ALARM", "CO-COMM")
    assert p == a or rig.cad.store.incident(p)["status"] == "dismissed"     # (the feed took the card, or moved it)


def test_a_digit_garbled_joins_on_the_units(tmp_path):
    """"240" for 24 on the street as typed, every rig the page names on the county's call, the only call there."""
    rig = Rig(tmp_path)
    a = feed_event(rig, "A1", "24 EXAMPLE DR PORT_CHESTER", UNITS, typ="ALARM/CO-COMM")
    rig.at(45)
    assert rig.page("p1", page(where="240 Example Drive"))["id"] == a
    assert any("units dispatched" in x for x in rig.feed_lines(a))


def test_the_border_town_said_never_vetoes(tmp_path, monkeypatch):
    """Both of the tones' towns: the page says the other one, the county types this one."""
    towns(monkeypatch, "Port Chester", "Rye Brook", "Sampletown")
    rig = Rig(tmp_path)
    a = feed_event(rig, "A1", "24 EXAMPLE DR PORT_CHESTER", UNITS, typ="ALARM/CO-COMM")
    rig.at(45)
    assert rig.page("p1", page(where="24 Example Drive in Rye Brook"))["id"] == a


# -- false joins kept out -----------------------------------------------------------------------------------------------


def test_two_calls_on_one_street_the_page_takes_the_one_its_number_fits(tmp_path):
    rig = Rig(tmp_path)
    a = feed_event(rig, "A1", "24 EXAMPLE DR PORT_CHESTER", UNITS, typ="ALARM/CO-COMM")
    b = feed_event(rig, "A2", "80 EXAMPLE DR PORT_CHESTER", ("E63", "E64"), typ="ALARM/RESD", dt=20)
    rig.at(45)
    assert rig.page("p1", page())["id"] == a != b


def test_two_calls_on_one_street_neither_number_fitting_is_a_persons(tmp_path):
    rig = Rig(tmp_path)
    a = feed_event(rig, "A1", "24 EXAMPLE DR PORT_CHESTER", ("E61", "E62", "L31"), typ="ALARM/CO-COMM")
    b = feed_event(rig, "A2", "28 EXAMPLE DR PORT_CHESTER", ("E61", "E62", "L31"), typ="ALARM/RESD", dt=20)
    rig.at(45)
    p = rig.page("p1", page(where="26 Example Drive", units="Engine 61, Engine 62, Ladder 31"))["id"]
    assert p not in (a, b)                                   # both "near" 26, the same three rigs: a person picks


def test_one_engine_in_common_is_not_enough(tmp_path):
    rig = Rig(tmp_path)
    # PCFD dispatching asks; in 60 Control dispatching this page is that call's (#1665, tests/test_page_later.py)
    rig.cad.auto.set_mode("pcfd", "test")
    a = feed_event(rig, "A1", "24 EXAMPLE DR PORT_CHESTER", ("E61",), typ="MVA")
    rig.at(45)
    assert rig.page("p1", page(where="240 Example Drive", units="Engine 61", what="a commercial alarm"))["id"] != a


def test_another_number_needs_every_unit_the_page_names_on_the_call(tmp_path):
    rig = Rig(tmp_path)
    a = feed_event(rig, "A1", "24 EXAMPLE DR PORT_CHESTER", ("E61", "E62"), typ="ALARM/CO-COMM")
    rig.at(45)
    assert rig.page("p1", page(where="80 Example Drive", units="Engine 61, Engine 62, Engine 63, Engine 64"))["id"] != a


def test_too_late_is_another_call(tmp_path):
    rig = Rig(tmp_path)
    a = feed_event(rig, "A1", "24 EXAMPLE DR PORT_CHESTER", UNITS, typ="ALARM/CO-COMM")
    rig.at(7 * 60)
    assert rig.page("p1", page(where="240 Example Drive"))["id"] != a


def test_the_feed_in_a_town_not_the_pages_never_joins(tmp_path, monkeypatch):
    """The county's call in a town that is neither the page's tones' nor one it says, the street not a border one."""
    monkeypatch.setattr(src, "STREETS", src.STREETS)
    src.set_streets({"port chester": ["Specimen Ave"], "rye brook": ["Model St"], "greenwich": ["Example Dr"]})
    rig = Rig(tmp_path)
    a = feed_event(rig, "A1", "24 EXAMPLE DR, GREENWICH", UNITS, typ="ALARM/CO-COMM")
    rig.at(45)
    assert rig.page("p1", page(where="240 Example Drive"))["id"] != a
    src.set_streets({"port chester": ["Example Dr"], "greenwich": ["Example Dr"]})   # a border street: it may be,
    rig = Rig(tmp_path / "border")                                                    # at its own number only
    b = feed_event(rig, "A1", "24 EXAMPLE DR, GREENWICH", UNITS, typ="ALARM/CO-COMM")
    rig.at(45)
    assert rig.page("p1", page(where="240 Example Drive"))["id"] != b
    rig = Rig(tmp_path / "border2")
    c = feed_event(rig, "A1", "24 EXAMPLE DR, GREENWICH", UNITS, typ="ALARM/CO-COMM")
    rig.at(45)
    assert rig.page("p1", page(where="2424 Example Drive"))["id"] == c


def test_decide_on_the_units():
    ok = dict(street="same", feed_numbered=True, fresh=True, shared=3, page_units=3)
    ev = lambda **kw: pagematch.Evidence(inc={"id": kw.pop("id", 1)}, **{**ok, **kw})
    d = lambda *evs: pagematch.decide(list(evs))
    strong = lambda x: x is not None and x.decision == "strong"
    assert strong(d(ev(number="misread")))                                 # every rig the page names, there
    assert d(ev(number="other")).decision == "weak"                        # another number said: a person's to say
    assert d(ev(number="other", emergency=True)) is None
    assert d(ev(number="misread", emergency=True)) is None                 # a garbled number: the units alone
    assert not strong(d(ev(number="other", page_units=4)))                 # one it names the county didn't send
    assert strong(d(ev(number="doubled", page_units=6)))                   # the place's number: half of them is enough
    assert d(ev(number="other", shared=1, page_units=1)) is None           # one engine
    assert d(ev(number="near", town="differ")) is None                     # another town, not a border
    assert strong(d(ev(number="near", town="differ", town_near=True)))
    assert d(ev(number="other", town="differ", town_near=True)) is None    # a border town and another number: no
    assert d(ev(number="exact", mutual="differ")) is None
    for kw in (dict(cross="differ"), dict(taken=True), dict(fresh=False), dict(lag_s=6 * 60), dict(feed_town_ok=False),
               dict(street="snapped", dirs_same=False)):
        assert not strong(d(ev(number="misread", **kw))), kw
    two = d(ev(id=1, number="doubled"), ev(id=2, number="other"))
    assert two.decision == "strong" and two.inc["id"] == 1
    assert not strong(d(ev(id=1, number="near"), ev(id=2, number="near")))   # both fit: a person picks


def test_a_range_said_run_together_is_the_place():
    fit = pagematch.number_fit
    assert fit("1820", "18-20") == "range" and fit("14951", "149-51") == "range"
    assert fit("1822", "18-20") != "range" and fit("2018", "18-20") != "range" and fit("18", "18-20") == "exact"
    ok = dict(street="same", feed_numbered=True, fresh=True)
    assert pagematch.decide([pagematch.Evidence(inc={"id": 1}, number="range", **ok)]).decision == "strong"


def test_another_kind_of_call_at_one_building_with_two_of_our_rigs_stays_apart(tmp_path):
    """A medical call open at a big building with two of our rigs; a page for an alarm there names those two and two
    more: ours go to every call, so two of them prove nothing against the other kind of call."""
    rig = Rig(tmp_path)
    # PCFD dispatching asks; in 60 Control dispatching this page is that call's (#1665, tests/test_page_later.py)
    rig.cad.auto.set_mode("pcfd", "test")
    own = rig.cad.sources._own_units()
    assert {"E61", "E62"} <= own
    a = feed_event(rig, "A1", "24 EXAMPLE DR PORT_CHESTER", ("E61", "E62"), typ="BLS")
    rig.at(90)
    p = rig.page("p1", page(where="2424 Example Drive", units="Engine 61, Engine 62, Engine 63, Ladder 31",
                            what="an activated fire alarm"))["id"]
    assert p != a
    ok = dict(street="same", feed_numbered=True, fresh=True, number="doubled", family="differ", units="own")
    assert pagematch.decide([pagematch.Evidence(inc={"id": 1}, shared=2, page_units=4, **ok)]).decision != "strong"
    assert pagematch.decide([pagematch.Evidence(inc={"id": 1}, shared=3, page_units=4, **ok)]).decision == "strong"


def test_a_short_number_is_never_a_range_run_together():
    assert pagematch.number_fit("24", "2-4") != "range" and pagematch.number_fit("46", "4-6") != "range"
    ok = dict(feed_numbered=True, fresh=True, number="range")
    assert pagematch.decide([pagematch.Evidence(inc={"id": 1}, street="snapped", **ok)]).decision != "strong"


def test_a_misheard_street_and_another_number_never_join_on_the_units():
    ok = dict(street="snapped", feed_numbered=True, fresh=True, shared=4, page_units=4)
    assert pagematch.decide([pagematch.Evidence(inc={"id": 1}, number="other", **ok)]) is None
    assert pagematch.decide([pagematch.Evidence(inc={"id": 1}, number="near", **ok)]).decision == "strong"


def test_a_border_street_by_name_alone_needs_the_place_number():
    ok = dict(street="same", feed_numbered=True, fresh=True, shared=4, page_units=4, town="differ", town_near=True,
              town_border=True)
    assert pagematch.decide([pagematch.Evidence(inc={"id": 1}, number="near", **ok)]) is None
    assert pagematch.decide([pagematch.Evidence(inc={"id": 1}, number="doubled", **ok)]).decision == "strong"
    ok = dict(street="same", feed_numbered=True, fresh=True, shared=4, page_units=4, feed_town_ok=False)
    assert pagematch.decide([pagematch.Evidence(inc={"id": 1}, number="doubled", feed_town_border=True, **ok)]
                            ).decision == "strong"
    assert pagematch.decide([pagematch.Evidence(inc={"id": 1}, number="near", feed_town_border=True, **ok)]) is None
