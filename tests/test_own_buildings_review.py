"""#1181, the reviews' cases: our buildings never hide what an admin did not put under them, information stays with the
building it lies in, an undo re-homes what was added since, and nothing of ours can cost a call or the map. Everything
is invented (tests/test_preplan.py's Example Ave, tests/test_own_buildings.py's helpers)."""
from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass, field

import pytest

from sizeup.cad import buildings, ownbuildings
from sizeup.cad.store import CadError
from sizeup.gis import geometry_bbox
from tests.test_address_history import fake_geocode
from tests.test_api_v1_site import add_doc, add_point, remove, v1  # noqa: F401 - fixtures
from tests.test_cad import make_cad
from tests.test_own_buildings import act, big, cad, labels, live, outlines, spot, target, town  # noqa: F401
from tests.test_preplan import DLAT, LON, fake_gis, lat_of, lot, square


def county(n):
    """The county's footprint at N Example Ave, as the editor names it."""
    return {"ref": f"buildings/{7000 + n}"}


def bldg(geometry, height=30, fid=None):
    f = {"type": "Feature", "properties": {"ACTUAL_HEIGHT": height}, "geometry": geometry}
    return f if fid is None else {**f, "id": fid}


def settle(c):
    getattr(c.own_buildings, "settle", lambda: None)()


def refresh(c, features):
    c.gis.data["buildings"] = features
    c.gis._boxes["buildings"] = [geometry_bbox(f["geometry"]) for f in features]
    with c.gis._lock:
        c.gis._changed("buildings")
    settle(c)


def shows(c, geometry) -> bool:
    return any(f["geometry"] == geometry for f in c.gis.features("buildings"))


def point(c, n, label="p", **kw):
    return c.preplan.create({"kind": "fdc", "label": label, "lat": lat_of(n), "lon": LON, **kw})["point"]["id"]


def row(c, pid, table="preplan_points"):
    return c.store.one(f"SELECT * FROM {table} WHERE id = ?", (pid,))


def linked(c, pid):
    """The building a point is read with."""
    return c.preplan.shown(dict(row(c, pid)), c.clock())["building_ref"]


@dataclass
class St:
    id: int
    key: str
    name: str
    addrs: dict = field(default_factory=dict)


class Gaz:
    """Address points on Example Ave, as sizeup/cad/footprints.py reads them: {number: latitude}."""

    def __init__(self, at: dict):
        self.streets = {1: St(1, "example ave", "Example Ave",
                              {"Port Chester": [(n, "", lat, LON) for n, lat in at.items()]})}


HOUSE, GARAGE = square(lat_of(100), LON), square(lat_of(102), LON)


def shared_lot_town():
    """One tax lot, 100 Example Ave, with a house (its address point in the yard) and a garage with a point, 102."""
    c = make_cad(geocoder=fake_geocode)
    lot_ = lot(100, square(lat_of(101), LON, DLAT * 2, 0.0002))
    c.gis = fake_gis(numbers=(), parcels=False, more_buildings=[bldg(HOUSE, fid=1), bldg(GARAGE, fid=2)], more_lots=[lot_])
    c.footprints.gaz = Gaz({100: lat_of(100) - 0.00005, 102: lat_of(102)})
    return c


def key(n):
    return f"{n}|example ave|port chester"


# 1: a ref is not the building ----------------------------------------------------------------------------------------

def test_a_renumbered_county_never_hides_another_building(town):
    mine = town.gis.county("buildings")[0]["geometry"]
    act(town, "edit", **county(100), name="Ours")
    far = square(lat_of(140), LON)
    refresh(town, [bldg(far, fid=7100), bldg(mine, fid=9100), bldg(square(lat_of(102), LON), fid=9102)])
    ids = {f.get("id") for f in town.gis.features("buildings")}
    assert shows(town, far) and 7100 in ids and 9100 not in ids
    assert town.own_buildings.listing("decision")["decisions"] == 0
    other = live(act(town, "edit", ref="buildings/7100", name="Far"))[0]      # the number names that one now
    assert other["geometry"] == far


# 2: what the admin did not put under ours ---------------------------------------------------------------------------

def test_a_fused_county_outline_is_shown_and_asked_about(town):
    act(town, "edit", **county(100), name="Ours")
    fused = square(lat_of(101), LON, DLAT * 1.5, 0.00004)
    refresh(town, [bldg(fused, fid=1)])
    assert shows(town, fused), "101 and 102 must not vanish"
    assert len(outlines(town)) == 2
    assert town.own_buildings.listing("decision")["decisions"] == 1


