"""#1181, the last round's six (and the editor's note). Invented addresses and names."""
from __future__ import annotations

import pytest

from sizeup.cad.store import CadError
from tests.test_api_v1_site import cad  # noqa: F401 - fixtures
from tests.test_own_buildings import act, big, live, target, town  # noqa: F401
from tests.test_own_buildings_review import Gaz, bldg, county, key, linked, point, refresh, row
from tests.test_own_buildings_rules import at, keyed
from tests.test_preplan import DLAT, LON, fake_gis, lat_of, square
from tests.test_preplan_docs import png

# ours, large (about 33 m), and a small neighbour against it at "102": the county then draws the two as one
LARGE = square(lat_of(100), LON, 0.00015, 0.00006)
SMALL = square(lat_of(100) + 0.00017, LON, 0.00002, 0.00006)
FUSED = square(lat_of(100) + 0.00002, LON, 0.00017, 0.00006)
NEXT = lat_of(100) + 0.00017


def fused_town(town, points: bool):
    town.gis = fake_gis(numbers=(), parcels=False, more_buildings=[bldg(LARGE, fid=1), bldg(SMALL, fid=2)])
    if points:
        town.footprints.gaz = Gaz({100: lat_of(100), 102: NEXT})
    b = act(town, "edit", ref="buildings/1", name="Hall")["buildings"][0]
    refresh(town, [bldg(FUSED, fid=9)])
    return b


@pytest.mark.parametrize("points", [True, False], ids=["address point", "earlier building"])
def test_keeping_ours_hides_no_neighbour_however_small(town, points):
    b = fused_town(town, points)
    with pytest.raises(CadError, match="merge") as e:
        act(town, "decide", id=b["id"], version=1, take="ours")
    assert [a.split(",")[0] for a in e.value.disappear] == (["102 Example Ave"] if points else [])


def test_the_outline_can_be_drawn_out_and_that_settles_it(town):
    b = fused_town(town, True)
    part = square(lat_of(100) + 0.00001, LON, 0.000155, 0.00006)          # a little more, not the neighbour
    out = act(town, "edit", id=b["id"], version=1, geometry=part)["buildings"][0]
    assert out["decision"] is not None and any(f["geometry"] == FUSED for f in town.gis.features("buildings"))
    out = act(town, "edit", id=b["id"], version=2, geometry=FUSED)["buildings"][0]
    assert out["decision"] is None and [f["id"] for f in town.gis.features("buildings")] == [f"own-{b['id']}"]


def test_merging_with_the_fused_outline_settles_it(town):
    b = fused_town(town, True)
    out = act(town, "merge", sources=[{"id": b["id"], "version": 1}, {"ref": "buildings/9"}])
    assert live(out)[0]["decision"] is None
    assert town.own_buildings.listing("decision")["decisions"] == 0


@pytest.mark.parametrize("how", ["name", "outline"])
def test_a_document_with_no_building_stays_on_the_neighbours_call(cad, how):
    cad.gis = fake_gis(numbers=(100, 101))
    here = {"bldg_key": "", "addr_key": None, "label": "", "lat": lat_of(101), "lon": LON, "spot": True}
    cad.preplan_docs.upload({"kind": "floor_plan", "title": "floor", "_ctx": here, "_may": "admin", "operator": "x"}, png())
    on = lambda: [d["title"] for d in cad.preplan_docs._at(key(100), lat_of(100), LON)]  # noqa: E731
    assert on() == ["floor"]
    body = {"name": "Sample"} if how == "name" else {"geometry": big(101, 0.00003)}
    act(cad, "edit", **county(101), **body)
    assert on() == ["floor"]


def test_an_undo_leaves_what_was_filed_on_a_call(town):
    out = act(town, "merge", sources=[county(100), county(102)])
    pid = town.preplan.create({"kind": "fdc", "label": "filed", "lat": lat_of(102), "lon": LON,
                               "where": "100 Example Ave", "link": "call"})["point"]["id"]
    assert row(town, pid)["bldg_key"] == key(100)
    act(town, "undo", change=out["change"])
    assert row(town, pid)["bldg_key"] == key(100) and "filed" in keyed(town, 100)


def test_a_retired_site_under_the_pin_leaves_the_calls_own_address_lit(town):
    town.footprints.gaz = Gaz({100: lat_of(100), 102: lat_of(102)})
    act(town, "retire", **county(100))
    got = town.footprints.for_incident({"address": "102 Example Ave", "lat": lat_of(100), "lon": LON})
    assert got and [f["geometry"] for f in got["footprints"]] == [square(lat_of(102), LON)]


def test_an_address_of_ours_lists_what_stands_in_it(town):
    act(town, "edit", **county(100), addresses=["100 Example Ave", "104 Example Ave"])
    point(town, 100, "standing", where="300 Example Ave", link="call")
    got = town.preplan.get({"where": ["104 Example Ave"]}, "admin")
    assert [p["label"] for p in got["points"]] == ["standing"] == at(town, 104)


def test_a_large_building_fused_with_a_small_neighbour_is_shown_at_once(town):
    fused_town(town, True)                       # alike enough in shape to pass for ours: still a neighbour taken in
    assert any(f["geometry"] == FUSED for f in town.gis.features("buildings"))
    got = town.footprints.for_incident({"address": "102 Example Ave", "lat": NEXT, "lon": LON})
    assert got and got["footprints"]
