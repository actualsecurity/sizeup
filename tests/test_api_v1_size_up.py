"""GET /api/v1/incidents/{id}/size-up (#1215): the hydrants, the building and the earlier calls around a call. Everything
is invented: Example Ave runs north along LON; the calls' house numbers are its metres (test_api_v1_reads.seed)."""

import json
import math
import threading
import time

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


def towns(c, *around):
    """Town boundaries side by side: (name, metres east from, to)."""
    feats = []
    for i, (name, a, b) in enumerate(around):
        (s_, w), (n_, e) = at(c.lat, c.lon, -4000, a), at(c.lat, c.lon, 4000, b)
        feats.append({"type": "Feature", "id": i, "properties": {"NAME": name},
                      "geometry": {"type": "Polygon", "coordinates": [[[w, s_], [e, s_], [e, n_], [w, n_], [w, s_]]]}})
    put(c.gis, "municipalities", feats)


def test_another_towns_hydrant_does_not_make_none_here_a_fact(cad):
    """The call's town has no hydrants in the data; the next one has one 700 m away."""
    put(cad.gis, "hydrants", [point(*at(cad.lat, cad.lon, 0, 700), id=9, HYD_NUMBER="9")])
    towns(cad, ("Here", -3000, 400), ("Next", 400, 3000))
    assert size_up(cad)["hydrants"] is None
    towns(cad, ("Here", -3000, 3000))
    assert size_up(cad)["hydrants"] == {"near": [], "out_of_service": []}
    towns(cad, ("Township", -3000, 3000), ("Village", 400, 3000))                    # a village inside its township
    assert size_up(cad)["hydrants"] is None
    towns(cad, ("Sameton", -3000, 400), ("Sameton", 400, 3000))                     # a village and a town of one name
    assert size_up(cad)["hydrants"] is None
    del cad.gis.layers["municipalities"]                                            # which town: not known
    assert size_up(cad)["hydrants"] is None


def test_a_hydrant_with_no_lay_comes_after_every_one_that_has_one(cad):
    """c5 is the nearest straight, on a street that joins nothing: how much hose it takes is not known."""
    put(cad.gis, "hydrants", cad.gis.data["hydrants"] + [point(*at(cad.lat, cad.lon, 0, 20), id=5, HYD_NUMBER="15")])
    cad.graph = Graph(build({"elements": [
        {"type": "way", "id": i, "tags": {"highway": "residential", "name": n}, "nodes": [i * 10, i * 10 + 1],
         "geometry": [dict(zip(("lat", "lon"), at(cad.lat, cad.lon, y, x))) for y in (-300, 300)]}
        for i, (n, x) in enumerate((("Example Avenue", 0), ("Apart Lane", 22)), 1)]}))
    near = size_up(cad)["hydrants"]["near"]
    assert [(h["id"], h["lay"] is not None) for h in near] == [("c1", True), ("c2", True), ("c3", True), ("c5", False)]
    cad.graph = None                                                                # none has one: by straight line
    assert [h["id"] for h in size_up(cad)["hydrants"]["near"]] == ["c5", "c1", "c2", "c3"]


def test_lays_that_faulted_are_not_kept(cad, monkeypatch):
    real = surroundings.hoselay.lays
    monkeypatch.setattr(surroundings.hoselay, "lays", lambda *a: 1 / 0)
    body = size_up(cad)
    assert all(h["lay"] is None for h in body["hydrants"]["near"]) and body["failed"] == []
    monkeypatch.setattr(surroundings.hoselay, "lays", real)
    assert all(h["lay"] for h in size_up(cad)["hydrants"]["near"])                  # nothing else changed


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


def lot(c, east_from, east_to, addr, fid, **props):
    (s_, w), (n_, e) = at(c.lat, c.lon, -15, east_from), at(c.lat, c.lon, 15, east_to)
    return {"type": "Feature", "id": fid, "properties": {"PARCEL_ADDR": addr, "MUNI_NAME": "Exampleton", **props},
            "geometry": {"type": "Polygon", "coordinates": [[[w, s_], [e, s_], [e, n_], [w, n_], [w, s_]]]}}


def test_attached_houses_are_the_calls_own_lot_not_the_one_most_of_the_roof_is_on(cad):
    put(cad.gis, "parcels", [lot(cad, -30, -1, "98 EXAMPLE AVE", 1, YR_BLT=1901, SQFT_LIVING=9000),
                             lot(cad, -1, 1, "100 EXAMPLE AVE", 2, YR_BLT=1955, SQFT_LIVING=1200)])
    b = size_up(cad)["building"]
    assert (b["year_built"], b["living_area_sqft"]) == (1955, 1200)


