"""The department's own buildings (#1181, sizeup/cad/ownbuildings.py, docs/buildings-api.md): a layer over the county's
footprints that every reader reads; add, edit, retire, merge, split, undo; what is kept at a building follows it.
Everything is invented (tests/test_preplan.py's Example Ave)."""
from __future__ import annotations

import json

import pytest

from sizeup.cad import buildings
from sizeup.cad.api import CadApi
from sizeup.cad.ownbuildings import Conflict
from sizeup.cad.store import CadError
from sizeup.cloud.access import Identity
from tests.test_api_v1_reads import LON as SITE_LON
from tests.test_api_v1_site import add_doc, add_point, cad as site_cad, get_site, v1  # noqa: F401 - fixtures
from tests.test_cad import make_cad
from tests.test_preplan import DLAT, LON, fake_gis, lat_of, square
from tests.test_address_history import fake_geocode
from tests.test_roles import CASEY, JORDAN, VAL, call, people

cad = site_cad                                   # the app's fixture: a CAD with a document store


def big(n, half_lat=0.00005, half_lon=0.00006, lon=LON):
    return square(lat_of(n), lon, half_lat, half_lon)


def act(c, op, **body):
    return c.own_buildings.act(op, body)


def ref_of(c, n):
    """The county's footprint at N Example Ave."""
    return f"buildings/{7000 + n}"


def target(out, i=-1):
    b = out["buildings"][i]
    return {"id": b["id"], "version": b["version"]}


def live(out):
    return [b for b in out["buildings"] if b["state"] == "live"]


def outlines(c):
    return sorted(str(f["id"]) for f in c.gis.features("buildings"))


@pytest.fixture
def town():
    c = make_cad(geocoder=fake_geocode)
    c.gis = fake_gis()
    return c


# -- nothing of ours: as before ----------------------------------------------------------------------------------------

def test_with_no_building_of_ours_the_county_is_read_as_it_is(town):
    g = town.gis
    rev = g.public()["layers"]
    assert g.features("buildings") == g.data["buildings"]
    assert all(a is b for a, b in zip(g.features("buildings"), g.data["buildings"]))
    assert g.features_in("buildings", (-74, 40, -73, 42)) == g.data["buildings"]
    grid = object()
    assert town.own_buildings.overlay(grid) is grid
    assert town.own_buildings.keys("100|example ave|port chester") == ()
    assert [x["rev"] for x in g.public()["layers"]] == [x["rev"] for x in rev]


# -- the merged read ------------------------------------------------------------------------------------------------------

def test_an_edited_building_replaces_the_countys_for_every_reader(town):
    rev = town.gis._rev("buildings")
    out = act(town, "edit", ref=ref_of(town, 100), geometry=big(100), height_ft=44, floors=4, name="Sample Hall")
    b = out["buildings"][0]
    assert (b["state"], b["height_ft"], b["floors"], b["county"]) == ("live", 44, 4, ["buildings/7100"])
    assert b["addresses"][0].startswith("100 Example Ave")
    assert outlines(town) == ["7102", f"own-{b['id']}"]
    assert town.gis._rev("buildings") != rev
    ours = town.gis.features_in("buildings", (LON - .001, lat_of(100) - .00001, LON + .001, lat_of(100) + .00001))
    assert [f["properties"]["ACTUAL_HEIGHT"] for f in ours] == [44]
    status, raw, *_ = town.gis.get("/api/cad/gis/buildings", f"bbox={LON - .01},{lat_of(95)},{LON + .01},{lat_of(105)}")
    assert status == 200 and sorted(str(f["id"]) for f in json.loads(raw)["features"]) == outlines(town)
    found = buildings.find(town, lat_of(100) + 0.00004, LON)
    assert (found["match"], found["ref"]) == ("inside", b["ref"])
    assert town.surroundings.building({"lat": lat_of(100), "lon": LON})["height_ft"] == 44
    lit = town.footprints.resolve(town.footprints.loc_of({"address": "100 Example Ave", "lat": lat_of(100), "lon": LON}))
    lit = town.footprints._ours(town.footprints.loc_of({"address": "100 Example Ave"}), lit)
    assert [f["ref"] for f in lit["footprints"]] == [b["ref"]]