# 3 and 4: a shared address ------------------------------------------------------------------------------------------

def test_a_split_that_cannot_tell_whose_the_address_is_asks(town):
    town.gis = fake_gis(numbers=(), parcels=False, more_buildings=[bldg(big(100, 0.0001), fid=1)],
                        more_lots=[lot(100, big(100, 0.0002, 0.0003))])
    south, north = square(lat_of(100) - 0.00005, LON), square(lat_of(100) + 0.00005, LON)
    body = {"source": {"ref": "buildings/1"}, "parts": [{"geometry": south}, {"geometry": north}]}
    town.premise.create({"where": "100 Example Ave", "text": "south hazard", "operator": "x"})
    with pytest.raises(CadError) as e:
        act(town, "split", **body)
    assert [a.split(",")[0] for a in e.value.assign] == ["100 Example Ave"]
    body["parts"][0]["addresses"] = ["100 Example Ave"]
    body["parts"][1]["addresses"] = ["104 Example Ave"]
    act(town, "split", **body)
    assert [n["text"] for n in town.premise._at(key(100), None, None)] == ["south hazard"]
    assert town.premise._at(key(104), None, None) == []


def test_naming_one_building_on_a_shared_lot_moves_nothing():
    c = shared_lot_town()
    call = {"address": "100 Example Ave", "lat": lat_of(100), "lon": LON}
    lit = lambda: [f["geometry"] for f in (c.footprints.for_incident(call) or {"footprints": []})["footprints"]]  # noqa: E731
    before = lit()
    c.premise.create({"where": "102 Example Ave", "text": "garage hazard", "operator": "x"})
    b = act(c, "edit", ref="buildings/2", name="Garage")["buildings"][0]
    assert lit() == before
    assert [a.split(",")[0] for a in b["addresses"]] == ["102 Example Ave"]
    assert c.premise._at(key(100), None, None) == []
    assert c.own_buildings.keys(key(100)) == ()


def test_an_address_two_buildings_list_joins_nothing(town):
    act(town, "add", geometry=big(120), addresses=["120 Example Ave", "200 Example Ave"])
    act(town, "add", geometry=big(130), addresses=["130 Example Ave", "200 Example Ave"])
    assert town.own_buildings.keys(key(200)) == ()
    assert key(130) not in town.own_buildings.keys(key(120))


# 5: undo and "theirs" re-home what was added since ------------------------------------------------------------------

@pytest.mark.parametrize("how", ["undo", "theirs"])
def test_what_was_added_since_goes_where_it_lies(town, how):
    out = act(town, "edit", **county(100), geometry=big(100), addresses=["100 Example Ave", "104 Example Ave"])
    b = out["buildings"][0]
    pid = point(town, 100, where="104 Example Ave", link="call")      # (the person's choice: else the county's lot)
    bare = point(town, 100, "bare", link="point")
    assert linked(town, pid) == b["ref"] == linked(town, bare) and row(town, pid)["bldg_key"] == key(104)
    if how == "undo":
        act(town, "undo", change=out["change"])
    else:
        refresh(town, [bldg(square(lat_of(100), LON), 55, fid=7100), bldg(square(lat_of(102), LON), fid=7102)])
        act(town, "decide", id=b["id"], version=1, take="theirs")
    assert (linked(town, pid), row(town, pid)["bldg_key"]) == ("buildings/7100", key(104))   # (filed on a call: kept)
    assert linked(town, bare) == "buildings/7100"


# 6: an undo that would collide --------------------------------------------------------------------------------------

def test_an_undo_is_refused_when_something_newer_stands_there(town):
    first = act(town, "add", geometry=big(120), name="Old")
    gone = act(town, "retire", **target(first))
    act(town, "add", geometry=big(120), name="New")
    with pytest.raises(CadError, match="stands there"):
        act(town, "undo", change=gone["change"])
    assert len(outlines(town)) == 3


# 7 and 8: what a building keeps --------------------------------------------------------------------------------------

def test_a_split_keeps_name_notes_height_and_floors(town):
    whole = act(town, "add", geometry=big(120, 0.0002), name="Mill", notes="Sample", height_ft=50, floors=4)
    out = act(town, "split", source=target(whole),
              parts=[{"geometry": big(119)}, {"geometry": big(121), "name": "Annex", "floors": None}])
    a, b = live(out)
    assert (a["name"], a["notes"], a["height_ft"], a["floors"]) == ("Mill", "Sample", 50, 4)
    assert (b["name"], b["notes"], b["height_ft"], b["floors"]) == ("Annex", "Sample", 50, None)