def test_a_slanted_neighbours_lot_reaching_round_the_call_is_not_under_it(cad):
    """The pin in a yard, the nearest building on a neighbour's lot whose box takes the pin in and whose land does not."""
    put(cad.gis, "buildings", [square(*at(cad.lat, cad.lon, 0, 20), 8, ACTUAL_HEIGHT=31)])
    corner = [list(reversed(at(cad.lat, cad.lon, n, e))) for n, e in ((-20, 8), (-20, 40), (30, 40), (30, -30), (20, 8), (-20, 8))]
    put(cad.gis, "parcels", [{"type": "Feature", "id": 1, "properties": {"PARCEL_ADDR": "98 EXAMPLE AVE", "YR_BLT": 1901},
                              "geometry": {"type": "Polygon", "coordinates": [corner]}}])
    b = size_up(cad)["building"]
    assert (b["at_point"], b["height_ft"], b["year_built"], b["record_as_of"]) == (False, 31, None, "")


def test_with_no_lot_under_the_call_there_is_the_height_and_no_neighbours_record(cad):
    put(cad.gis, "parcels", [lot(cad, 2, 30, "98 EXAMPLE AVE", 1, YR_BLT=1901, PROP_CLASS="210")])      # part of the roof only
    b = size_up(cad)["building"]
    assert b["height_ft"] == 31 and (b["year_built"], b["use_code"], b["record_as_of"]) == (None, "", "")
    # the pin in a yard, the nearest building on the next lot: not this lot's record either
    put(cad.gis, "buildings", [square(*at(cad.lat, cad.lon, 0, 20), 8, ACTUAL_HEIGHT=31)])
    put(cad.gis, "parcels", [lot(cad, -10, 10, "100 EXAMPLE AVE", 1, YR_BLT=1955), lot(cad, 10, 40, "98 EXAMPLE AVE", 2, YR_BLT=1901)])
    b = size_up(cad)["building"]
    assert (b["at_point"], b["height_ft"], b["year_built"]) == (False, 31, None)


@pytest.mark.parametrize("unit", [{"LOC_UNIT": "3B"}, {"PARCEL_ADDR": "100 EXAMPLE AVE UNIT 3"}, {"PARCEL_ADDR": "100 EXAMPLE AVE #3"},
                                  {"PARCEL_ADDR": "100 Example Ave Apt 3"}])
def test_a_lot_that_is_one_unit_has_no_area_for_the_building(cad, unit):
    put(cad.gis, "parcels", [lot(cad, -15, 15, unit.get("PARCEL_ADDR", "100 EXAMPLE AVE"), 1, YR_BLT=1988, SQFT_LIVING=800,
                                 **{k: v for k, v in unit.items() if k != "PARCEL_ADDR"})])
    b = size_up(cad)["building"]
    assert (b["living_area_sqft"], b["year_built"]) == (None, 1988)


def test_several_lots_under_the_call_say_only_what_they_all_say(cad):
    put(cad.gis, "parcels", [lot(cad, -15, 15, f"100 EXAMPLE AVE {i}", i, YR_BLT=1988, SQFT_LIVING=800 + i, HEAT_TYPE_DESC=h)
                             for i, h in ((1, "Hot air"), (2, "Electric"))])
    b = size_up(cad)["building"]
    assert (b["living_area_sqft"], b["year_built"], b["heat"]) == (None, 1988, "")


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
    assert h["past_year"] == {"total": 3, "false_alarms": 2, "by_type": [
        {"type": "ALARM", "total": 2, "type_name": "Alarm"}, {"type": "STRU", "total": 1, "type_name": "Structure fire"}]}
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


def waiting(c, *ids):
    for i in ids:
        c.store.db.execute("INSERT OR IGNORE INTO addr_queue (id) VALUES (?)", (i,))


def test_a_call_waiting_with_its_key_unchanged_still_counts(cad):
    """A fenced standby never drains the queue: a call edited there and back would be missing for good."""
    there = earlier(cad, 30)
    waiting(cad, there)
    assert [r["incident_id"] for r in size_up(cad)["history"]["recent"]] == [str(there)]
    assert cad.store.one("SELECT COUNT(*) AS n FROM addr_queue")["n"] == 1


def test_a_call_waiting_with_a_new_address_counts_where_it_is_now(cad):
    left, came = earlier(cad, 30), earlier(cad, 20, address="300 Example Ave", lat=cad.lat + 0.018)
    db = cad.store.db
    db.execute("UPDATE incidents SET address = '300 Example Ave', geo_label = '', lat = ? WHERE id = ?", (cad.lat + 0.018, left))
    db.execute("UPDATE incidents SET address = '100 Example Ave', geo_label = '', lat = ? WHERE id = ?", (cad.lat, came))
    assert {r["id"] for r in cad.store.q("SELECT id FROM addr_queue")} == {left, came}
    h = size_up(cad)["history"]
    assert [r["incident_id"] for r in h["recent"]] == [str(came)] and h["recent"][0]["type"] == "ALARM"
    cad.addrs.catch_up()
    assert size_up(cad)["history"] == h                                             # keyed for good: the same answer


