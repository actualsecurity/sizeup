"""GET /api/v1/incidents/{id}/size-up (#1215): the hydrants, the building and the earlier calls around a call. Everything
is invented: Example Ave runs north along LON; the calls' house numbers are its metres (test_api_v1_reads.seed)."""

import json
import math

import pytest

from sizeup.cad import surroundings
from sizeup.gis import DEFAULT_LAYERS, Gis, geometry_bbox
from sizeup.roadgraph import Graph, build
from tests.test_api_v1_reads import JORDAN, LAT, LON, conforms, get, hdr, seed, v1_for
from tests.test_settings import post

PATH = "/api/v1/incidents/{id}/size-up"
KX, KY = 111_320.0 * math.cos(math.radians(LAT)), 110_574.0
OWNER = "Zed Quill"


def at(lat, lon, north=0.0, east=0.0):
    return lat + north / KY, lon + east / KX


def point(lat, lon, **props):
    fid = props.pop("id")
    return {"type": "Feature", "id": fid, "geometry": {"type": "Point", "coordinates": [lon, lat]}, "properties": props}


def square(lat, lon, half_m, fid=1, **props):
    (s, w), (n, e) = at(lat, lon, -half_m, -half_m), at(lat, lon, half_m, half_m)
    return {"type": "Feature", "id": fid, "properties": props,
            "geometry": {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}}


def put(g, key, feats):
    g.data[key], g._boxes[key] = feats, [geometry_bbox(f["geometry"]) for f in feats]
    g.status[key].update(at=1.8e9, n=len(feats))
    with g._lock:
        g._changed(key)


@pytest.fixture
def cad(tmp_path):
    """The first call's place: hydrants 40 m north, 90 m south (out of service) and 140 m north, its building on its lot,
    the street, and the town around it all."""
    c, ids = seed(tmp_path)
    c.ids = ids
    inc = c.store.incident(ids[0])
    c.lat, c.lon = inc["lat"], inc["lon"]
    g = Gis(layers=tuple(l for l in DEFAULT_LAYERS if l.key in ("hydrants", "municipalities", "buildings", "parcels")), load=False)
    g.cache_loaded = True
    c.gis = g
    g.overlays["hydrants"] = c.hydrants
    put(g, "hydrants", [point(*at(c.lat, c.lon, n, e), id=i, HYD_NUMBER=no) for i, no, n, e in
                        ((1, "11", 40, 4), (2, "12", -90, 4), (3, "13", 140, 4))])
    put(g, "municipalities", [square(c.lat, c.lon, 5000, NAME="Exampleton")])
    put(g, "buildings", [square(c.lat, c.lon, 8, ACTUAL_HEIGHT=31, PHOTO_DATE=1364774400000)])
    put(g, "parcels", [square(c.lat, c.lon, 15, PARCEL_ADDR="100 EXAMPLE AVE", MUNI_NAME="Exampleton", PRIMARY_OWNER=OWNER,
                              ADD_OWNER=OWNER, PROP_CLASS="210", SQFT_LIVING=2140, YR_BLT=1927, BLDG_STYLE_DESC=" Old  style ",
                              HEAT_TYPE_DESC="Hot water", FUEL_TYPE_DESC="Gas")])
    c.graph = Graph(build({"elements": [
        {"type": "way", "id": 1, "tags": {"highway": "residential", "name": "Example Avenue"}, "nodes": [1, 2],
         "geometry": [dict(zip(("lat", "lon"), at(c.lat, c.lon, n))) for n in (-300, 300)]}]}))
    c.routes = type("R", (), {"graph": lambda self: c.graph})()
    c.v1 = v1_for(c)
    c.addrs.catch_up()                                # (the background thread's keying: none waiting)
    return c


def ask(c, iid=None, who="val", **h):
    return get(c.v1, PATH.replace("{id}", str(c.ids[0] if iid is None else iid)), who=who, **h)


