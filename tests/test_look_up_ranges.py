"""A house-number range typed in the place search ("104-108 example"): the app's look-up, a note's "@" and the location
box (sizeup/geo/places.py PlaceIndex._ranged). Invented data only: the gazetteer of tests/test_api_v1_places.py (Example
Ave, its numbers 100-110) with a second landmark whose address is a range."""
from __future__ import annotations

import sqlite3

import pytest

from sizeup import docstore
from sizeup.api.v1.tokens import Keys
from sizeup.cad.api import CadApi
from sizeup.geo.gazetteer import Gazetteer
from sizeup.geo.places import PlaceIndex, typed_range
from tests.test_api_v1_places import ON, SECRET, gazetteer, search, size_up
from tests.test_api_v1_reads import LAT, LON, seed, v1_for
from tests.test_own_buildings import act
from tests.test_preplan_docs import png, upload

MID = LAT + 106 * 0.00009                  # between 104 and 108: 44 m apart, gazetteer.RANGE_MID_M


def make(tmp_path, landmark=False, ask=None):
    c, ids = seed(tmp_path)
    gazetteer(tmp_path / "gaz.sqlite")
    if landmark:
        db = sqlite3.connect(tmp_path / "gaz.sqlite")
        db.execute("INSERT INTO landmarks (name, category, address, muni, lat, lon, source, aliases) VALUES "
                   "('Sample Lofts', 'apartments', '106-108 Example Ave', 'Port Chester', ?, ?, 'osm', '')", (MID, LON))
        db.commit()
        db.close()
    ix = PlaceIndex(Gazetteer(tmp_path / "gaz.sqlite"))
    c.place_source = lambda: ix
    c.lookup.keys = Keys({"t": SECRET})
    c.addrs.catch_up()
    c.v1 = v1_for(c, **ON)
    return c


def address(c, q):
    """The first address found, and what is above it."""
    items = search(c, q)["items"]
    return next(p for p in items if p["kind"] == "address")


@pytest.fixture
def cad(tmp_path):
    return make(tmp_path)


@pytest.mark.parametrize("q", ["104-108 example ave", "104 - 108 example ave", "104-108 example", "104-108 exa",
                               "104-108 Example Avenue, Port Chester", "104-108 example ave port chester",
                               "104-108 exmaple ave"])
def test_a_range_finds_the_address_between_its_ends(cad, q):
    found = search(cad, q)["items"]
    assert (found[0]["kind"], found[0]["label"]) == ("place", "Example School")          # at 104: the same building
    got = found[1]
    assert (got["kind"], got["label"], got["town"], got["approximate"]) == (
        "address", "104-108 Example Ave", "Port Chester", False)
    assert got["lat"] == pytest.approx(MID, abs=1e-6)


def test_a_short_end_and_a_range_with_no_points_of_its_own(cad):
    got = address(cad, "103-05 example")
    assert (got["label"], got["approximate"]) == ("103-05 Example Ave", True)


def test_a_named_place_at_the_range_comes_first(tmp_path):
    cad = make(tmp_path, landmark=True)
    found = search(cad, "104-108 example")["items"]
    assert [(p["kind"], p["label"]) for p in found[:3]] == [
        ("place", "Example School"), ("place", "Sample Lofts"), ("address", "104-108 Example Ave")]


def test_a_building_of_ours_at_the_range_comes_first(cad):
    ring = [[LON + dx, MID + dy] for dx, dy in ((0, 0), (0.0001, 0), (0.0001, 0.0001), (0, 0.0001), (0, 0))]
    act(cad, "add", name="Specimen Hall", addresses=["104-108 Example Ave"], geometry={"type": "Polygon", "coordinates": [ring]})
    cad.own_buildings.settle()
    found = search(cad, "104-108 example")["items"]
    assert (found[0]["kind"], found[0]["label"], found[0]["detail"]) == ("place", "Specimen Hall", "104-108 Example Ave")


@pytest.mark.parametrize("filed", ["104-108 Example Ave", "106 Example Ave", "108 Example Ave"])
def test_what_is_filed_under_the_range_or_a_number_shows(cad, tmp_path, filed):
    cad.preplan_docs.store = docstore.FsDocStore(tmp_path / "docs")
    api = CadApi(cad)
    api.iid = None
    code, out = upload(api, png(), title="Invented plan", where=filed)
    assert code == 200, out
    cad.premise.create({"where": filed, "text": "Invented hazard", "category": "hazard", "operator": "Casey"})
    cad.create({"type": "ALARM", "address": filed, "lat": MID, "lon": LON, "operator": "Casey"})
    cad.addrs.catch_up()
    place = address(cad, "104-108 example")
    subject = cad.lookup.subject(place)
    assert subject["bldg_key"] == "104-108|example ave|port chester"
    assert [d["title"] for d in cad.preplan_docs.for_incident(subject, "admin")] == ["Invented plan"]
    body = size_up(cad, place)
    assert [n["text"] for n in body["premise"]] == ["Invented hazard"] and body["history"]["total"] >= 1


def test_the_note_search_and_the_location_box_find_it_while_typed(tmp_path):
    cad = make(tmp_path, landmark=True)
    assert [h["label"] for h in cad.search_places({"q": ["104-108 exam"]})["places"]][-1] == "104-108 Example Ave"
    cad.geocoder = lambda q: []
    got = cad.geocode("104-108 exam")["matches"]
    assert sorted((m["kind"], m["label"]) for m in got) == [                  # (Greenwich's: as for a single number)
        ("address", "104-108 Example Ave, Greenwich"), ("address", "104-108 Example Ave, Port Chester"),
        ("place", "Example School"), ("place", "Sample Lofts")]
    assert next(m for m in got if m["label"].endswith("Port Chester"))["street_address"] == "104-108 Example Ave"
    # an address the gazetteer placed: the box's answer as it was, nothing added
    mine = {"label": "104-108 Example Ave", "kind": "address", "house_number": "104-108", "street": "Example Ave",
            "lat": MID, "lon": LON, "municipality": "Port Chester", "confidence": 1.0, "precision": "exact"}
    cad.geocoder = lambda q: [mine]
    assert [m["kind"] for m in cad.geocode("104-108 example ave")["matches"]] == ["address"]


@pytest.mark.parametrize("text", ["189-1/2 example ave", "189 - 1/2 example ave", "10-200 example ave",
                                  "12-4 example ave", "105-108 example ave", "104 example ave", "104-108"])
def test_what_is_no_range_is_not_read_as_one(text):
    assert typed_range(text) is None
