"""A street said by the START of its name ("411 Quilltonia" for "411 Quilltonia Ridge Ave"): placed only when one street
of the allowed towns starts with the words and the number is on it. Invented streets, no network."""

from __future__ import annotations

import json
import sqlite3

import pytest

from sizeup.geo.gazetteer import SCHEMA, Gazetteer
from sizeup.geo.pagegeo import locator

PC, RB, OUT = "Port Chester", "Rye Brook", "Greenwich"
HOME = (PC,)
STREETS = [(1, "quilltonia ridge ave", "Quilltonia Ridge Ave"), (2, "zorbel ave", "Zorbel Ave"),
           (3, "zorbel ct", "Zorbel Ct"), (4, "marlowe oak rd", "Marlowe Oak Rd"), (5, "marlowe pine rd", "Marlowe Pine Rd"),
           (6, "central ridge rd", "Central Ridge Rd"), (7, "dunmore hill st", "Dunmore Hill St"),
           (8, "tango plaza", "Tango Plaza"), (9, "marker hill rd", "Marker Hill Rd"), (10, "vesper crest ln", "Vesper Crest Ln")]


def addrs(sid, muni, lat, nums):
    return [(sid, n, "", muni, lat, -73.68 + k * 0.0002, 1) for k, n in enumerate(nums)]


@pytest.fixture(scope="module")
def loc(tmp_path_factory):
    path = tmp_path_factory.mktemp("gaz") / "stem.sqlite"
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    db.execute("INSERT INTO meta VALUES ('sources', '[]')")
    db.executemany("INSERT INTO streets VALUES (?,?,?)", STREETS)
    rows = (addrs(1, PC, 41.00, range(400, 440, 2)) + addrs(2, PC, 41.01, range(2, 30, 2)) + addrs(3, OUT, 41.05, range(2, 30, 2))
            + addrs(4, PC, 41.02, range(10, 50, 2)) + addrs(5, RB, 41.03, range(10, 50, 2))
            + addrs(6, PC, 41.04, range(10, 50, 2)) + addrs(7, PC, 41.06, range(10, 50, 2))
            + addrs(8, PC, 41.07, range(1, 1000)) + addrs(9, PC, 41.08, range(1, 20)) + addrs(10, PC, 41.09, range(2, 30, 2))
            + addrs(10, RB, 41.10, range(2, 30, 2)))
    db.executemany("INSERT INTO addresses VALUES (?,?,?,?,?,?,?)", rows)
    lines = [(s, m, [[-73.68, la], [-73.67, la]]) for s, m, la in
             [(1, PC, 41.00), (2, PC, 41.01), (3, OUT, 41.05), (4, PC, 41.02), (5, RB, 41.03), (6, PC, 41.04), (7, PC, 41.06), (8, PC, 41.07), (9, PC, 41.08),
                           (10, PC, 41.09), (10, RB, 41.10)]]
    db.executemany("INSERT INTO lines VALUES (?,?,?)", [(s, m, json.dumps(c)) for s, m, c in lines])
    db.commit()
    db.close()
    return locator(Gazetteer(path))


def best(loc, text, home=HOME):
    return loc.locate(text, home, only=True).best


def test_unique_stem_with_a_known_address_is_placed_at_it(loc):
    b = best(loc, "respond to 412 Quilltonia")
    assert b is not None and b.match.label == "412 Quilltonia Ridge Ave, Port Chester"
    assert b.match.precision == "exact" and b.how == "street stem"


def test_number_n_comma_stem_places_the_in_scope_street(loc):
    b = best(loc, "number 8, Zorbel")
    assert b is not None and b.match.street == "Zorbel Ave" and b.match.municipality == PC
    assert b.match.precision == "exact"


def test_two_in_scope_streets_sharing_the_stem_is_no_match(loc):
    b = best(loc, "respond to 12 Marlowe")
    assert b is None or b.how != "street stem"


def test_number_not_an_address_point_is_no_match(loc):
    for text in ("respond to 9000 Quilltonia", "respond to 413 Quilltonia"):     # off the street; inside it, no point
        b = best(loc, text)
        assert b is None or b.how != "street stem", text


@pytest.mark.parametrize("text", ["ten-4 tango", "10-8 tango", "tac 2 tango", "two tango", "bravo 4 tango", "at 0900 tango",
                                  "at 1430 tango", "sector 7 marker", "engine 4 tango", "car 12 tango", "unit 5 Quilltonia",
                                  "medic 3 Quilltonia", "we have 2 Quilltonia", "victor 6 Quilltonia"])
def test_codes_times_counts_and_unit_prefixes_place_nothing(loc, text):
    b = best(loc, text)
    assert b is None or b.how != "street stem", text


@pytest.mark.parametrize("text, street", [("respond to 411 Tango", "Tango Plaza"), ("going to 77 Tango", "Tango Plaza"),
                                         ("at 12 Marker Hill", "Marker Hill Rd"), ("number 8, Zorbel", "Zorbel Ave"),
                                         ("in front of 14 Dunmore Hill", "Dunmore Hill St"), ("no 8 Zorbel", "Zorbel Ave")])
def test_a_cue_right_before_the_number_places_it(loc, text, street):
    b = best(loc, text)
    assert b is not None and b.match.street == street and b.match.precision == "exact"


def test_a_multi_town_stem_street_is_never_picked_blindly(loc):
    assert best(loc, "respond to 10 Vesper", (PC, RB)) is None or best(loc, "respond to 10 Vesper", (PC, RB)).how != "street stem"
    b = best(loc, "respond to 10 Vesper", (PC,))          # one home town: its own
    assert b is not None and b.how == "street stem" and b.match.municipality == PC
    b = best(loc, "respond to 10 Vesper", ())             # unscoped, two towns: none
    assert b is None or b.how != "street stem"
    b = best(loc, "respond to 412 Quilltonia", ())        # unscoped, one town: placed
    assert b is not None and b.how == "street stem" and b.match.municipality == PC


def test_a_stem_next_to_a_good_address_leaves_the_address(loc):
    b = best(loc, "respond to 412 Quilltonia Ridge Ave")
    assert b is not None and b.how != "street stem" and b.match.label.startswith("412 Quilltonia Ridge Ave")


def test_common_town_and_radio_word_stems_are_none(loc):
    for text in ("respond to 20 Central", "respond to 20 Rye", "respond to 20 Engine", "respond to 20 Dispatch",
                 "respond to 20 Victor"):
        b = best(loc, text)
        assert b is None or b.how != "street stem", text


def test_a_two_word_stem_places_its_street(loc):
    b = best(loc, "respond to 14 Dunmore Hill")
    assert b is not None and b.match.street == "Dunmore Hill St"


def test_the_radio_place_reads_number_n_comma_stem(loc):
    from sizeup.intel.place import Locator, has_cue
    assert has_cue("Number 8, Zorbel") and not has_cue("Number 8, car")
    assert not any(has_cue(t) for t in ("no 911 calls", "number 2 engine", "no 2 vehicles", "number 8 Zorbel"))
    p = Locator(loc.gaz).locate("Number 8, Zorbel", {"towns": [PC, RB], "system": "x", "service": "police"})
    assert p is not None and p.precision == "address" and p.label.startswith("8 Zorbel Ave")