def test_add_and_provisional_and_the_checks(town):
    spot = act(town, "add", lat=lat_of(110), lon=LON, name="Sample Annex", addresses=["110 Example Ave"])["buildings"][0]
    assert spot["state"] == "provisional" and spot["geometry"] is None and outlines(town) == ["7100", "7102"]
    assert [b["id"] for b in town.own_buildings.listing("provisional")["buildings"]] == [spot["id"]]
    found = buildings.find(town, lat_of(110), LON)
    assert (found["match"], found["outline"], found["bldg_key"]) == ("none", None, "110|example ave|port chester")
    drawn = act(town, "edit", id=spot["id"], version=1, geometry=big(110))["buildings"][0]
    assert drawn["state"] == "live" and drawn["version"] == 2 and f"own-{spot['id']}" in outlines(town)
    bow = {"type": "Polygon", "coordinates": [[[LON, lat_of(120)], [LON + .0001, lat_of(121)], [LON + .0001, lat_of(120)],
                                               [LON, lat_of(121)], [LON, lat_of(120)]]]}
    for body in ({"lat": lat_of(1), "lon": LON}, {"geometry": bow}, {"geometry": big(130, 0.01, 0.01)},
                 {"geometry": {"type": "Point", "coordinates": [LON, lat_of(1)]}}, {"geometry": big(100)},
                 {"geometry": big(110)}, {"geometry": big(130), "floors": 0},
                 {"geometry": big(130), "addresses": ["not an address"]}):
        with pytest.raises(CadError):
            act(town, "add", **body)
    with pytest.raises(CadError, match="county building"):          # growing one over its neighbour is a merge
        act(town, "edit", ref=ref_of(town, 100), geometry=square(lat_of(101), LON, DLAT * 1.5, 0.00006))


def test_the_second_admin_gets_a_conflict(town):
    first = act(town, "edit", ref=ref_of(town, 100), name="One")["buildings"][0]
    with pytest.raises(Conflict) as e:
        act(town, "edit", ref=ref_of(town, 100), name="Two")
    assert (e.value.building, e.value.version) == (first["id"], 1)
    act(town, "edit", id=first["id"], version=1, name="Three")
    with pytest.raises(Conflict) as e:
        act(town, "retire", id=first["id"], version=1)
    assert e.value.version == 2 and town.own_buildings.one(first["id"])["building"]["name"] == "Three"
    with pytest.raises(CadError, match="version"):
        act(town, "edit", id=first["id"], name="Four")


def test_a_preview_writes_nothing(town):
    town.preplan.create({"kind": "fdc", "lat": lat_of(100), "lon": LON, "where": "100 Example Ave"})
    out = town.own_buildings.act("preview", {"op": "retire", "ref": ref_of(town, 100)})
    assert out["preview"] and [m["kind"] for m in out["moves"]] == ["points"] and out["follows"]["points"] == 1
    assert out["buildings"][0]["id"] is None and out["buildings"][0]["state"] == "retired"
    assert outlines(town) == ["7100", "7102"]
    assert not town.store.q("SELECT 1 FROM own_buildings") and not town.store.q("SELECT 1 FROM own_building_changes")


def test_a_county_refresh_is_a_decision_never_applied(town):
    ours = act(town, "edit", ref=ref_of(town, 100), name="Ours")["buildings"][0]
    gone = act(town, "retire", ref=ref_of(town, 102))["buildings"][0]
    assert town.own_buildings.listing("decision")["decisions"] == 0

    def refresh(**heights):
        new = fake_gis()
        for f in new.data["buildings"]:
            f["properties"]["ACTUAL_HEIGHT"] = heights.get(f"b{f['id']}", 30)
        for f in new.data["buildings"]:
            f.pop("id")                                   # (the county's buildings have none)
        town.gis.data["buildings"], town.gis._boxes["buildings"] = new.data["buildings"], new._boxes["buildings"]
        with town.gis._lock:
            town.gis._changed("buildings")
        town.own_buildings.settle()

    refresh()
    assert outlines_of(town) == [ours["ref"].split("/")[1]]           # the same buildings without ids: nothing to decide
    assert town.own_buildings.listing("decision")["buildings"] == []
    refresh(b7100=55, b7102=60)
    asked = {b["id"]: b["decision"] for b in town.own_buildings.listing("decision")["buildings"]}
    assert set(asked) == {ours["id"], gone["id"]}
    assert [x["height_ft"] for x in asked[ours["id"]]["now"]] == [55]
    assert outlines_of(town) == [ours["ref"].split("/")[1]]           # nothing of the county's shows through
    act(town, "decide", id=ours["id"], version=1, take="ours")
    act(town, "decide", id=gone["id"], version=1, take="theirs")
    assert town.own_buildings.listing("decision")["decisions"] == 0
    assert len(outlines_of(town)) == 2                                # ours and the county's 102 again


