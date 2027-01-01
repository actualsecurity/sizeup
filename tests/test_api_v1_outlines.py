"""/api/v1 map outlines (#1709), with the invented town of tests/test_footprints.py."""
import gzip
import json

import pytest
from jsonschema import Draft202012Validator

from sizeup.api.v1 import outlines as om
from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.reads import Reads
from sizeup.api.v1.switches import Switches
from sizeup.gis import DEFAULT_LAYERS, Gis
from tests import openapi_spec as oas
from tests import outline_decode
from tests.test_api_v1_layers_spec import load as spec_of
from tests.test_cad import make_cad
from tests.test_own_buildings import fake_geocode
from tests.test_preplan import LON as SITE_LON
from tests.test_preplan import lat_of
from tests.test_own_buildings import fake_gis as town_gis
from tests.test_footprints import BUILDINGS, PARCELS_, POINTS, Gaz, bldg, ll, rect, set_layer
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
    return sorted([n[0] for n in b["n"]] for t in tiles(v1) for b in t["buildings"] if "n" in b)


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
    assert mine["n"] == [["100"]] and "Sample Hall" not in json.dumps(got)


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


# -- the worked example both sides test against (api/openapi/v1/vectors/outlines.json) ------------------------------

VECTOR = oas.SPEC_DIR / "vectors" / "outlines.json"


def vector_tile() -> dict:
    """The example's tile, from an invented place: a building with a hole, one of two parts, a driveway, a wall."""
    def ring(*pts):
        return [[10.0 + x / 1e6, 20.0 + y / 1e6] for x, y in (*pts, pts[0])]

    def feat(kind, coords, ref=None):
        return {"type": "Feature", "properties": {}, "geometry": {"type": kind, "coordinates": coords}, "id": ref}
    features = {
        "buildings": [feat("Polygon", [ring((500, 500), (900, 500), (900, 800), (500, 800)),
                                       ring((600, 600), (600, 700), (700, 700), (700, 600))], "buildings/1001"),
                      feat("MultiPolygon", [[ring((1000, 500), (1100, 500), (1100, 600), (1000, 600))],
                                            [ring((1200, 500), (1300, 500), (1300, 600), (1200, 600))]], "buildings/1002")],
        "driveways": [feat("Polygon", [ring((920, 400), (960, 400), (960, 700), (920, 700))])],
        "walls": [feat("LineString", [[10.0 + x / 1e6, 20.0 + 900 / 1e6] for x in (500, 700, 900)])]}
    numbers = {"buildings/1001": {(40, "", 1): (10.0007, 20.00065), (42, "", 1): None}}
    _index, out, _whole = om.build(features, numbers, lambda sid: "Example St", "2026-01-02", lambda f: f["id"])
    (_version, gz), = out.values()
    return json.loads(gzip.decompress(gz))


def test_the_worked_example_is_what_the_hub_makes_and_decodes_to():
    said = json.loads(VECTOR.read_text())
    fits("OutlineTile", said["tile"])
    assert said["tile"] == vector_tile()
    assert said["decoded"] == outline_decode.tile(said["tile"])
    house, two = sorted(said["decoded"]["buildings"], key=lambda b: b["id"])
    assert len(house["parts"]) == 1 and len(house["parts"][0]) == 2                        # outside, then the hole
    assert len(two["parts"]) == 2 and house["numbers"][1] == {"label": "42", "at": None}
    assert abs(house["numbers"][0]["at"][0] - 10.0007) < 1.5 / om.SCALE


# -- numbers' places, shared refs, the whole file --------------------------------------------------------------------

def test_a_number_has_its_point_only_where_the_point_is_this_buildings(cad):
    got = [(b, t) for t in tiles(ready(cad)) for b in t["buildings"] if "n" in b]
    by = {}
    for b, t in got:
        for n in b["n"]:
            by.setdefault(n[0], []).append(outline_decode.point(t, *n[1:]) if len(n) == 3 else None)
    lat, lon = ll(*POINTS[("Example St", 48, "")])                     # in its front yard, outside the house
    assert abs(by["48"][0][0] - lon) < 1 / om.SCALE and abs(by["48"][0][1] - lat) < 1 / om.SCALE
    assert sum(p is not None for p in by["100"]) == 1 and by["100"].count(None) == 2      # the campus's others: no point


