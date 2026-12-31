"""The map with no call (#1709) over real things: notices made the CAD's own way, a parsed feed with invented content,
hydrants edited as an admin does, and site points filed by the app's own add. Everything here is invented."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from sizeup import roadprojects as rp
from sizeup.api.v1.wire import keep_roads_read
from tests import openapi_spec as oas
from tests.test_api_v1_map import HOUSES, HYDRANTS, NOW_ON, ROADS, SITES, read, v1_of
from tests.test_api_v1_places import with_places
from tests.test_api_v1_reads import LAT, LON, get, seed
from tests.test_api_v1_site import add_point, allow
from tests.test_dispatch_modes import AutoRig
from tests.test_notice_until import by_hand
from tests.test_preplan import DLAT, fake_gis, lat_of
from tests.test_roles import CASEY, JORDAN

SNAPSHOT = "/api/v1/snapshot"
PC = ", Port Chester"


@pytest.fixture
def cad(tmp_path):
    return seed(tmp_path, calls=1)[0]


# -- notices --------------------------------------------------------------------------------------------------------

@pytest.mark.hand_dispatch_gate
def test_notices_made_as_the_cad_makes_them_are_those_of_the_snapshot(tmp_path):
    rig = AutoRig(tmp_path)
    crossing, until = by_hand(rig, "pcfd", kind="ROAD", address="Sample Rd & Example Ave" + PC)
    street, _ = by_hand(rig, "pcfd", kind="ROAD", address="Model St" + PC, hours=0)
    rig.cad.update(crossing, {"lat": LAT, "lon": LON, "operator": "Lt. Test"})
    rig.cad.update(street, {"lat": LAT, "lon": LON, "operator": "Lt. Test"})
    status, body, _ = read(rig.cad, ROADS)
    assert status == 200
    got = {n["incident_id"]: n for n in body["notices"]}
    assert set(got) == {str(crossing), str(street)}
    a, b = got[str(crossing)], got[str(street)]
    assert (a["on_map"], a["lat"], a["until"]) == ("point", LAT, until)
    assert a["title"].startswith("Road closure until ") and a["title"].endswith("Sample Rd at Example Ave")
    assert (b["on_map"], b["lat"], b["until"], b["open_ended"]) == ("none", None, None, True)     # a whole street
    seen = {i["id"] for i in get(v1_of(rig.cad, **NOW_ON), SNAPSHOT)[1]["incidents"]}
    assert set(got) <= seen
    rig.clock.t = until
    assert [n["incident_id"] for n in read(rig.cad, ROADS)[1]["notices"]] == [str(street)]


def test_a_notice_the_snapshot_does_not_hold_is_not_on_the_map(cad):
    cad.notices.in_force = lambda: [{"incident_id": 999999, "what": "Road closure", "title": "Road closure",
                                     "until_at": None, "open_ended": True, "from_at": cad.clock(), "code": "ROAD",
                                     "address": "Sample Rd", "lat": None, "lon": None, "spot": False}]
    assert read(cad, ROADS)[1]["notices"] == []


# -- a parsed feed --------------------------------------------------------------------------------------------------

def stamp(t):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def feeds(cad, clock):
    """A RoadProjects with a WZDx and a village RSS feed, their bodies invented."""
    now = clock()
    line = [[-73.66, 41.0], [-73.659, 41.0]]

    def work(i, **p):
        return {"type": "Feature", "id": str(i), "geometry": {"type": "LineString", "coordinates": line},
                "properties": {"core_details": {"event_type": "work-zone", "road_names": ["Example Ave"]},
                               "start_date": stamp(now - 600), "end_date": stamp(now + 3600), **p}}
    wzdx = json.dumps({"type": "FeatureCollection", "features": [
        work(1, vehicle_impact="all-lanes-closed"),
        work(2, lanes=[{"type": "shoulder", "status": "closed"}]),
        work(3, start_date=None)]}).encode()
    rss = (b"<rss><channel><item><title>Road closure on an invented street</title><description>Paving.</description>"
           b"<guid>n1</guid></item></channel></rss>")
    calls = []

    def fetch(url, *_):
        calls.append(url)
        return 200, {}, wzdx if url.endswith("wzdx") else rss
    made = rp.RoadProjects([rp.Feed("wzdx", "511NY", "w", "", "", "https://x.test/wzdx", "wzdx", 300),
                            rp.Feed("village", "Village", "v", "", "", "https://x.test/rss", "rss", 1200)],
                           fetch=fetch, log=lambda m: None, clock=clock)
    cad.around.roadwork, cad.around.roads = made, None
    return made, calls


def test_a_read_feed_and_not_read_yet_apart_from_none(cad):
    made, _ = feeds(cad, cad.clock)
    body = read(cad, ROADS)[1]
    assert body["closures"] is None and body["not_dated"] is None
    assert [(s["id"], s["checked_at"], s["current"]) for s in body["sources"]] == [("wzdx", None, False),
                                                                                 ("village", None, False)]
    made.ask()
    assert made.tick() == 2
    body = read(cad, ROADS)[1]
    assert [(c["id"], c["closure"], c["on_map"]) for c in body["closures"]] == [("wzdx:1", "full", "shape")]
    c = body["closures"][0]
    assert c["updated"] is None and "cross_from" not in c
    assert (c["lat"], c["lon"]) == (41.0, -73.6595)                       # on the line, half-way along
    assert body["not_dated"] == 2                                         # no start date, and the village's notice
    assert body["checked_at"] and all(s["current"] for s in body["sources"])


@pytest.mark.parametrize("role,on,leads,reads", [("hub", True, True, 2), ("hub", False, True, 0),
                                                 ("hub", True, False, 0), ("station", True, True, 0)])
def test_the_feeds_are_read_on_their_schedule_only_with_the_feature_on_the_leading_hub(cad, role, on, leads, reads):
    t = [1_800_000_000.0]
    made, calls = feeds(cad, lambda: t[0])
    flags = {"reads": True, "map_objects": on}
    keep_roads_read(SimpleNamespace(cloud_role=role), SimpleNamespace(roadwork=made),
                    SimpleNamespace(allows=flags.get), SimpleNamespace(ok=lambda: leads), log=lambda m: None)
    assert made.tick() == reads and len(calls) == reads
    t[0] += 299
    assert made.tick() == 0                                               # not before its interval
    t[0] += 2
    assert made.tick() == (1 if reads else 0)


# -- hydrants -------------------------------------------------------------------------------------------------------

def test_a_hydrant_put_out_of_service_is_never_still_good_on_the_phone(cad):
    from tests.test_api_v1_size_up import point, put
    from sizeup.gis import DEFAULT_LAYERS, Gis
    g = Gis(layers=tuple(x for x in DEFAULT_LAYERS if x.key == "hydrants"), load=False)
    g.cache_loaded = True
    g.overlays["hydrants"] = cad.hydrants
    cad.gis = g
    v1 = v1_of(cad, **NOW_ON)
    assert get(v1, HYDRANTS)[0] == 503                                    # not loaded: never an empty list
    put(g, "hydrants", [point(LAT, LON, id=1, HYD_NUMBER="9001")])
    status, body, head = get(v1, HYDRANTS)
    assert status == 200 and head["Cache-Control"] == "private, no-cache"
    version, etag = body["version"], head["ETag"]
    assert get(v1, HYDRANTS, **{"If-None-Match": etag})[0] == 304
    for said in ("oos", "dry", "restricted", "in_service"):
        cad.hydrants.edit("c1", {"status": said, "operator": "Casey"})
        status, body, head = get(v1, HYDRANTS, **{"If-None-Match": etag})
        assert status == 200 and body["hydrants"][0]["status"] == said and body["version"] != version
        version, etag = body["version"], head["ETag"]
    doc = oas.spec()
    theirs = oas.response_schema(doc, "GET", "/api/v1/incidents/{id}/size-up", 200)
    call = theirs["properties"]["hydrants"]
    call = next(x for x in call.get("anyOf", call.get("oneOf", [call])) if "properties" in x)
    mine = set(body["hydrants"][0])
    assert mine == set(call["properties"]["near"]["items"]["properties"]) - {"lay", "straight_ft"}


# -- firehouses -----------------------------------------------------------------------------------------------------

def test_a_firehouse_has_the_duty_places_id_and_the_units_at_home_there(cad):
    unit = cad.store.units()[0]
    cad.firehouses = [{"id": "a", "name": "Sample Firehouse", "address": "1 Example Ave", "ll": [LON, LAT]},
                      {"id": "b", "name": "Other Firehouse", "address": "", "ll": [LON, LAT]}]
    cad.lists.station = lambda name: "Sample Firehouse" if name == unit["name"] else ""
    a, b = read(cad, HOUSES)[1]["firehouses"]
    assert (a["id"], a["units"], "units" in b) == ("a", [str(unit["id"])], False)


# -- sites ----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("parcels", [True, False])
def test_a_point_just_outside_its_outline_opens_its_own_building(cad, tmp_path, parcels):
    with_places(cad, tmp_path / "gaz.sqlite")
    cad.site_info = True
    for who in (CASEY, JORDAN):
        allow(cad, who)
    cad.gis = fake_gis(parcels=parcels)
    v1 = v1_of(cad, **NOW_ON)
    at_100 = {"lat": lat_of(100), "lon": LON}
    near_102 = {"lat": lat_of(100) + DLAT * 1.6, "lon": LON}              # outside 100's outline, nearer 102's
    status, got = add_point(v1, site=at_100, **near_102)
    assert status == 200, got
    (entry,) = read(cad, SITES, who="val")[1]["sites"]
    assert entry["building"] == "buildings/7100"
    opened = get(v1, "/api/v1/site", f"lat={entry['lat']}&lon={entry['lon']}")[1]
    assert opened["building"]["match"] == "inside"
    assert [p["id"] for p in opened["points"]] == [got["point"]["id"]]


@pytest.mark.parametrize("ids", [True, False])
def test_every_sites_building_is_one_of_the_outlines(cad, tmp_path, ids):
    """The county's buildings have no object id: the site list and the outline tiles still name each the same."""
    from tests.test_api_v1_outlines import ready, tiles
    with_places(cad, tmp_path / "gaz.sqlite")
    cad.site_info = True
    for who in (CASEY, JORDAN):
        allow(cad, who)
    cad.gis = fake_gis()
    if not ids:
        for f in cad.gis.data["buildings"]:
            del f["id"]
    v1 = v1_of(cad, **NOW_ON)
    status, got = add_point(v1, site={"lat": lat_of(100), "lon": LON}, lat=lat_of(100), lon=LON)     # a stored ref
    assert status == 200, got
    with cad.store.tx() as db:                                                  # and a note, which stores none
        db.execute("INSERT INTO premise_notes (bldg_key, label, lat, lon, category, text, created_at, updated_at) "
                   "VALUES ('@n', '', ?, ?, 'access', 'Side door', 0, 0)", (lat_of(102), LON))
    drawn = {b["id"] for t in tiles(ready(cad)) for b in t["buildings"]}
    named = [e["building"] for e in read(cad, SITES, who="val")[1]["sites"]]
    assert len(named) == 2 and set(named) == drawn and all(("@" in b) != ids for b in named)


