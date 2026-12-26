"""Which building something added from the app is filed under (#1327): the outline and how it was found are sent before
anything is saved, and a spot in no outline is never filed under the nearest building. Everything is invented."""
from __future__ import annotations

from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.switches import Switches
from sizeup.cad import buildings, siteinfo
from tests.test_api_v1_places import with_places
from tests.test_api_v1_reads import LON, TICK, resolver
from tests.test_api_v1_site import add_doc, add_point, cad, change, get_site, req, v1  # noqa: F401 - fixtures
from tests.test_preplan import fake_gis, lat_of, square

INSIDE = {"lat": lat_of(100), "lon": LON}
BESIDE = {"lat": lat_of(100) + 0.00005, "lon": LON}          # outside every outline, 100's the nearest
KEY = "100|example ave|port chester"


def row(cad, table, iid):
    return cad.store.one(f"SELECT * FROM {table} WHERE id = ?", (int(iid),))


def filed(r):
    return r["bldg_key"], r["building_ref"]


def building(v1, at):
    return get_site(v1, "jordan", at)[1]["building"]


def point(v1, cad, **body):
    status, got = add_point(v1, **body)
    assert status == 200, got
    return row(cad, "preplan_points", got["point"]["id"])


def doc(v1, cad, **body):
    status, got = add_doc(v1, **body)
    assert status == 200, got
    return row(cad, "preplan_docs", got["document"]["id"])


def test_the_outline_and_how_it_was_found_come_with_the_building(v1, cad):
    none = building(v1, INSIDE)
    assert (none["match"], none["outline"], [c["id"] for c in none["choices"]]) == ("none", None, ["point"])
    cad.gis = fake_gis()
    inside, beside = building(v1, INSIDE), building(v1, BESIDE)
    assert (inside["match"], beside["match"]) == ("inside", "nearest")
    assert inside["outline"]["type"] == "Polygon" and beside["outline"] == inside["outline"]
    assert [(c["label"].split(",")[0], c["spot"]) for c in beside["choices"]] == [("100 Example Ave", False),
                                                                                 ("Not on the map", True)]


def test_a_spot_in_no_outline_is_filed_by_itself_unless_the_building_is_chosen(v1, cad):
    cad.gis = fake_gis()
    for site in ({**BESIDE}, None):
        assert filed(point(v1, cad, **BESIDE, site=site)) == ("", None)
    assert filed(doc(v1, cad, site=BESIDE)) == ("", None)
    chosen = {**BESIDE, "choice": building(v1, BESIDE)["choices"][0]["id"]}
    assert filed(point(v1, cad, **BESIDE, site=chosen)) == (KEY, "buildings/7100")
    assert filed(doc(v1, cad, site=chosen)) == (KEY, "buildings/7100")


def test_not_on_the_map_is_taken_inside_an_outline_too_and_a_stale_choice_is_refused(v1, cad):
    cad.gis = fake_gis()
    assert filed(point(v1, cad, **INSIDE, site=INSIDE)) == (KEY, "buildings/7100")
    spot = {**INSIDE, "choice": "point"}
    assert filed(point(v1, cad, **INSIDE, site=spot)) == ("", None)
    assert filed(doc(v1, cad, site=spot)) == ("", None)
    stale = {**INSIDE, "choice": "b0000000000000000"}
    for status, got in (add_point(v1, site=stale, **INSIDE), add_doc(v1, site=stale)):
        assert (status, got["error"]["code"]) == (409, "building_changed")


def test_moving_or_resending_a_spot_never_moves_it_under_the_neighbour(v1, cad):
    cad.gis = fake_gis()
    p = point(v1, cad, **BESIDE, site=BESIDE)
    for version, at in ((1, BESIDE), (1, {"lat": BESIDE["lat"] + 0.00001, "lon": LON})):
        assert change(v1, "points", p["id"], version=version, **at)[0] == 200
        assert filed(row(cad, "preplan_points", p["id"])) == ("", None)
    mine = point(v1, cad, **INSIDE, site=INSIDE)
    assert change(v1, "points", mine["id"], version=1, **BESIDE)[0] == 200
    assert filed(row(cad, "preplan_points", mine["id"])) == (KEY, "buildings/7100")


