"""Two streets of one town that differ by a direction only ("Wyman St" and "Wyman St N") are never one place: a second
address is never taken into the other's card. Street names from the public gazetteer, house numbers invented."""

from __future__ import annotations

import itertools
import re
from pathlib import Path

import pytest

from sizeup.cad import sources as src
from sizeup.cad import streetnotices
from sizeup.geo.gazetteer import Gazetteer
from sizeup.geo.pagegeo import locate_page
from sizeup.intel import engine
from sizeup.pagepick import SAME, heard_apart
from tests.samecall import MODES, Call, County, Page
from tests.test_page_duplicates import gaz  # noqa: F401 - the made-up street map

pytestmark = pytest.mark.hand_dispatch_gate

REAL = Path(__file__).resolve().parents[1] / "data" / "gazetteer.sqlite"
WYMAN = ("Wyman St", "Wyman St N")


@pytest.fixture(scope="module")
def real():
    return Gazetteer(REAL)


@pytest.fixture
def mapped(monkeypatch):
    def put(by_town):
        monkeypatch.setattr(src, "STREETS", src.STREETS)
        monkeypatch.setattr(src, "TWINS", src.TWINS)
        src.set_streets(by_town)
    return put


def plain(name: str) -> str:
    return re.sub(r"\s*\(.*?\)", "", name)


def direction_pairs(by_town: dict) -> list[tuple[str, str, str]]:
    out = []
    for town, names in by_town.items():
        by: dict[tuple, dict] = {}
        for name in names:
            _, pre, suffix, words, post = src._street(plain(name))
            by.setdefault((suffix, words), {}).setdefault((pre, post), plain(name))
        out += [(town, a, b) for ways in by.values() for a, b in itertools.combinations(ways.values(), 2)]
    return out


def test_no_pair_of_the_towns_is_joined_in_either_order(gaz, mapped, real):  # noqa: F811
    by_town = real.streets_by_town()
    pairs = direction_pairs(by_town)
    assert len(by_town) == 8 and len(pairs) > 120
    rig = Call(gaz, MODES[0])
    rig.county(eid="A1", location="12 QUILL RD PORT_CHESTER", kind="ALARM/COMM", units=("E62", "E64"))
    iid = rig.cad.store.one("SELECT incident_id AS i FROM source_reports WHERE source = 'county'")["i"]
    rig.heard("Port Chester Fire Department, Engine 62, Engine 64, respond to a fire alarm, 40 Olive Street.", "pc")
    paged = rig.cad.store.one("SELECT incident_id AS i FROM source_reports WHERE source = 'paging'")["i"]
    assert paged != iid
    mapped(by_town)
    rig.cad.street_source = None
    now, sources = rig.clock.t + 40, rig.cad.sources
    hidden = []

    def joins(source: str, stored: str, said: str) -> bool:
        with rig.cad.store.tx() as db:
            db.execute("UPDATE incidents SET address = ?, address_raw = ?, geo_label = '', place_address = '' "
                       "WHERE id = ?", (stored, stored, iid if source == "paging" else paged))
        if sources.match(source, now, said, ["E62", "E64"])[0] is not None:
            return True
        if source != "paging":
            return False
        record = {"lines": [f"respond to a fire alarm, {said}."], "f": {}, "units": ["Engine 62", "Engine 64"]}
        return bool(sources._evidence(rig.cad.store.incident(iid), {"location": stored}, said, record).street)

    assert joins("paging", "12 QUILL RD PORT_CHESTER", "12 Quill Road")               # (the join does answer)
    assert joins("county", "12 Quill Road, Port Chester", "12 QUILL RD PORT_CHESTER")
    for town, a, b in pairs:
        tag = town.upper().replace(" ", "_")
        for one, two in ((a, b), (b, a)):
            county, page = f"12 {one.upper()} {tag}", f"12 {two}"
            if joins("paging", county, page):
                hidden.append(("county first", county, page))
            if joins("county", f"{page}, {town}", county):
                hidden.append(("page first", page, county))
            assert not src.same_place(county, page) and heard_apart(county, page) != SAME, (county, page)
    assert not hidden, hidden[:10]