def size_up(c, iid=None, who="val"):
    code, body, _ = ask(c, iid, who)
    assert code == 200
    conforms(body, "GET", PATH)
    return body


# -- the hydrants ----------------------------------------------------------------------------------------------------------

def test_the_hydrants_are_listed_by_their_hose_lay(cad):
    cad.hydrants.edit("c1", {"flow_gpm": 1250, "status": "in_service", "operator": "Casey"})
    cad.hydrants.edit("c2", {"status": "oos", "operator": "Casey"})
    water = size_up(cad)["hydrants"]
    assert [h["id"] for h in water["near"]] == ["c1", "c2", "c3"] and [h["id"] for h in water["out_of_service"]] == ["c2"]
    near = water["near"][0]
    assert (near["number"], near["status"], near["flow_gpm"]) == ("11", "in_service", 1250)
    assert near["lay"]["length_ft"] == 150 and near["straight_ft"] == 132            # 4 m out, 40 m along; 40.2 m straight
    assert near["lay"]["path"][0] == [round(near["lon"], 6), round(near["lat"], 6)]


def test_a_tested_class_and_an_assumed_one_are_never_mixed(cad):
    cad.hydrants.edit("c1", {"flow_gpm": 1250, "operator": "Casey"})
    a, b, *_ = size_up(cad)["hydrants"]["near"]
    assert (a["tested_class"], a["assumed_class"]) == ("A", None) and (b["tested_class"], b["assumed_class"]) == (None, "C")
    post(cad, "hydrant_display", action="set", key="assume_c", value=False)
    b = size_up(cad)["hydrants"]["near"][1]
    assert (b["tested_class"], b["assumed_class"]) == (None, None)


def test_a_hydrant_near_as_the_crow_flies_but_far_by_hose_is_listed_as_far(cad):
    """A second street 60 m east, joined only at the north end: its hydrant is the nearest straight, the farthest by hose."""
    feats = cad.gis.data["hydrants"] + [point(*at(cad.lat, cad.lon, 0, 30), id=4, HYD_NUMBER="14")]
    feats[-1]["geometry"]["coordinates"] = list(reversed(at(cad.lat, cad.lon, 0, 58)))
    put(cad.gis, "hydrants", feats)
    ways = [("Example Avenue", [(-300, 0, 1), (300, 0, 2)]), ("Back Road", [(-300, 60, 3), (300, 60, 4)]), ("Top Road", [(300, 0, 2), (300, 60, 4)])]
    cad.graph = Graph(build({"elements": [
        {"type": "way", "id": i, "tags": {"highway": "residential", "name": n}, "nodes": [p[2] for p in pts],
         "geometry": [dict(zip(("lat", "lon"), at(cad.lat, cad.lon, p[0], p[1]))) for p in pts]} for i, (n, pts) in enumerate(ways)]}))
    near = size_up(cad)["hydrants"]["near"]
    assert [h["id"] for h in near] == ["c1", "c2", "c3", "c4"]
    assert near[3]["straight_ft"] < 200 and near[3]["lay"]["length_ft"] > 2000


def test_with_no_road_graph_or_a_fault_in_it_there_are_straight_lines_and_no_lay(cad, monkeypatch):
    cad.graph = None
    near = size_up(cad)["hydrants"]["near"]
    assert [h["id"] for h in near] == ["c1", "c2", "c3"] and all(h["lay"] is None and h["straight_ft"] for h in near)
    cad.routes = None
    assert size_up(cad)["hydrants"]["near"] == near
    monkeypatch.setattr(surroundings.hoselay, "lays", lambda *a: 1 / 0)
    cad.store.db.execute("UPDATE incidents SET lat = lat + 0.00001 WHERE id = ?", (cad.ids[0],))
    body = size_up(cad)
    assert len(body["hydrants"]["near"]) == 3 and body["failed"] == []