# -- what the review found (#1709) -----------------------------------------------------------------------------------

def sites_read(v1, cad, who="val"):
    """The sites once the outlines of every row are worked out: the first ask only starts that."""
    status, body, _ = get(v1, SITES, who=who)
    cad.mapobjects.wait()
    return get(v1, SITES, who=who)[1]


def note(cad, lat, lon=LON, category="access", bldg="@n"):
    with cad.store.tx() as db:
        cur = db.execute("INSERT INTO premise_notes (bldg_key, label, lat, lon, category, text, created_at, updated_at) "
                         "VALUES (?, '', ?, ?, ?, 'Side door', 0, 0)", (bldg, lat, lon, category))
    cad.premise._bump()
    return cur.lastrowid


def site_cad(cad, **gis):
    cad.site_info = True
    for who in (CASEY, JORDAN):
        allow(cad, who)
    cad.gis = fake_gis(**gis)
    return v1_of(cad, **NOW_ON)


def twins():
    """Two different buildings with no object id that start at one corner and have as many corners: one ref for both."""
    lat, d, w = lat_of(104), 0.00003, 0.00004
    a = [[LON, lat], [LON + w, lat], [LON + w, lat + d], [LON, lat + d], [LON, lat]]
    b = [[LON, lat], [LON - w, lat], [LON - w, lat - d], [LON, lat - d], [LON, lat]]
    return [{"type": "Feature", "properties": {}, "geometry": {"type": "Polygon", "coordinates": [ring]}}
            for ring in (a, b)], (lat + d / 2, LON + w / 2), (lat - d / 2, LON - w / 2)