def twins():
    """Two attached houses the county's ref does not tell apart: the same first corner, as many corners."""
    a, b = bldg(-10, 25, 20, 20), bldg(10, 25, 20, 20)
    ra, rb = a["geometry"]["coordinates"][0], b["geometry"]["coordinates"][0]
    corner = ra[1]                                                  # the south-east corner of A is south-west of B
    a["geometry"]["coordinates"] = [[corner, ra[2], ra[3], ra[0], corner]]
    assert rb[0] == corner
    return a, b


def test_two_buildings_under_one_ref_have_ids_of_their_own_that_never_move(cad):
    one, two = twins()

    def built(*features):
        set_layer(cad.gis, "buildings", [json.loads(json.dumps(f)) for f in features])
        return {b["id"]: (t["origin"], b["p"]) for t in tiles(ready(cad)) for b in t["buildings"]}
    both = built(one, two, BUILDINGS["C"])
    assert len(both) == 3 and len({i.partition("~")[0] for i in both}) == 2
    assert both == built(BUILDINGS["C"], two, one)                                       # whatever the order
    for left in (one, two):
        alone = built(left, BUILDINGS["C"])
        moved = [i for i in alone if i in both and alone[i] != both[i]]
        assert len(alone) == 2 and not moved and not any("~" in i for i in alone)


def test_a_call_at_one_of_two_under_a_ref_names_that_one(cad):
    cad.gis = gis_of({"a": twins()[0], "b": twins()[1], "C": BUILDINGS["C"]})
    got = {b["id"]: b for t in tiles(ready(cad)) for b in t["buildings"]}
    for number, side in (("40", 0), ("44", 1)):
        (ident,) = cad.footprints.sure_refs({"address": f"{number} Example St"})
        assert ident == cad.footprints.ref_of(twins()[side]) and "~" in ident
        assert number in [n[0] for n in got[ident]["n"]]


def test_every_tile_in_one_file_with_range(cad):
    v1 = ready(cad)

    def read(headers=()):
        status, body, ctype, head = v1.respond("GET", f"{LIST}/all", "", {"Authorization": "x", **dict(headers)})
        if hasattr(body, "close"):
            data = b"".join(body)
            body.close()
            body = data
        return status, body, ctype, head
    status, data, ctype, head = read()
    assert status == 200 and ctype == "application/gzip" and head["Accept-Ranges"] == "bytes"
    whole = json.loads(gzip.decompress(data))
    assert whole["tiles"] == tiles(v1) and whole["credit"] == "Westchester County GIS"
    etag = head["ETag"]
    status, part, _, got = read({"Range": "bytes=10-", "If-Range": etag}.items())
    assert status == 206 and part == data[10:] and got["Content-Range"] == f"bytes 10-{len(data) - 1}/{len(data)}"
    assert read({"Range": "bytes=10-", "If-Range": '"other"'}.items())[:2] == (200, data)
    assert read({"If-None-Match": etag}.items())[0] == 304
    assert read({"Range": f"bytes={len(data)}-"}.items())[0] == 416
    for _ in range(5):                                                # the download's slot is given back each time
        assert read()[0] == 200


# -- the call's own building on its size-up --------------------------------------------------------------------------

def test_a_size_up_names_the_outlines_the_website_lights_and_no_guess(cad):
    v1 = ready(cad)
    ids = {b["id"] for t in tiles(v1) for b in t["buildings"]}

    def lit(address, lat=None, lon=None):
        inc = {"address": address, "lat": lat, "lon": lon}
        got = cad.footprints.sure_refs(inc)
        assert set(got) <= ids                                        # every id given is in its outlines tile
        web = cad.footprints.for_incident(inc)
        assert set(got) <= {f["ref"] for f in (web or {}).get("footprints", ())}
        return got
    assert lit("40 Example St") == [cad.footprints.ref_of(BUILDINGS["A"])]
    assert len(lit("100 Sample Ave")) == 3
    assert lit("48 Example St") == [cad.footprints.ref_of(BUILDINGS["D"])]        # its own point, in the yard
    assert lit("49 Example St") == []
    at = ll(230, 25)                                                  # 60 has no address point: the pin's house
    assert cad.footprints.for_incident({"address": "60 Example St", "lat": at[0], "lon": at[1]}) is not None
    assert lit("60 Example St", *at) == []