def outlines_of(c):
    return sorted(str(f.get("id")) for f in c.gis.features("buildings"))


def test_it_survives_a_restart(tmp_path):
    c = make_cad(tmp_path, geocoder=fake_geocode)
    c.gis = fake_gis()
    b = act(c, "edit", ref=ref_of(c, 100), geometry=big(100), name="Kept")["buildings"][0]
    c.shutdown()
    c = make_cad(tmp_path, geocoder=fake_geocode)
    c.gis = fake_gis()
    assert outlines(c) == ["7102", f"own-{b['id']}"]
    c.shutdown()


def test_notes_and_earlier_calls_are_read_from_every_address_of_a_merged_building(town):
    town.premise.create({"where": "102 Example Ave", "text": "Sample note", "operator": "x"})
    old = town.store.create_incident(type="STRU", address="102 Example Ave", lat=lat_of(102), lon=LON)
    town.addrs.key_one(old)
    key = "100|example ave|port chester"
    assert town.premise._at(key, None, None) == [] and town.addrs.building(key, None, None, "example ave|port chester") == []
    out = act(town, "merge", sources=[{"ref": ref_of(town, 100)}, {"ref": ref_of(town, 102)}])
    assert [n["text"] for n in town.premise._at(key, None, None)] == ["Sample note"]
    assert [r["id"] for r in town.addrs.building(key, None, None, "example ave|port chester")] == [old]
    act(town, "undo", change=out["change"])
    assert town.premise._at(key, None, None) == [] and outlines(town) == ["7100", "7102"]


# -- the API --------------------------------------------------------------------------------------------------------------

def test_the_routes_admins_change_everyone_reads(town):
    people(town)
    api = CadApi(town)
    body = {"ref": ref_of(town, 100), "name": "Sample Hall"}
    for who in (VAL, JORDAN):
        assert call(api, "/api/cad/buildings/edit", body, who)[0] == 403
        assert call(api, "/api/cad/buildings/preview", {"op": "edit", **body}, who)[0] == 403
    status, out = call(api, "/api/cad/buildings/edit", body, CASEY)
    assert status == 200, out
    bid = out["buildings"][0]["id"]
    status, out2 = call(api, "/api/cad/buildings/edit", body, CASEY)
    assert status == 409 and (out2["id"], out2["version"], out2["conflict"]) == (bid, 1, True)
    def get(path):
        code, raw, *_ = api.get(path, "", Identity(email=VAL))
        return code, json.loads(raw)
    for path in ("/api/cad/buildings", f"/api/cad/buildings/{bid}", "/api/cad/buildings/history"):
        assert get(path)[0] == 200
    changes = get("/api/cad/buildings/history")[1]["changes"]
    assert [(c["op"], c["buildings"], c["can_undo"]) for c in changes] == [("edit", [bid], True)]
    assert changes[0]["by"] and "@" not in changes[0]["by"]
    assert town.store.q("SELECT * FROM settings_audit WHERE section = 'buildings'")
    assert [r["summary"] for r in town.store.q("SELECT summary FROM user_activity WHERE summary LIKE 'Buildings%'")] \
        == [f"Buildings: edit {bid}"]
    assert call(api, "/api/cad/buildings/undo", {"change": changes[0]["id"]}, CASEY)[0] == 200
    assert outlines(town) == ["7100", "7102"]


# -- the app: what is kept at a place never vanishes from it (#1327) ----------------------------------------------------

A, B = 100, 102


def spot(n):
    return {"lat": lat_of(n), "lon": LON}


def labels(v1, at):
    status, got = get_site(v1, "jordan", at)
    assert status == 200 and got["failed"] == [], got
    return sorted(p["label"] for p in got["points"]), sorted(d["title"] for d in got["documents"])


