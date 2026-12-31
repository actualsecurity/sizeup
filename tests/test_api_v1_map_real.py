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
