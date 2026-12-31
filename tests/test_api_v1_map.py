"""What is on the app's map with no call open (#1709, /api/v1/map/*): closures, notices, hydrants, firehouses and which
buildings have site information, each with the rights a call has. Everything here is invented."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.switches import Switches
from tests.test_api_v1_reads import LAT, LON, TICK, conforms, get, resolver, seed
from tests.test_settings import post

NOW_ON = {"reads": True, "site_info": True, "map_objects": True}
ROADS, HYDRANTS = "/api/v1/map/roads", "/api/v1/map/hydrants"
HOUSES, SITES = "/api/v1/map/firehouses", "/api/v1/map/sites"


def v1_of(cad, **flags):
    return V1(switches=Switches(lambda: True, lambda: flags), resolver=resolver, cad=cad,
              limits=Limits(clock=lambda: float(next(TICK))))


@pytest.fixture
def cad(tmp_path):
    return seed(tmp_path, calls=1)[0]


def read(cad, path, who="val", **flags):
    status, body, headers = get(v1_of(cad, **(flags or NOW_ON)), path, who=who)
    if status == 200:
        conforms(body, "GET", path)
    return status, body, headers


def test_off_by_default_and_signed_in_only(cad):
    for path in (ROADS, HYDRANTS, HOUSES, SITES):
        assert read(cad, path, reads=True, site_info=True)[0] == 404
        assert read(cad, path, who=None)[0] == 401
    assert read(cad, SITES, reads=True, map_objects=True)[0] == 404          # nothing to open without site_info


def roads(cad, *items):
    now = cad.clock()
    feed = SimpleNamespace(name="wzdx", on=True, status={"at": now})
    cad.around.roadwork = SimpleNamespace(items=lambda: list(items), feeds=[feed])


def item(cad, n=1, **more):
    now = cad.clock()
    return {"id": f"wzdx:{n}", "source": "WZDx", "kind": "roadwork", "closure": "lanes", "road": "Example Ave",
            "start": now - 60, "end": now + 3600,
            "geometry": {"type": "LineString", "coordinates": [[LON, LAT], [LON + 0.001, LAT]]}, **more}


def test_a_closure_in_force_with_its_shape_and_an_ended_one_gone(cad):
    now = cad.clock()
    long = {"type": "LineString", "coordinates": [[LON + i * 1e-6, LAT] for i in range(2000)]}
    roads(cad, item(cad), item(cad, 2, end=now - 1), item(cad, 3, start=now + 600, end=now + 900),
          item(cad, 4, closure="full", geometry=long), item(cad, 5, kind="project"))
    status, body, headers = read(cad, ROADS)
    assert status == 200 and headers["Cache-Control"] == "private, max-age=30"
    got = body["closures"]
    assert [c["id"] for c in got] == ["wzdx:4", "wzdx:1"]                   # full first
    assert got[0]["text"].startswith("Road closed:") and got[1]["text"].startswith("Lane closure:")
    assert got[1]["on_map"] == "shape" and len(got[0]["geometry"]["coordinates"]) == 500
    again = get(v1_of(cad, **NOW_ON), ROADS, **{"If-None-Match": headers["ETag"]})
    assert again[0] == 304 and again[1] is None


def test_no_source_read_is_not_known(cad):
    cad.around.roadwork = SimpleNamespace(items=lambda: [], feeds=[])
    cad.around.roads = None
    assert read(cad, ROADS)[1]["closures"] is None


def test_a_notice_reads_as_on_a_call_and_one_with_no_place_says_so(cad):
    now = cad.clock()
    line = {"incident_id": 7, "what": "Road closure", "title": "Road closure until 18:00, Sample Rd",
            "until_at": now + 60, "open_ended": False, "place": "Sample Rd", "from_at": now - 60, "code": "ROAD",
            "address": "Sample Rd", "lat": None, "lon": None, "geo_alts": ""}
    cad.notices.in_force = lambda: [line, {**line, "incident_id": 8, "until_at": now - 1},
                                    {**line, "incident_id": 9, "lat": LAT, "lon": LON}]
    got = read(cad, ROADS)[1]["notices"]
    assert [(n["incident_id"], n["on_map"], n["title"]) for n in got] == [
        ("7", "none", line["title"]), ("9", "point", line["title"])]


def test_a_real_notice_is_listed(cad):
    post_at = cad.create({"type": "STRU", "address": "40 Sample Rd", "lat": LAT, "lon": LON,
                          "operator": "Casey <casey@example.org>"})
    cad.notices.up = lambda iid=None: {post_at["id"]: dict(
        incident_id=post_at["id"], what="Road closure", code="ROAD", until_at=None, since=cad.clock(), street=True,
        address="40 Sample Rd", address_raw="", place_address="", geo_label="", cross_street="", geo_alts="", lat=LAT,
        lon=LON)}
    got = read(cad, ROADS)[1]["notices"]
    assert got[0]["open_ended"] and got[0]["title"].startswith("Road closure, no end time given")


def test_hydrants_as_a_call_has_them_versioned(cad):
    row = {"key": "h1", "number": "9001", "status": "oos", "cls": None, "cls_assumed": "C", "gpm": None,
           "lat": LAT, "lon": LON}
    kept = {"rows": [row], "date": None, "credit": "Westchester County GIS"}
    v1 = v1_of(cad, **NOW_ON)
    v1.reads.map.hydrants = lambda: kept
    status, body, headers = get(v1, HYDRANTS)
    assert status == 200
    conforms(body, "GET", HYDRANTS)
    assert body["hydrants"] == [{"id": "h1", "number": "9001", "status": "oos", "tested_class": None,
                                 "assumed_class": "C", "flow_gpm": None, "lat": LAT, "lon": LON}]
    assert get(v1, HYDRANTS, **{"If-None-Match": headers["ETag"]})[0] == 304


def test_the_hubs_own_hydrants_are_read_and_none_at_all_is_not_an_empty_list(cad):
    cad.gis = None
    assert read(cad, HYDRANTS)[0] == 404
    cad.hydrants.index = lambda: {"items": [{"key": "h1", "number": "9", "lat": LAT, "lon": LON, "status": "unknown",
                                             "cls": "A", "gpm": 1200, "removed": False, "missing": False, "hub": True, "row": None},
                                            {"removed": True}]}
    from sizeup.cad.mapobjects import MapObjects
    assert [h["key"] for h in MapObjects(cad).hydrants()["rows"]] == ["h1"]
    assert [h["id"] for h in read(cad, HYDRANTS)[1]["hydrants"]] == ["h1"]


def test_firehouses(cad):
    cad.firehouses = [{"id": "a", "name": "Sample Firehouse", "address": "1 Example Ave", "ll": [LON, LAT]}]
    status, body, _ = read(cad, HOUSES)
    assert status == 200 and body["firehouses"][0]["lat"] == LAT


def note(cad, category, address, lat):
    now = cad.clock()
    with cad.store.tx() as db:
        db.execute("INSERT INTO premise_notes (bldg_key, label, lat, lon, category, text, created_at, updated_at) "
                   "VALUES (?, ?, ?, ?, ?, 'invented words', ?, ?)",
                   (address, address, lat, LON, category, now, now))
    cad.premise.gen += 1


def test_sites_say_only_that_there_is_some_and_only_to_who_may_see_it(cad):
    from sizeup.cad import premise as pm
    open_kind, kept = list(pm.CATEGORIES)[0], list(pm.CATEGORIES)[1]
    cad.premise_visible = {kept: "admin"}
    note(cad, open_kind, "40|sample rd|port chester|", LAT)
    note(cad, kept, "7|model st|port chester|", LAT + 0.01)
    for who, count in (("val", 1), ("casey", 2)):
        status, body, _ = read(cad, SITES, who=who)
        assert status == 200 and len(body["sites"]) == count, who
        assert all(set(s) == {"id", "building", "lat", "lon"} for s in body["sites"])
    status, body, _ = get(v1_of(cad, **NOW_ON), "/api/v1/site", f"lat={LAT + 0.01}&lon={LON}", who="val")
    assert status == 200 and body["notes"] == []                             # the call-less route agrees
    body = get(v1_of(cad, **NOW_ON), "/api/v1/site", f"lat={LAT + 0.01}&lon={LON}", who="casey")[1]
    assert len(body["notes"]) == 1


def test_a_restricted_point_and_an_admins_document_do_not_count(cad, tmp_path):
    from sizeup.cad.preplan import cell_of
    from sizeup.docstore import FsDocStore
    cad.preplan_docs.store = FsDocStore(tmp_path / "docs")
    cad.premise_visible = {"gate_access": "admin"}
    now = cad.clock()
    with cad.store.tx() as db:
        db.execute("INSERT INTO preplan_points (kind, lat, lon, cell, created_at, updated_at) VALUES "
                   "('gate_access', ?, ?, ?, ?, ?)", (LAT, LON, cell_of(LAT, LON), now, now))
    with cad.preplan_docs.db.lock:
        cad.preplan_docs.db.db.execute(
            "INSERT INTO preplan_docs (ref, bldg_key, lat, lon, cell, kind, title, mime, bytes, sha256, admin_only, "
            "created_at, updated_at) VALUES ('r1', '', ?, ?, ?, 'photo', 'Sample', 'image/png', 1, 'x', 1, ?, ?)",
            (LAT + 0.01, LON, cell_of(LAT + 0.01, LON), now, now))
        cad.preplan_docs.db.db.commit()
    cad.preplan.gen += 1
    cad.preplan_docs.gen += 1
    assert read(cad, SITES, who="val")[1]["sites"] == []
    assert len(read(cad, SITES, who="casey")[1]["sites"]) == 2