def test_the_apps_points_follow_edit_merge_split_retire_and_undo(v1, cad):
    cad.addrs.cad.geocoder = fake_geocode
    cad.gis = fake_gis()
    for n, name in ((A, "A"), (B, "B")):
        assert add_point(v1, label=f"point {name}", site=spot(n), **spot(n))[0] == 200
        assert add_doc(v1, title=f"doc {name}", site=spot(n))[0] == 200
    row = cad.store.one("SELECT bldg_key, building_ref FROM preplan_points WHERE label = 'point A'")
    assert row["bldg_key"] == "100|example ave|port chester" and row["building_ref"] == "buildings/7100"
    at_a, at_b = (["point A"], ["doc A"]), (["point B"], ["doc B"])
    both = (["point A", "point B"], ["doc A", "doc B"])
    assert (labels(v1, spot(A)), labels(v1, spot(B))) == (at_a, at_b)
    changes = []

    def do(op, **body):
        out = act(cad, op, **body)
        changes.append(out["change"])
        return out

    edited = do("edit", ref="buildings/7100", geometry=big(A), name="Sample Hall", addresses=["104 Example Ave"])
    assert (labels(v1, spot(A)), labels(v1, spot(B))) == (at_a, at_b)
    at = cad.store.one("SELECT * FROM preplan_points WHERE label = 'point A'")
    assert cad.preplan.shown(dict(at), cad.clock())["building_ref"] == edited["buildings"][0]["ref"]
    assert at["building_ref"] == "buildings/7100"              # (the row keeps the county's)

    merged = do("merge", sources=[target(edited), {"ref": "buildings/7102"}])
    assert (labels(v1, spot(A)), labels(v1, spot(B))) == (both, both)

    parts = do("split", source=target(live(merged)[0] and merged),
               parts=[{"geometry": big(A), "addresses": ["100 Example Ave", "104 Example Ave"]},
                      {"geometry": big(B), "addresses": ["102 Example Ave"]}])
    assert (labels(v1, spot(A)), labels(v1, spot(B))) == (at_a, at_b)
    south, north = live(parts)

    do("retire", id=south["id"], version=south["version"])
    do("retire", id=north["id"], version=north["version"])
    assert outlines(cad) == []
    for n, want in ((A, at_a), (B, at_b)):
        assert labels(v1, spot(n)) == want
        assert get_site(v1, "jordan", spot(n))[1]["building"]["outline"] is None

    for change_id in reversed(changes):
        act(cad, "undo", change=change_id)
        got_a, got_b = labels(v1, spot(A)), labels(v1, spot(B))
        assert set(at_a[0]) <= set(got_a[0]) and set(at_a[1]) <= set(got_a[1]), (change_id, got_a)
        assert set(at_b[0]) <= set(got_b[0]) and set(at_b[1]) <= set(got_b[1]), (change_id, got_b)
    assert outlines(cad) == ["7100", "7102"]
    assert (labels(v1, spot(A)), labels(v1, spot(B))) == (at_a, at_b)
    rows = cad.store.q("SELECT label, bldg_key, building_ref FROM preplan_points ORDER BY id")
    assert [(r["label"], r["bldg_key"][:3], r["building_ref"]) for r in rows] == \
        [("point A", "100", "buildings/7100"), ("point B", "102", "buildings/7102")]


def test_a_building_with_no_address_keeps_its_points_through_the_same(v1, cad):
    cad.gis = fake_gis(parcels=False)
    assert add_point(v1, label="bare", site=spot(A), **spot(A))[0] == 200
    out = act(cad, "edit", ref="buildings/7100", geometry=big(A))
    assert labels(v1, spot(A))[0] == ["bare"]
    out = act(cad, "retire", **target(out))
    assert labels(v1, spot(A))[0] == ["bare"]
    act(cad, "undo", change=out["change"])
    assert labels(v1, spot(A))[0] == ["bare"]


def test_something_added_at_a_building_not_drawn_yet_is_still_there_once_it_is(v1, cad):
    cad.addrs.cad.geocoder = fake_geocode
    cad.gis = fake_gis()
    n = 110
    made = act(cad, "add", name="Sample Annex", addresses=["110 Example Ave"], **spot(n))["buildings"][0]
    got = get_site(v1, "jordan", spot(n))[1]["building"]
    assert got["match"] == "none" and [c["spot"] for c in got["choices"]] == [False, True]
    assert add_point(v1, label="keyed", site=spot(n), **spot(n))[0] == 200
    assert add_point(v1, label="by spot", site={**spot(n), "choice": "point"}, **spot(n))[0] == 200
    assert add_doc(v1, title="by spot", site={**spot(n), "choice": "point"})[0] == 200
    assert labels(v1, spot(n)) == (["by spot", "keyed"], ["by spot"])
    assert cad.own_buildings.listing("provisional", "dispatcher")["spots"][0]["points"] == 1
    out = act(cad, "edit", id=made["id"], version=1, geometry=big(n))
    assert labels(v1, spot(n)) == (["by spot", "keyed"], ["by spot"])
    doc = dict(cad.store.one("SELECT * FROM preplan_docs"))
    assert cad.preplan_docs.shown(doc)["building_ref"] == out["buildings"][0]["ref"] and doc["building_ref"] is None
    act(cad, "undo", change=out["change"])
    assert labels(v1, spot(n)) == (["by spot", "keyed"], ["by spot"])
