"""/api/v1 map outlines (#1709), with the invented town of tests/test_footprints.py."""
import gzip
import json

import pytest
from jsonschema import Draft202012Validator

from sizeup.api.v1 import outlines as om
from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.switches import Switches
from sizeup.gis import DEFAULT_LAYERS, Gis
from tests.test_api_v1_layers_spec import load as spec_of
from tests.test_cad import make_cad
from tests.test_own_buildings import fake_geocode
from tests.test_own_buildings import fake_gis as town_gis
from tests.test_footprints import BUILDINGS, PARCELS_, Gaz, bldg, rect, set_layer
from tests.test_rig_location import RIG, TAB, make

LIST = "/api/v1/map/outlines"
OWNER = "Zebedee Ownerperson"


def with_owner(f):
    f = json.loads(json.dumps(f))
    f["properties"].update(PRIMARY_OWNER=OWNER, ADD_OWNER=OWNER, DESCRIPTION=OWNER)
    return f


def gis_of(buildings=BUILDINGS):
    g = Gis(layers=tuple(l for l in DEFAULT_LAYERS if l.key in (*om.KINDS, "parcels")), load=False)
    g.cache_loaded = True
    set_layer(g, "buildings", [with_owner(f) for f in buildings.values()])
    set_layer(g, "parcels", [with_owner(f) for f in PARCELS_])
    set_layer(g, "driveways", [with_owner(bldg(40, 12, 4, 10))])
    set_layer(g, "parking", [with_owner(bldg(420, 40, 40, 20))])
    wall = {"type": "LineString", "coordinates": rect(0, 50, 30, 4)["coordinates"][0][:2]}
    set_layer(g, "walls", [with_owner({"type": "Feature", "properties": {}, "geometry": wall})])
    return g


@pytest.fixture
def cad(tmp_path):
    c = make(tmp_path)[0]
    c.gis = gis_of()
    c.footprints.gaz = Gaz()
    return c


def hub(cad, on=True):
    ticks = iter(range(1, 10_000))
    v1 = V1(switches=Switches(lambda: True, lambda: {"map_outlines": on}), cad=cad,
            resolver=lambda h: Principal(TAB, RIG) if "Authorization" in h else None,
            limits=Limits(clock=lambda: float(next(ticks))))
    v1.outlines = om.Outlines(cad)
    return v1


def get(v1, path, etag=None, who=True, gz=False):
    h = {**({"Authorization": "x"} if who else {}), **({"If-None-Match": etag} if etag else {}),
         **({"Accept-Encoding": "gzip"} if gz else {})}
    status, body, _, extra = v1.respond("GET", path, "", h)
    if extra.get("Content-Encoding") == "gzip":
        body = gzip.decompress(body)
    return status, json.loads(body) if body else None, extra


def ready(cad):
    v1 = hub(cad)
    get(v1, LIST)
    v1.outlines.wait()
    return v1


def tiles(v1):
    out = []
    for t in get(v1, LIST)[1]["tiles"]:
        status, got, head = get(v1, f"{LIST}/{om.ZOOM}/{t['x']}/{t['y']}", gz=True)
        assert status == 200 and head["ETag"] == f'"{t["version"]}"' and got["version"] == t["version"]
        out.append(got)
    return out


def fits(name, value):
    schema = spec_of(f"schemas/{name}.yaml")
    assert not [e.message for e in Draft202012Validator(schema).iter_errors(value)], (name, value)


def decode(tile, path, ring=True):
    x = y = 0
    out = []
    for i in range(0, len(path), 2):
        x, y = x + path[i], y + path[i + 1]
        out.append([tile["origin"][0] + x / tile["scale"], tile["origin"][1] + y / tile["scale"]])
    return out + out[:1] if ring else out


def numbers(v1) -> list:
    return sorted(b["n"] for t in tiles(v1) for b in t["buildings"] if "n" in b)


def test_the_first_read_is_never_an_empty_list(cad):
    v1 = hub(cad)
    status, got, head = get(v1, LIST)
    assert status == 503 and got["error"]["code"] == "unavailable" and head["Retry-After"] == str(om.RETRY_S)
    v1.outlines.wait()
    assert get(v1, LIST)[0] == 200


def test_buildings_carry_the_numbers_a_call_there_would_light(cad):
    got = numbers(ready(cad))
    assert ["40", "42", "44"] in got and ["41"] in got and ["48"] in got        # (48: its point is in the yard)
    assert got.count(["100"]) == 3 and ["104"] in got                           # the campus by the parcel's address
    assert ["49"] not in got and ["50"] not in got                             # never a building that may be wrong