def test_none_nearby_is_said_only_where_the_data_would_show_one(cad):
    def only(north, **more):
        put(cad.gis, "hydrants", [point(*at(cad.lat, cad.lon, north, 0), id=9, HYD_NUMBER="9")])
        return size_up(cad)["hydrants"]
    assert only(700) == {"near": [], "out_of_service": []}                          # looked: the nearest is 700 m off
    assert only(9000) is None                                                       # no data for this place at all
    put(cad.gis, "municipalities", [square(*at(cad.lat, cad.lon, 0, 9000), 5000, NAME="Elsewhere")])
    assert only(700) is None                                                        # outside the county
    assert len(only(100)["near"]) == 1                                              # one there is one there, wherever


def test_a_layer_not_in_yet_is_failed_never_none(cad):
    for key, part in (("hydrants", "hydrants"), ("buildings", "building"), ("parcels", "building")):
        was, cad.gis.status[key]["at"] = cad.gis.status[key]["at"], None
        body = size_up(cad)
        assert body[part] is None and body["failed"] == [part], key
        cad.gis.status[key]["at"] = was
    assert size_up(cad)["failed"] == []


def test_with_no_county_layers_at_all_it_is_not_known_and_not_failed(cad):
    cad.gis = None
    body = size_up(cad)
    assert (body["hydrants"], body["building"], body["failed"]) == (None, None, []) and body["history"] is not None


def test_a_call_with_no_point_has_no_hydrants_and_no_building(cad):
    cad.store.db.execute("UPDATE incidents SET lat = NULL, lon = NULL WHERE id = ?", (cad.ids[0],))
    body = size_up(cad)
    assert (body["hydrants"], body["building"], body["failed"]) == (None, None, [])


# -- the building ----------------------------------------------------------------------------------------------------------

def test_the_building_is_the_countys_records_with_their_dates_and_never_the_owner(cad):
    body = size_up(cad)
    assert body["building"] == {
        "at_point": True, "height_ft": 31, "height_as_of": "2013-04-01", "year_built": 1927, "living_area_sqft": 2140,
        "style": "Old style", "use_code": "210", "heat": "Hot water", "fuel": "Gas",
        "record_as_of": cad.gis.layers["parcels"].asof}
    assert OWNER not in json.dumps(body) and "owner" not in json.dumps(body).lower()


def test_the_countys_blanks_are_not_numbers(cad):
    put(cad.gis, "buildings", [square(cad.lat, cad.lon, 8, ACTUAL_HEIGHT=0, PHOTO_DATE=None)])
    put(cad.gis, "parcels", [square(cad.lat, cad.lon, 15, PARCEL_ADDR="100 EXAMPLE AVE", YR_BLT=0, SQFT_LIVING="", PROP_CLASS=210,
                                    BLDG_STYLE_DESC=None)])
    b = size_up(cad)["building"]
    assert (b["height_ft"], b["height_as_of"], b["year_built"], b["living_area_sqft"], b["style"], b["use_code"]) == \
        (None, "", None, None, "", "210")
    put(cad.gis, "parcels", [])
    b = size_up(cad)["building"]
    assert b["at_point"] is True and b["record_as_of"] == "" and b["use_code"] == ""


def test_a_condos_unit_area_is_not_the_buildings(cad):
    put(cad.gis, "parcels", [square(cad.lat, cad.lon, 15, fid=i, PARCEL_ADDR="100 EXAMPLE AVE", MUNI_NAME="Exampleton", SQFT_LIVING=800,
                                    YR_BLT=1988) for i in (1, 2, 3)])
    b = size_up(cad)["building"]
    assert (b["living_area_sqft"], b["year_built"]) == (None, 1988)


def test_beside_the_building_it_is_the_nearest_and_says_so_and_far_from_any_there_is_none(cad):
    put(cad.gis, "buildings", [square(*at(cad.lat, cad.lon, 0, 20), 8, ACTUAL_HEIGHT=31)])
    b = size_up(cad)["building"]
    assert b["at_point"] is False and b["height_as_of"] == cad.gis.layers["buildings"].asof       # no photo date: the layer's
    put(cad.gis, "buildings", [square(*at(cad.lat, cad.lon, 0, 90), 8, ACTUAL_HEIGHT=31)])
    body = size_up(cad)
    assert body["building"] is None and body["failed"] == []