def test_two_buildings_under_one_ref_have_the_outlines_two_ids(cad):
    from tests.test_api_v1_outlines import ready, tiles
    made, in_a, in_b = twins()
    v1 = site_cad(cad, numbers=(), more_buildings=made)
    note(cad, *in_a, bldg="@a")
    note(cad, *in_b, bldg="@b")
    drawn = {b["id"] for t in tiles(ready(cad)) for b in t["buildings"]}
    named = {e["building"] for e in sites_read(v1, cad)["sites"]}
    assert len(named) == 2 and named == drawn and all("~" in b for b in named)


def test_a_stored_short_ref_that_fits_two_buildings_is_the_one_the_point_is_in_else_none(cad):
    from tests.test_api_v1_outlines import ready, tiles
    made, in_a, _ = twins()
    site_cad(cad, numbers=(), more_buildings=made)
    drawn = {b["id"] for t in tiles(ready(cad)) for b in t["buildings"]}
    short = cad.footprints.ref_of(made[0]).partition("~")[0].rsplit("/", 1)[0]
    row = {"bldg_key": "", "label": "", "building_ref": short}
    ref, _g = cad.mapobjects._outline(dict(row, lat=in_a[0], lon=in_a[1]))
    assert ref in drawn and ref == cad.footprints.ref_of(made[0])
    assert cad.mapobjects._outline(dict(row, lat=in_a[0] + 0.0002, lon=in_a[1])) == (None, None)