def test_a_height_stays_with_two_county_features_under_one_building(town):
    outer = big(120)
    refresh(town, [bldg(outer, 30, fid=1), bldg(square(lat_of(120), LON, 0.00001, 0.00001), 90, fid=2)])
    b = live(act(town, "edit", ref="buildings/1", name="Two"))[0]
    assert b["height_ft"] == 90 and len(b["county"]) == 2
    assert [f["properties"].get("ACTUAL_HEIGHT") for f in town.gis.features("buildings")] == [90]


# 9: no address is dropped silently -----------------------------------------------------------------------------------

def test_a_merge_keeps_every_address_or_refuses(town):
    a = act(town, "add", geometry=big(120), addresses=[f"{n} Example Ave" for n in range(2, 62, 2)])
    b = act(town, "add", geometry=big(130), addresses=[f"{n} Example Ave" for n in range(62, 122, 2)])
    out = act(town, "merge", sources=[target(a), target(b)])
    assert len(live(out)[0]["addresses"]) == 60
    c = act(town, "add", geometry=big(140), addresses=[f"{n} Example Ave" for n in range(200, 500, 2)])
    with pytest.raises(CadError, match="addresses"):
        act(town, "merge", sources=[target(out), target(c)])


# 10: a provisional spot and the neighbour ----------------------------------------------------------------------------

def test_a_provisional_building_never_wins_over_an_outline_near_by(town):
    at = lat_of(100) + 0.00005
    act(town, "add", lat=at + 0.00002, lon=LON, name="Shed", addresses=["104 Example Ave"])
    found = buildings.find(town, at, LON)
    assert (found["match"], found["bldg_key"][:4]) == ("nearest", "100|")


# 11: a restart never repeats a rev ------------------------------------------------------------------------------------

def test_the_layers_rev_does_not_repeat_after_a_restart(tmp_path):
    revs = []
    for name in ("One", "Two"):
        c = make_cad(tmp_path / name, geocoder=fake_geocode)
        c.gis = fake_gis()
        settle(c)
        act(c, "edit", **county(100), name=name)
        revs.append(c.gis._rev("buildings"))
        c.shutdown()
    assert revs[0] != revs[1]


# 12: deleted rows, and the app's retries -----------------------------------------------------------------------------

def test_a_deleted_rows_retried_delete_still_says_removed(v1, cad):
    cad.addrs.cad.geocoder = fake_geocode
    cad.gis = fake_gis()
    got = add_point(v1, label="gone", site=spot(100), **spot(100))[1]["point"]
    assert remove(v1, "points", got["id"], 1)[0] == 200
    before = dict(row(cad, int(got["id"])))
    out = act(cad, "edit", **county(100), geometry=big(100))
    after = dict(row(cad, int(got["id"])))
    assert after == before
    assert remove(v1, "points", got["id"], 1) [1]["result"] == "removed"
    act(cad, "undo", change=out["change"])
    assert linked(cad, int(got["id"])) == "buildings/7100"
    assert remove(v1, "points", got["id"], 1) [1]["result"] == "removed"


def test_the_apps_retried_uploads_during_a_re_link_add_nothing(v1, cad):
    cad.addrs.cad.geocoder = fake_geocode
    cad.gis = fake_gis()
    pkey, dkey = str(uuid.uuid4()), str(uuid.uuid4())
    add_point(v1, key=pkey, label="once", site=spot(100), **spot(100))
    add_doc(v1, key=dkey, title="once", site=spot(100))
    act(cad, "edit", **county(100), geometry=big(100))
    assert add_point(v1, key=pkey, label="once", site=spot(100), **spot(100))[0] == 200
    assert add_doc(v1, key=dkey, title="once", site=spot(100))[0] == 200
    assert labels(v1, spot(100)) == (["once"], ["once"])


# 13: restore re-links ------------------------------------------------------------------------------------------------

def test_restore_links_the_points_again(town):
    pid = point(town, 100)
    beside = town.preplan.create({"kind": "fdc", "lat": lat_of(100) + 0.00005, "lon": LON})["point"]["id"]
    out = act(town, "edit", **county(100), name="Ours")
    gone = act(town, "retire", **target(out))
    assert linked(town, pid) is None and linked(town, beside) is None
    b = act(town, "restore", **target(gone))["buildings"][0]
    assert linked(town, pid) == b["ref"] == linked(town, beside)


# holes, several polygons, two writes at once -------------------------------------------------------------------------