@pytest.mark.parametrize("on", [True, False])
def test_the_size_ups_carry_outline_ids_only_with_the_feature(on):
    town = make_cad(geocoder=fake_geocode)
    town.gis = town_gis()
    reads = Reads(town)
    iid = town.store.create_incident(type="SERVICE", address="100 Example Ave", lat=lat_of(100), lon=SITE_LON)
    status, body, _ = reads.size_up(str(iid), Principal(TAB, RIG), {}, with_outlines=on)
    assert status == 200 and ("outline_ids" in body) == on
    if on:
        fits("SizeUp", body)


# -- no house number: never from the pin ------------------------------------------------------------------------------

@pytest.mark.parametrize("inc", [{"address": "Example St & Sample Ave", "place": "Example Diner"},
                                 {"address": "@EXAMPLE DINER"},
                                 {"address": "Example St", "place": "Example Diner"}])
@pytest.mark.parametrize("pin", [(230, 25), (400, 60)])                    # in a house; on the campus's lot
def test_an_unknown_place_with_no_number_names_nothing_from_the_pin(cad, inc, pin):
    lat, lon = ll(*pin)
    inc = {**inc, "lat": lat, "lon": lon}
    assert cad.footprints.for_incident(inc) is not None                   # (the website still lights it)
    assert cad.footprints.sure_refs(inc) == []


def test_a_known_places_own_points_are_named_and_never_the_pins(cad):
    lat, lon = ll(400, 60)                                                 # in H1, on the campus
    cad.local_places = lambda: [{"name": "Sample Works", "key": "sample-works", "lat": lat, "lon": lon}]
    pin = ll(230, 25)                                                      # the pin is in another house
    inc = {"address": "@SAMPLE WORKS", "lat": pin[0], "lon": pin[1]}
    refs = lambda *keys: {cad.footprints.ref_of(BUILDINGS[k]) for k in keys}
    assert set(cad.footprints.sure_refs(inc)) == refs("H1", "H2", "H3")
    web = {f["ref"] for f in cad.footprints.for_incident(inc)["footprints"]}
    assert refs("K") <= web                                                # the website's lighting is as it was


def test_an_own_buildings_name_names_it_and_only_one_of_that_name(cad):
    town = make_cad(geocoder=fake_geocode)
    town.gis = town_gis()
    town.footprints.gaz = None

    def name(number):
        out = town.own_buildings.act("edit", {"ref": f"buildings/{number}", "name": "Sample Hall", "operator": "Chief Sample"})
        town.own_buildings.settle()
        return f"buildings/own-{out['buildings'][-1]['id']}"
    mine = name(7100)
    assert town.footprints.sure_refs({"address": "@SAMPLE HALL"}) == [mine]
    name(7102)
    assert town.footprints.sure_refs({"address": "@SAMPLE HALL"}) == []   # two of that name: not sure which


# -- a failed build is tried again ------------------------------------------------------------------------------------

def test_a_failed_build_is_tried_again_after_a_growing_wait(cad, monkeypatch):
    now, tries, said = [1000.0], [], []
    v1 = hub(cad)
    o = v1.outlines
    o.clock, o.log = lambda: now[0], said.append
    real = om.build

    def fail(*a, **k):
        tries.append(now[0])
        raise MemoryError("17 Private Text St")

    def look(after):
        now[0] += after
        o.current()
        o.wait()
        return len(tries)
    monkeypatch.setattr(om, "build", fail)
    assert look(0) == 1 and look(om.RETRY_FIRST_S - 1) == 1 and look(1) == 2
    assert look(om.RETRY_FIRST_S) == 2 and look(om.RETRY_FIRST_S) == 3       # twice as long the second time
    for _ in range(8):
        look(om.RETRY_MAX_S)
    n = len(tries)
    assert look(om.RETRY_MAX_S - 1) == n and look(1) == n + 1               # never longer than an hour
    assert said and all("MemoryError" in line and "Private" not in line for line in said)
    monkeypatch.setattr(om, "build", real)
    look(om.RETRY_MAX_S)
    assert get(v1, LIST)[0] == 200
    good = o.current()
    set_layer(cad.gis, "buildings", [with_owner(BUILDINGS["A"])])            # new data that fails: the old copy serves
    monkeypatch.setattr(om, "build", fail)
    look(0)
    assert o.current() is good and get(v1, LIST)[0] == 200
    n = len(tries)
    assert look(om.RETRY_FIRST_S) == n + 1                                   # a success started the wait over