def road_cad(cad, feeds, roads=None):
    now = cad.clock()
    made = SimpleNamespace(items=lambda: [], feeds=[
        SimpleNamespace(name=name, short=short, kind=kind, on=True, status={"at": now - age}, notices=[])
        for name, short, kind, age in feeds])
    cad.around.roadwork, cad.around.roads = made, roads
    return read(cad, ROADS)[1]


def events(cad, age):
    provider = SimpleNamespace(feed_on=lambda f: True, status={"events": {"at": cad.clock() - age}})
    return SimpleNamespace(provider=lambda n: provider if n == "511ny" else None, merged=lambda layer: [])


def test_closures_are_not_known_with_only_sources_that_can_carry_none(cad):
    body = road_cad(cad, [("village", "Village", "rss", 60), ("nysdot", "NYSDOT", "nysdot_capital", 60),
                          ("wzdx", "511NY", "wzdx", 7200)])
    assert (body["closures"], body["checked_at"], body["not_dated"], body["coverage"]) == (None, None, None, None)
    assert body["local_checked"] is False
    assert [(s["id"], s["current"]) for s in body["sources"]] == [("village", True), ("wzdx", False)]


def test_local_streets_are_checked_only_with_every_source_of_theirs_current(cad):
    stale = road_cad(cad, [("wzdx", "511NY", "wzdx", 7200)], events(cad, 60))
    assert (stale["closures"], stale["local_checked"]) == ([], False)
    assert stale["coverage"] == "Road closures checked with 511NY, not with 511NY work zones; local streets not checked."
    fresh = road_cad(cad, [("wzdx", "511NY", "wzdx", 60)], events(cad, 60))
    assert fresh["local_checked"] is True
    assert fresh["coverage"] == "Road closures checked with 511NY and 511NY work zones, local streets included."


def shape_items(cad, made):
    now = cad.clock()
    items = [{"id": f"wzdx:{n}", "kind": "roadwork", "closure": how, "road": "Example Ave", "source": "511NY",
              "start": now - 60, "end": now + 3600, "geometry": g} for n, (how, g) in enumerate(made)]
    cad.around.roadwork = SimpleNamespace(items=lambda: items, feeds=[
        SimpleNamespace(name="wzdx", short="511NY", kind="wzdx", on=True, status={"at": now}, notices=[])])
    cad.around.roads = None


