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
           (6, "central ridge rd", "Central Ridge Rd"), (7, "dunmore hill st", "Dunmore Hill St")]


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
            + addrs(6, PC, 41.04, range(10, 50, 2)) + addrs(7, PC, 41.06, range(10, 50, 2)))
    db.executemany("INSERT INTO addresses VALUES (?,?,?,?,?,?,?)", rows)
    lines = [(s, m, [[-73.68, la], [-73.67, la]]) for s, m, la in
             [(1, PC, 41.00), (2, PC, 41.01), (3, OUT, 41.05), (4, PC, 41.02), (5, RB, 41.03), (6, PC, 41.04), (7, PC, 41.06)]]
    db.executemany("INSERT INTO lines VALUES (?,?,?)", [(s, m, json.dumps(c)) for s, m, c in lines])
    db.commit()
    db.close()
    return locator(Gazetteer(path))


def best(loc, text):
    return loc.locate(text, HOME, only=True).best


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


def test_number_not_on_the_street_has_no_address_precision(loc):
    b = best(loc, "respond to 9000 Quilltonia")
    assert b is None or (b.match.kind != "address" and b.how != "street stem")
    b = best(loc, "respond to 413 Quilltonia")          # inside its numbers, no point: the street, not an address
    assert b is not None and b.match.kind == "street" and b.match.precision == "street"
    assert b.match.street == "Quilltonia Ridge Ave"


def test_common_town_and_radio_word_stems_are_none(loc):
    for text in ("respond to 20 Central", "respond to 20 Rye", "respond to 20 Engine", "respond to 20 Dispatch"):
        b = best(loc, text)
        assert b is None or b.how != "street stem", text


def test_a_two_word_stem_places_its_street(loc):
    b = best(loc, "respond to 14 Dunmore Hill")
    assert b is not None and b.match.street == "Dunmore Hill St"


def test_the_radio_place_reads_number_n_comma_stem(loc):
    from sizeup.intel.place import Locator, has_cue
    assert has_cue("Number 8, Zorbel") and not has_cue("Number 8, car")
    p = Locator(loc.gaz).locate("Number 8, Zorbel", {"towns": [PC, RB], "system": "x", "service": "police"})
    assert p is not None and p.precision == "address" and p.label.startswith("8 Zorbel Ave")