@pytest.mark.parametrize("order", ["county first", "page first"])
@pytest.mark.parametrize("county, page", [
    ("12 WYMAN ST N RYE_BROOK", "12 Wyman Street"), ("12 WYMAN ST RYE_BROOK", "12 Wyman Street North"),
    ("12 WYMAN ST RYE_BROOK", "12 North Wyman Street"), ("12 N WYMAN ST RYE_BROOK", "12 Wyman Street")])
def test_two_cards_each_marked_possibly_the_same(gaz, mapped, county, page, order):  # noqa: F811
    rig = Call(gaz, MODES[0])
    mapped({"Rye Brook": list(WYMAN)})
    rig.cad.street_source = None
    typed = lambda: rig.county_report("A1", _county(county))
    heard = lambda: rig.page_report(_page(page))
    first, second = (typed, heard) if order == "county first" else (heard, typed)
    rig.at(0)
    one = first()
    rig.at(40)
    two = second()
    assert rig.relation(one(), two()) == "noted"


def _county(where: str):
    return County(where, "ALARM/COMM", ("E62", "E64"))


def _page(where: str):
    return Page(f"Rye Brook Fire Department, Engine 62, Engine 64, respond to a fire alarm, {where}.", "rb")


@pytest.mark.parametrize("first, second", [("12 WYMAN ST RYE_BROOK", "12 WYMAN ST N RYE_BROOK"),
                                           ("12 WYMAN ST N RYE_BROOK", "12 WYMAN ST RYE_BROOK")])
def test_a_county_correction_between_the_two_moves_the_card(gaz, mapped, first, second):  # noqa: F811
    rig = Call(gaz, MODES[0])
    mapped({"Rye Brook": list(WYMAN)})
    rig.cad.street_source = None
    on = rig.county_report("A1", _county(first))
    before = rig.cad.store.incident(on())["address"]
    rig.clock.t += 30
    rig.change_("A1", location=second)
    after = rig.cad.store.incident(on())["address"]
    assert before != after and (" N" in f"{after.split(',')[0]} ") is (" N " in second)


@pytest.mark.parametrize("a, b", [("12 Wyman St", "12 Wyman St N"), ("12 N Wyman St", "12 Wyman St")])
def test_a_closure_and_an_intel_place_are_not_carried_across(mapped, a, b):
    mapped({"Rye Brook": list(WYMAN)})
    road = lambda text: ("rye brook", streetnotices.streets({"address": text}))
    assert not streetnotices.on(road(a), road(b)) and streetnotices.on(road(a), road(a))
    said = a.replace("St", "Street")
    incident = {"address": f"{b}, Rye Brook", "address_raw": "", "lat": 41.0, "lon": -73.68}
    assert not engine.fire_street_said(incident, [f"water on {said.split(' ', 1)[1]}"], own=frozenset({"rye brook"}))
    assert engine.fire_street_said(incident, [f"water on {b.split(' ', 1)[1]}"], own=frozenset({"rye brook"}))
    ka, kb = src.place_key(a), src.place_key(b)
    assert not src._same_street(ka[2:], kb[2:], ("rye brook",))


@pytest.mark.parametrize("said, label", [("12 Wyman Street North", "12 Wyman St N"),
                                         ("12 Wyman Street", "12 Wyman St")])
def test_the_geocoder_takes_the_street_as_said(real, said, label):
    got = locate_page(real, f"Rye Brook Fire Department, respond to a fire alarm, {said}.", ("Rye Brook",))
    assert got.confirmed and got.best.match.label == f"{label}, Rye Brook"


@pytest.mark.parametrize("said", ["12 Wyman Street South", "12 Ridge Street North"])
def test_a_direction_the_map_has_not_is_not_confirmed(real, said):
    got = locate_page(real, f"Port Chester Fire Department, respond to a fire alarm, {said}.",
                      ("Rye Brook",) if "Wyman" in said else ("Port Chester",))
    assert not got.confirmed, got.best.match.label