def test_the_cut_keeps_ramps_and_detours_before_lanes(cad, monkeypatch):
    from sizeup.api.v1 import mapobjects as api
    monkeypatch.setattr(api, "CLOSURES_MAX", 3)
    shape_items(cad, [(how, None) for how in ("alternating", "lanes", "detour", "ramp", "full")])
    body = read(cad, ROADS)[1]
    assert [c["closure"] for c in body["closures"]] == ["full", "ramp", "detour"] and body["truncated"] == ["closures"]


def test_one_bad_shape_never_costs_the_others(cad):
    good = {"type": "LineString", "coordinates": [[LON, LAT], [LON + 0.001, LAT]]}
    same = {"type": "MultiLineString", "coordinates": [[[LON, LAT], [LON, LAT]]]}
    shape_items(cad, [("full", g) for g in (
        {"type": "MultiLineString", "coordinates": [[], good["coordinates"]]},
        {"type": "MultiLineString", "coordinates": [[]]}, same, {"type": "LineString", "coordinates": [["x", 1], [2]]},
        {"type": "Point", "coordinates": []}, good)])
    body = read(cad, ROADS)[1]
    got = {c["id"]: c["on_map"] for c in body["closures"]}
    assert got == {"wzdx:0": "shape", "wzdx:1": "none", "wzdx:2": "none", "wzdx:3": "none", "wzdx:4": "none",
                   "wzdx:5": "shape"} and body["failed"] == []


def test_very_jagged_lines_are_bounded_before_they_are_simplified(cad, monkeypatch):
    from sizeup.api.v1 import mapobjects as api
    seen = []
    real = api.simplify_line
    monkeypatch.setattr(api, "simplify_line", lambda c, *a: seen.append(len(c)) or real(c, *a))
    shape_items(cad, [("full", {"type": "LineString", "coordinates":
                               [[LON + i * 1e-6, LAT + (i % 2) * 1e-3] for i in range(20_000)]})])
    assert read(cad, ROADS)[1]["closures"][0]["on_map"] == "shape"
    assert seen and max(seen) <= api.VERTICES_MAX


@pytest.fixture
def held(cad, monkeypatch):
    """The outline work stops at the next row until let go, so a rebuild can be looked at while it runs."""
    import threading
    gate, count = threading.Event(), []
    gate.set()
    real = cad.mapobjects._place

    def place(r):
        count.append(r["id"])
        assert gate.wait(10)
        return real(r)
    monkeypatch.setattr(cad.mapobjects, "_place", place)
    yield gate, count
    gate.set()


def test_the_first_build_is_a_503_not_a_wait_and_there_is_one_at_a_time(cad, held):
    gate, count = held
    v1 = site_cad(cad)
    note(cad, lat_of(100))
    gate.clear()
    status, body, head = get(v1, SITES, who="val")
    assert status == 503 and head["Retry-After"] and get(v1, SITES, who="val")[0] == 503
    gate.set()
    cad.mapobjects.wait()
    assert len(get(v1, SITES, who="val")[1]["sites"]) == 1 and len(count) == 1


def test_an_edit_places_that_row_alone_and_a_right_taken_away_shows_at_once(cad, held):
    gate, count = held
    v1 = site_cad(cad)
    gone, restricted = note(cad, lat_of(100), bldg="@a"), note(cad, lat_of(102), bldg="@b")
    assert len(sites_read(v1, cad)["sites"]) == 2 and len(count) == 2
    gate.clear()
    note(cad, lat_of(100), bldg="@c")                                   # a rebuild that does not finish
    assert len(get(v1, SITES, who="val")[1]["sites"]) == 2              # the previous ones serve
    with cad.store.tx() as db:
        db.execute("UPDATE premise_notes SET active = 0 WHERE id = ?", (gone,))
        db.execute("UPDATE premise_notes SET category = 'secret' WHERE id = ?", (restricted,))
    cad.premise._bump()
    cad.premise.visible = lambda: {"secret": "admin"}
    assert [e["building"] for e in get(v1, SITES, who="val")[1]["sites"]] == []
    gate.set()
    cad.mapobjects.wait()
    assert len(get(v1, SITES, who="val")[1]["sites"]) == 1 and len(count) == 3