def test_the_call_itself_just_moved_is_read_at_its_new_address(cad):
    """Its stored key is still the old address's, and the earlier call's pin is too far off to be found by the point."""
    earlier(cad, 30)
    there = earlier(cad, 20, address="300 Example Ave", lat=cad.lat + 0.018)
    cad.store.db.execute("UPDATE incidents SET address = '300 Example Ave', geo_label = '', lat = ? WHERE id = ?",
                         (cad.lat + 0.0188, cad.ids[0]))
    assert [r["incident_id"] for r in size_up(cad)["history"]["recent"]] == [str(there)]


def test_earlier_means_before_this_call(cad):
    before = earlier(cad, 1)
    cad.clock.t += 3600
    earlier(cad, 0)                                                                 # an hour after this one
    assert [r["incident_id"] for r in size_up(cad)["history"]["recent"]] == [str(before)]


def test_the_same_call_twice_is_not_an_earlier_call(cad):
    """A card merged away, and one still open made four minutes before: this call, not history."""
    t = cad.store.incident(cad.ids[0])["created_at"]
    dupe, twin, old_open = earlier(cad, 30, close="DUPLICATE"), earlier(cad, 0, close=""), earlier(cad, 0, close="")
    db = cad.store.db
    db.execute("UPDATE incidents SET created_at = ? WHERE id = ?", (t - 240, twin))
    db.execute("UPDATE incidents SET created_at = ? WHERE id = ?", (t - 360, old_open))
    h = size_up(cad)["history"]
    assert [r["incident_id"] for r in h["recent"]] == [str(old_open)] and h["total"] == 1
    assert {dupe, twin, old_open} <= {r["id"] for r in cad.addrs.here(cad.ids[0])["recent"]}      # the console's: as it was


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


def in_threads(n, fn):
    out = []
    ts = [threading.Thread(target=lambda: out.append(fn()), daemon=True) for _ in range(n)]
    for t in ts:
        t.start()
    return ts, out


def test_a_hung_building_read_never_holds_up_the_hydrants_nor_piles_up_phones(cad, monkeypatch):
    monkeypatch.setattr(surroundings, "WAIT_S", 0.5)
    around, inc = cad.surroundings, cad.store.incident(cad.ids[0])
    water = around.hydrants(inc)
    hung, entered, real = threading.Event(), threading.Event(), cad.gis.features_in
    monkeypatch.setattr(cad.gis, "features_in", lambda *a: (entered.set(), hung.wait(20), real(*a))[-1])
    ts, _ = in_threads(1, lambda: around.building(inc))
    try:
        assert entered.wait(5)
        t0 = time.monotonic()
        assert around.hydrants(inc) == water and time.monotonic() - t0 < 0.4         # a hit waits on nothing
        with pytest.raises(surroundings.Busy):
            around.building(inc)                                                    # a waiter gives up
        t0 = time.monotonic()
        with pytest.raises(surroundings.Busy):
            around.building(inc)                                                    # ... and later ones at once
        assert time.monotonic() - t0 < 0.4
        assert size_up(cad)["failed"] == ["building"]
    finally:
        hung.set()
        ts[0].join(10)
    assert around.building(inc)["height_ft"] == 31                                  # the slow answer is kept after all


def test_one_builder_at_a_time_and_one_that_raises_lets_its_waiters_go(cad, monkeypatch):
    around, inc = cad.surroundings, cad.store.incident(cad.ids[0])
    go, entered, runs = threading.Event(), threading.Event(), []

    def broken(*a):
        runs.append(1)
        entered.set()
        go.wait(10)
        raise ValueError
    real = around._records
    monkeypatch.setattr(around, "_records", broken)

    def ask_it():
        try:
            return around.building(inc)
        except Exception as e:  # noqa: BLE001
            return type(e).__name__
    ts, out = in_threads(5, ask_it)
    assert entered.wait(5)
    time.sleep(0.3)
    t0 = time.monotonic()
    go.set()
    for t in ts:
        t.join(5)
    assert len(runs) == 1 and sorted(out) == ["Busy"] * 4 + ["ValueError"] and time.monotonic() - t0 < 1
    monkeypatch.setattr(around, "_records", real)
    assert around.building(inc)["height_ft"] == 31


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