def test_a_building_of_ours_replaces_the_countys_and_keeps_its_listed_numbers(cad):
    town = make_cad(geocoder=fake_geocode)
    town.gis = town_gis()
    town.footprints.gaz = None                                              # no address points at all
    out = town.own_buildings.act("edit", {"ref": "buildings/7100", "name": "Sample Hall", "operator": "Chief Sample"})
    town.own_buildings.settle()
    o = om.Outlines(town)
    o.current()
    o.wait()
    got = [b for t in [json.loads(gzip.decompress(gz)) for _v, gz in o.current()[2].values()] for b in t["buildings"]]
    mine = {b["id"]: b for b in got}[f"buildings/own-{out['buildings'][0]['id']}"]
    assert mine["n"] == ["100"] and "Sample Hall" not in json.dumps(got)


def test_tiles_fit_the_spec_and_give_the_shapes_back(cad):
    v1 = ready(cad)
    index = get(v1, LIST)[1]
    fits("OutlineIndex", index)
    assert index["credit"] == "Westchester County GIS" and index["date"] == "2027-01-15"
    got = tiles(v1)
    for t in got:
        fits("OutlineTile", t)
        assert t["credit"] == index["credit"] and t["date"] == index["date"]
    assert sum(len(t["buildings"]) for t in got) == len(BUILDINGS)
    assert all(sum(len(t[k]) for t in got) == 1 for k in ("driveways", "parking", "walls"))
    ids = [s["id"] for t in got for k in om.KINDS for s in t[k]]
    assert len(set(ids)) == len(ids)
    refs = {cad.footprints.ref_of(f) for f in cad.gis.features("buildings")}
    assert {b["id"] for t in got for b in t["buildings"]} == refs                # the hub's refs
    every = [p for t in got for b in t["buildings"] for p in decode(t, b["p"][0])]
    for f in BUILDINGS.values():
        for lon, lat in f["geometry"]["coordinates"][0]:
            assert min(max(abs(lon - a), abs(lat - b)) for a, b in every) <= 0.51 / om.SCALE


def test_no_property_of_a_county_feature_leaves(cad):
    v1 = ready(cad)
    got = tiles(v1)
    said = json.dumps([get(v1, LIST)[1], got])
    assert OWNER not in said and "OWNER" not in said and "PARCEL" not in said
    for t in got:
        assert set(t) <= {"z", "x", "y", "format", "origin", "scale", "version", "date", "credit", "left_out", *om.KINDS}
        for k in om.KINDS:
            assert all(set(s) <= {"id", "p", "n"} for s in t[k])
            assert k == "buildings" or all("n" not in s for s in t[k])


def test_an_unchanged_answer_is_a_304_and_only_a_changed_area_gets_a_new_version(cad):
    v1 = ready(cad)
    index = get(v1, LIST)[1]
    etag = get(v1, LIST)[2]["ETag"]
    assert get(v1, LIST, etag)[0] == 304
    before = {(t["x"], t["y"]): t["version"] for t in index["tiles"]}
    far = bldg(3000, 25, 12, 12)                                               # in another tile
    set_layer(cad.gis, "buildings", [with_owner(f) for f in BUILDINGS.values()] + [far])
    assert get(v1, LIST)[0] == 200                                             # the old one serves while it is made
    v1.outlines.wait()
    after = {(t["x"], t["y"]): t["version"] for t in get(v1, LIST)[1]["tiles"]}
    assert set(before) < set(after) and all(after[k] == v for k, v in before.items())
    x, y = next(iter(before))
    path = f"{LIST}/{om.ZOOM}/{x}/{y}"
    assert get(v1, path, f'"{before[(x, y)]}"')[0] == 304
    assert get(v1, path)[1] == get(v1, path, gz=True)[1]


def test_an_unknown_area_the_switch_and_no_sign_in(cad):
    v1 = ready(cad)
    for path in (f"{LIST}/15/1/1", f"{LIST}/14/1/1", f"{LIST}/15/a/1", f"{LIST}/15/1/9999999999"):
        status, got, _ = get(v1, path)
        assert status == 404 and got["error"]["code"] == "not_found", path
    assert get(v1, LIST, who=False)[0] == 401
    assert get(hub(cad, on=False), LIST)[0] == 404


def test_a_request_builds_nothing(cad, monkeypatch):
    v1 = ready(cad)
    monkeypatch.setattr(om, "build", lambda *a, **k: pytest.fail("built again"))
    monkeypatch.setattr(cad.gis, "fetch", lambda *a, **k: pytest.fail("fetched"))
    assert tiles(v1)


def test_a_tile_too_large_leaves_whole_kinds_out_and_says_which(cad, monkeypatch):
    whole = next(t for t in tiles(ready(cad)) if t["walls"])
    size = len(om._body({k: whole[k] for k in om.KINDS}))
    monkeypatch.setattr(om, "TILE_BYTES_MAX", size - 1)
    cut = next(t for t in tiles(ready(cad)) if (t["x"], t["y"]) == (whole["x"], whole["y"]))
    assert cut["left_out"] == ["walls"] and not cut["walls"] and cut["buildings"] == whole["buildings"]
    fits("OutlineTile", cut)