def test_a_firehouses_units_are_the_snapshots_unit_ids(cad):
    unit = cad.store.units()[0]
    cad.firehouses = [{"id": "a", "name": "Sample Firehouse", "address": "", "ll": [LON, LAT]}]
    cad.lists.station = lambda name: "Sample Firehouse" if name == unit["name"] else ""
    (house,) = read(cad, HOUSES)[1]["firehouses"]
    shown = {u["id"]: u["name"] for u in get(v1_of(cad, **NOW_ON), SNAPSHOT)[1]["units"]}
    assert [shown[u] for u in house["units"]] == [unit["name"]]


def test_hydrants_go_gzipped_to_a_client_that_takes_it_and_plain_to_one_that_does_not(cad):
    """The server's own compression of a v1 answer: nothing of the map's own to build."""
    import gzip
    import urllib.request

    from sizeup.api.v1.switches import Switches
    from tests.test_api_v1 import serve
    from tests.test_api_v1_reads import hdr, resolver
    with cad.store.tx() as db:
        for i in range(40):
            db.execute("INSERT INTO hydrants (key, lat, lon, created_at, updated_at) VALUES (?, ?, ?, 0, 0)",
                       (f"h{i}", LAT, LON + i * 1e-4))
    cad.hydrants._bump()
    srv, url = serve(role="hub", cad=SimpleNamespace(cad=cad), mobile_resolver=resolver,
                     mobile=Switches(lambda: True, lambda: NOW_ON))
    try:
        def ask(**more):
            with urllib.request.urlopen(urllib.request.Request(url + HYDRANTS, headers={**hdr("val"), **more}),
                                        timeout=10) as r:
                return r.headers, r.read()
        head, plain = ask()
        packed_head, packed = ask(**{"Accept-Encoding": "gzip"})
    finally:
        srv.shutdown()
    assert head["Content-Encoding"] is None and len(json.loads(plain)["hydrants"]) == 40
    assert packed_head["Content-Encoding"] == "gzip" and gzip.decompress(packed) == plain
    assert head["ETag"] == packed_head["ETag"] and "Accept-Encoding" in head["Vary"] + packed_head["Vary"]


def test_a_moved_point_never_keeps_its_old_building_and_is_placed_by_the_edit_itself(cad, tmp_path, held):
    gate, count = held
    with_places(cad, tmp_path / "gaz.sqlite")
    v1 = site_cad(cad)
    status, got = add_point(v1, site={"lat": lat_of(100), "lon": LON}, lat=lat_of(100), lon=LON)
    assert status == 200, got
    assert [e["building"] for e in sites_read(v1, cad)["sites"]] == ["buildings/7100"]
    gate.clear()
    cad.preplan.edit(got["point"]["id"], {"lat": lat_of(102), "lon": LON, "operator": "Casey"})
    (entry,) = get(v1, SITES, who="val")[1]["sites"]
    assert (entry["building"], entry["lat"]) == (None, lat_of(102))
    gate.set()
    cad.mapobjects.wait()
    assert len(count) == 2                                      # placed once, started by the edit
    cad.preplan.edit(got["point"]["id"], {"lat": lat_of(100), "lon": LON, "operator": "Casey"})
    cad.mapobjects.wait()                                       # no ask in between
    assert len(count) == 3
    assert [e["building"] for e in get(v1, SITES, who="val")[1]["sites"]] == ["buildings/7100"]


def test_a_row_whose_outline_could_not_be_read_is_tried_again_later_not_kept(cad, monkeypatch):
    from sizeup.cad import mapobjects
    v1 = site_cad(cad)
    note(cad, lat_of(100))
    real, asked = cad.mapobjects._outline, []

    def outline(r):
        asked.append(1)
        if len(asked) == 1:
            raise OSError("read failed")
        return real(r)
    monkeypatch.setattr(cad.mapobjects, "_outline", outline)
    assert [e["building"] for e in sites_read(v1, cad)["sites"]] == [None]
    get(v1, SITES, who="val")
    cad.mapobjects.wait()
    assert len(asked) == 1                                      # not again at once
    later = mapobjects.time.monotonic() + mapobjects.RETRY_S + 1
    monkeypatch.setattr(mapobjects.time, "monotonic", lambda: later)
    get(v1, SITES, who="val")
    cad.mapobjects.wait()
    assert [e["building"] for e in get(v1, SITES, who="val")[1]["sites"]] == ["buildings/7100"]