def test_a_courtyard_is_not_the_building_and_two_wings_are(town):
    outer = big(120, 0.0002, 0.0002)["coordinates"][0]
    hole = big(120, 0.00008, 0.00008)["coordinates"][0]
    ring = {"type": "Polygon", "coordinates": [outer, hole]}
    b = act(town, "add", geometry=ring, name="Court")["buildings"][0]
    assert buildings.find(town, lat_of(120), LON)["match"] != "inside"
    assert buildings.find(town, lat_of(120) + 0.00015, LON)["ref"] == b["ref"]
    wings = {"type": "MultiPolygon", "coordinates": [big(130)["coordinates"], big(134)["coordinates"]]}
    w = act(town, "add", geometry=wings, name="Wings")["buildings"][0]
    assert {buildings.find(town, lat_of(n), LON)["ref"] for n in (130, 134)} == {w["ref"]}
    with pytest.raises(CadError, match="hole"):
        act(town, "add", geometry={"type": "Polygon", "coordinates": [outer, big(150)["coordinates"][0]]})


def test_two_admins_at_once_one_is_refused(town):
    body, got = county(100), []

    def edit(name):
        try:
            got.append(act(town, "edit", **body, name=name)["ok"])
        except CadError as e:
            got.append(type(e).__name__)
    threads = [threading.Thread(target=edit, args=(n,)) for n in ("One", "Two")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert sorted(map(str, got)) == ["Conflict", "True"] and len(town.own_buildings.listing()["buildings"]) == 1


# 14: a bad row ------------------------------------------------------------------------------------------------------

GOOD = {"state": "live", "geometry": json.dumps(big(160)), "lat": lat_of(160), "lon": LON, "addresses": "[]",
        "former": "[]", "base": "[]"}
BAD = {"truncated": {"geometry": '{"type": "Polygon", "coordin'}, "empty": {"geometry": '{"type": "Polygon", "coordinates": []}'},
       "base": {"base": "[{}]"}, "addresses": {"addresses": "[{}]"}, "former": {"former": '{"a": 1}'},
       "lat": {"lat": "x"}, "state": {"base": "null"}}


@pytest.mark.parametrize("what", sorted(BAD))
def test_one_bad_row_costs_no_call_and_no_map(tmp_path, what):
    c = make_cad(tmp_path, geocoder=fake_geocode)
    c.gis = fake_gis()
    act(c, "edit", **county(102), name="Fine")
    pid = point(c, 100)
    v = {**GOOD, **BAD[what], "version": 1, "created_by": "x", "created_at": 1.0, "updated_by": "x", "updated_at": 1.0}
    with c.store.tx() as db:
        db.execute(f"INSERT INTO own_buildings ({', '.join(v)}) VALUES ({', '.join('?' * len(v))})", tuple(v.values()))
    c.shutdown()
    c = make_cad(tmp_path, geocoder=fake_geocode)
    c.gis = fake_gis()
    settle(c)
    names = [f["properties"].get("NAME") for f in json.loads(c.gis._layer_bytes("buildings")[1])["features"]]
    assert "Fine" in names and len(names) >= 2
    assert c.footprints.for_incident({"address": "100 Example Ave", "lat": lat_of(100), "lon": LON})["footprints"]
    assert buildings.find(c, lat_of(100), LON)["match"] == "inside"
    assert [p["id"] for p in c.preplan._at(key(100), lat_of(100), LON)] == [pid]
    assert c.premise._at(key(100), lat_of(100), LON) == []
    assert point(c, 100, "another")
    assert [b["name"] for b in c.own_buildings.listing()["buildings"]] == ["Fine"]


def test_a_build_that_fails_serves_the_last_good_one(town, monkeypatch):
    act(town, "edit", **county(100), name="Ours")
    monkeypatch.setattr(ownbuildings, "feature", lambda *a: 1 / 0)
    with town.own_buildings.store.tx() as db:
        db.execute("UPDATE own_buildings SET version = version + 1")
    refresh(town, town.gis.county("buildings"))
    assert "Ours" in [f["properties"].get("NAME") for f in town.gis.features("buildings")]
    assert buildings.find(town, lat_of(102), LON)["match"] == "inside"


# 15: nobody waits for a rebuild --------------------------------------------------------------------------------------

def test_readers_and_the_store_do_not_wait_for_a_rebuild(town, monkeypatch):
    act(town, "edit", **county(100), name="Ours")
    real, gate, started = town.own_buildings._county_under, threading.Event(), threading.Event()

    def slow(*a):
        started.set()
        gate.wait(10)
        return real(*a)
    monkeypatch.setattr(town.own_buildings, "_county_under", slow)
    town.gis.data["buildings"] = list(town.gis.data["buildings"])
    with town.gis._lock:
        town.gis._changed("buildings")
    t = time.perf_counter()
    assert "Ours" in [f["properties"].get("NAME") for f in town.gis.features("buildings")]
    assert started.wait(5)
    town.gis.features("buildings")
    with town.store.tx() as db:
        db.execute("UPDATE own_buildings SET notes = notes")
    assert time.perf_counter() - t < 2
    gate.set()
    settle(town)


# 16 and 17: bad input is a 400 ----------------------------------------------------------------------------------------

def test_a_merge_has_the_same_limits_as_a_drawing(town):
    a = act(town, "add", geometry=big(120), name="A")
    b = act(town, "add", geometry=big(3000), name="B")
    with pytest.raises(CadError, match="geometry"):
        act(town, "merge", sources=[target(a), target(b)])


HUGE = 10 ** 400


@pytest.mark.parametrize("op,body", [
    ("add", {"geometry": {"type": "Polygon", "coordinates": [[[HUGE, 41], [1, 1], [2, 2], [HUGE, 41]]]}}),
    ("add", {"lat": HUGE, "lon": 0, "name": "x"}),
    ("add", {"geometry": big(120), "height_ft": HUGE}),
    ("add", {"geometry": big(120), "name": "\ud800"}),
    ("add", {"geometry": big(120), "notes": "a\udfff"}),
    ("add", {"geometry": big(120), "addresses": ["12 \ud800 Ave"]}),
    ("add", {"geometry": big(120), "operator": "x", "key": "\ud800"}),
    ("undo", {"change": HUGE}),
    ("edit", {"id": HUGE, "version": 1, "name": "x"}),
    ("edit", {"ref": "buildings/@1.2.3,4", "name": "x"}),
    ("edit", {"ref": "buildings/own-" + "9" * 40, "version": 1}),
])
def test_bad_input_is_an_error_of_the_persons(town, op, body):
    with pytest.raises(CadError):
        act(town, op, **body)


def test_bad_queries_are_errors_of_the_persons(town):
    for q in ({"ref": ["buildings/@1.2.3,4"]}, {"lat": ["1e999"], "lon": ["0"]}, {"ref": ["buildings/own-" + "9" * 40]}):
        with pytest.raises(CadError):
            town.own_buildings.at(q)
    with pytest.raises(CadError):
        town.own_buildings.history({"id": ["9" * 40]})


# 18: a retried add ----------------------------------------------------------------------------------------------------

def test_a_retried_add_answers_as_the_first(town):
    k = str(uuid.uuid4())
    body = {"lat": lat_of(150), "lon": LON, "name": "Shed", "key": k}
    first = act(town, "add", **body)
    again = act(town, "add", **body)
    assert again["repeat"] and again["buildings"][0]["id"] == first["buildings"][0]["id"]
    assert len(town.own_buildings.listing()["buildings"]) == 1


# 19: the spots ---------------------------------------------------------------------------------------------------------

def test_the_spots_are_found_without_comparing_every_pair(town, monkeypatch):
    for n in range(40):
        act(town, "add", geometry=big(300 + n * 3), name=str(n))
    for n in range(20):
        town.preplan.create({"kind": "fdc", "lat": lat_of(100) + 0.001 + n * 1e-6, "lon": LON, "_spot": True,
                             "_ctx": None, "_author": "a@example.org"})
    calls, real = [], ownbuildings.contains
    monkeypatch.setattr(ownbuildings, "contains", lambda *a: calls.append(1) or real(*a))
    assert town.own_buildings.listing("provisional", "admin")["spots"]
    assert len(calls) <= 40


# 20: the release before this one --------------------------------------------------------------------------------------

def test_no_row_holds_a_building_only_this_release_knows(v1, cad):
    cad.addrs.cad.geocoder = fake_geocode
    cad.gis = fake_gis()
    add_point(v1, label="before", site=spot(100), **spot(100))
    add_doc(v1, title="before", site=spot(100))
    out = act(cad, "edit", **county(100), geometry=big(100))
    add_point(v1, label="after", site=spot(100), **spot(100))
    add_doc(v1, title="after", site=spot(100))
    act(cad, "add", geometry=big(150), name="New")
    add_point(v1, label="new", site=spot(150), **spot(150))
    for table in ("preplan_points", "preplan_docs"):
        refs = [r["building_ref"] for r in cad.store.q(f"SELECT building_ref FROM {table} ORDER BY id")]
        assert not [r for r in refs if str(r).startswith("buildings/own-")], table
        assert refs[:2] == ["buildings/7100", "buildings/7100"], table
    assert out["ok"] and labels(v1, spot(100)) == (["after", "before"], ["after", "before"])