# -- earlier calls ---------------------------------------------------------------------------------------------------------

def earlier(c, days, typ="ALARM", close="FALSE", **more):
    """A call at the first one's address, `days` before now."""
    now, c.clock.t = c.clock.t, c.clock.t - days * 86400
    inc = c.create({"type": typ, "subtype": "COMM", "address": "100 Example Ave", "lat": c.lat, "lon": c.lon, "caller_name": OWNER,
                    "phone": "(555) 555-0147", "remarks": "Secret remark", "operator": "Casey <casey@example.org>", **more})
    if close:
        c.close(inc["id"], {"operator": "Casey <casey@example.org>", "disposition": close})
    c.clock.t = now
    c.addrs.catch_up()
    return inc["id"]


def test_earlier_calls_there_are_counted_without_this_one_or_anyones_details(cad):
    ids = [earlier(cad, d) for d in (400, 90, 30)] + [earlier(cad, 10, "STRU", "")]
    h = size_up(cad)["history"]
    assert h["total"] == 4 and [r["incident_id"] for r in h["recent"]] == [str(i) for i in reversed(ids)]
    assert h["past_year"] == {"total": 3, "false_alarms": 2, "by_type": [{"type": "ALARM", "total": 2}, {"type": "STRU", "total": 1}]}
    assert str(cad.ids[0]) not in [r["incident_id"] for r in h["recent"]]
    text = json.dumps(size_up(cad))
    for secret in (OWNER, "555-0147", "Secret remark", "100 Example", "casey", "Casey"):
        assert secret not in text


def test_no_earlier_call_is_none_and_no_place_is_not_known(cad):
    assert size_up(cad)["history"] == {"total": 0, "recent": [], "past_year": {"total": 0, "false_alarms": 0, "by_type": []}}
    cad.store.db.execute("UPDATE incidents SET lat = NULL, lon = NULL, address = '', place_address = '', geo_label = '', bldg_key = '', "
                         "addr_key = '', addr_street = '' WHERE id = ?", (cad.ids[0],))
    assert size_up(cad)["history"] is None


def test_a_call_not_keyed_yet_has_its_history_and_is_not_keyed_by_the_read(cad):
    earlier(cad, 30)
    db = cad.store.db
    db.execute("UPDATE incidents SET bldg_key = '', addr_key = '', addr_street = '' WHERE id = ?", (cad.ids[0],))
    db.execute("INSERT OR IGNORE INTO addr_queue (id) VALUES (?)", (cad.ids[0],))
    assert size_up(cad)["history"]["total"] == 1
    assert db.execute("SELECT bldg_key FROM incidents WHERE id = ?", (cad.ids[0],)).fetchone()[0] == ""


def test_a_call_next_door_not_keyed_yet_is_not_counted_as_here(cad):
    """One made this moment, 12 m away: unkeyed, only its point is known, and that is within the same building's reach."""
    cad.create({"type": "ALARM", "address": "102 Example Ave", "lat": cad.lat + 12 / KY, "lon": cad.lon, "operator": "Casey"})
    assert size_up(cad)["history"]["total"] == 0
    cad.addrs.catch_up()
    assert size_up(cad)["history"]["total"] == 0


def test_while_the_calls_are_being_keyed_the_history_is_failed_never_a_low_count(cad, monkeypatch):
    from sizeup.cad import history
    earlier(cad, 30)
    monkeypatch.setattr(history, "CATCH_UP", 1)
    cad.store.db.execute("INSERT OR IGNORE INTO addr_queue (id) SELECT id FROM incidents")
    body = size_up(cad)
    assert body["history"] is None and body["failed"] == ["history"] and body["hydrants"]
    cad.addrs.catch_up()
    assert size_up(cad)["history"]["total"] == 1