def test_a_place_found_by_address_has_that_addresses_outline(cad, tmp_path):
    with_places(cad, tmp_path / "gaz.sqlite")
    cad.addrs.catch_up()
    v1 = V1(switches=Switches(lambda: True, lambda: {"reads": True, "lookup": True, "site_info": True}), resolver=resolver,
            cad=cad, limits=Limits(clock=lambda: float(next(TICK))))
    found = req(v1, "GET", "/api/v1/places", query="q=106+example+ave")[1]["items"][0]
    cad.gis = fake_gis(more_buildings=({"type": "Feature", "id": 1, "properties": {},
                                        "geometry": square(found["lat"], found["lon"])},))
    b = req(v1, "GET", "/api/v1/site", query=f"place={found['id']}", template="/api/v1/site")[1]["building"]
    assert (b["match"], b["outline"]["type"]) == ("address", "Polygon")
    assert b["label"].startswith("106 Example Ave") and b["choices"][0]["label"] == b["label"]
    p = point(v1, cad, lat=found["lat"], lon=found["lon"], site={"place": found["id"]})
    assert p["building_ref"] == "buildings/1" and p["bldg_key"].startswith("106|")


def test_several_outlines_of_one_address_are_one_geometry():
    a, b = square(1.0, 1.0), square(2.0, 2.0)
    assert buildings._one([a, b]) == {"type": "MultiPolygon", "coordinates": [a["coordinates"], b["coordinates"]]}
    assert buildings._one([a]) == a and buildings._one([]) is None


def test_a_file_refused_for_its_place_counts_towards_the_days_refusals(v1, cad, monkeypatch):
    monkeypatch.setattr(siteinfo, "REFUSED_A_DAY", 1)
    status, got = add_doc(v1, lat=INSIDE["lat"] + 1, lon=LON)
    assert status == 400, got
    status, got = add_doc(v1)
    assert (status, got["error"]["code"]) == (429, "daily_limit")


def test_a_point_of_a_building_with_no_address_stays_its_own_inside_the_neighbours_outline(v1, cad):
    cad.gis = fake_gis(parcels=(102,))                       # 100 has no address, 102 has one
    p = point(v1, cad, lat=lat_of(102), lon=LON, site=INSIDE)
    assert filed(p) == ("", "buildings/7100")


def test_an_outline_that_cannot_be_read_leaves_the_rest_of_the_site_read(v1, cad, monkeypatch):
    def broken(*_a, **_k):
        raise ValueError("bad outline")
    monkeypatch.setattr(buildings, "find", broken)
    status, got = get_site(v1, "jordan", INSIDE)
    assert status == 200 and got["failed"] == ["building"] and got["points"] == [], got
    assert (got["building"]["match"], got["building"]["outline"]) == ("none", None)


def test_a_point_moved_from_the_app_keeps_a_building_with_no_address_in_the_neighbours_outline(v1, cad):
    cad.gis = fake_gis(parcels=(102,))                       # 100 has no address, 102 has one
    p = point(v1, cad, **INSIDE, site=INSIDE)
    assert change(v1, "points", p["id"], version=1, lat=lat_of(102), lon=LON)[0] == 200
    assert filed(row(cad, "preplan_points", p["id"])) == ("", "buildings/7100")


def test_a_point_moved_from_the_app_keeps_its_address_over_another_building(v1, cad):
    cad.gis = fake_gis()
    p = point(v1, cad, **INSIDE, site=INSIDE)
    assert change(v1, "points", p["id"], version=1, lat=lat_of(102), lon=LON)[0] == 200
    moved = row(cad, "preplan_points", p["id"])
    assert filed(moved) == (KEY, "buildings/7100") and moved["lat"] == round(lat_of(102), 7)