def test_the_consoles_history_here_is_the_same_as_it_was(cad):
    earlier(cad, 30)
    here = cad.addrs.here(cad.ids[0])
    assert list(here) == ["key", "total", "recent", "year", "false_alarms", "notes"] and here["total"] == 1
    assert here["key"]["bldg_key"] and here["false_alarms"]["calls"][0]["subtype"] == "COMM"


# -- the whole ---------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("part, where", [("hydrants", "hydrants"), ("building", "building"), ("history", "history")])
def test_a_fault_in_one_part_is_named_and_costs_no_other(cad, monkeypatch, part, where):
    monkeypatch.setattr(cad.surroundings, where, lambda inc: 1 / 0)
    said = []
    cad.v1.reads.log = said.append
    body = size_up(cad)
    assert body["failed"] == [part] and body[part] is None
    assert all(body[p] is not None for p in ("hydrants", "building", "history") if p != part)
    assert said == [f"api v1: size-up {part}: ZeroDivisionError"]


def test_asking_again_is_a_304_until_something_there_changes(cad):
    code, body, h = ask(cad)
    again = {"If-None-Match": h["ETag"]}
    cad.clock.t += 60
    cad.note(cad.ids[0], {"text": "Primary search complete", "operator": "Casey"})           # the call moves on: not this
    assert ask(cad, **again)[0] == 304 and h["ETag"].strip('"') == body["rev"]
    cad.hydrants.edit("c1", {"status": "dry", "operator": "Casey"})
    code, body, _ = ask(cad, **again)
    assert code == 200 and [x["id"] for x in body["hydrants"]["out_of_service"]] == ["c1"]


def test_every_phone_at_a_tone_out_costs_one_look_at_the_county_layers(cad, monkeypatch):
    looks, real = [], cad.gis.features_in
    monkeypatch.setattr(cad.gis, "features_in", lambda *a: looks.append(a) or real(*a))
    for _ in range(10):
        size_up(cad)
    assert len(looks) == 2                                                          # the footprints and the lots, once
    cad.store.db.execute("UPDATE incidents SET lat = lat + 0.00002 WHERE id = ?", (cad.ids[0],))
    size_up(cad)
    assert len(looks) == 4                                                          # the call was moved


def test_what_is_kept_is_bounded(cad, monkeypatch):
    monkeypatch.setattr(surroundings, "KEEP", 3)
    for i in range(6):
        cad.store.db.execute("UPDATE incidents SET lat = ? WHERE id = ?", (cad.lat + i * 1e-5, cad.ids[0]))
        size_up(cad)
    assert len(cad.surroundings._kept) == 3


def test_it_is_the_same_for_every_role_and_refused_as_the_other_reads_are(cad):
    bodies = [size_up(cad, who=w) for w in ("val", "jordan", "casey")]
    assert len({b["rev"] for b in bodies}) == 1
    assert ask(cad, who=None)[0] == 401 and ask(cad, 999999)[0] == 404 and ask(cad, "x1")[0] == 404
    who = cad.store.one("SELECT id FROM operators WHERE email = ?", (JORDAN,))["id"]
    post(cad, "users", action="deactivate", id=who)
    assert ask(cad, who="jordan")[0] == 403
    off = v1_for(cad, reads=False)
    looks = []
    cad.surroundings.hydrants = looks.append
    assert off.respond("GET", PATH.replace("{id}", str(cad.ids[0])), "", hdr())[0] == 404 and looks == []


def test_no_read_writes_anything(cad):
    from tests.test_api_v1_readonly import fingerprint
    cad.create({"type": "ALARM", "address": "200 Example Ave", "operator": "Casey"})
    before = fingerprint(cad)                       # with a call still waiting to be keyed
    assert cad.store.one("SELECT COUNT(*) AS n FROM addr_queue")["n"] > 0
    size_up(cad)
    assert fingerprint(cad) == before
