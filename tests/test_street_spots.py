"""Rigs on location with no real position, parked on the street at the address (sizeup/cad/streetspot.py: the lines and
who holds which place; static/streetpark.js: the spots, at a zoom).

Synthetic street grids with made-up names and points (test_rig_routes.py's builder); every call and rig is made up."""

import json
import math
import subprocess
from collections import Counter
from pathlib import Path

import pytest

from sizeup import roadgraph as rg
from sizeup.cad import mapview, streetspot as sp
from sizeup.cad.routes import Routes
from sizeup.cad.service import Cad, Settings

from tests.test_rig_routes import Ways, at
from tests.test_unit_follow import NODE, NOW, STATIC, Clock, needs_node

# a grid step: ~84 m east (i), ~88 m north (j)


def town():
    """Sample Street west-east along j=0, Example Avenue north-south at i=4 (a corner at 4,0)."""
    w = Ways()
    w.add([at(i, 0) for i in range(9)], name="Sample Street")
    w.add([at(4, j) for j in range(-3, 4)], name="Example Avenue")
    return w


def call(address, i, j, **kw):
    ll = at(i, j)
    return {"id": 7, "address": address, "lon": ll[0], "lat": ll[1], "status": "active", **kw}


def south(ll):                       # metres north of Sample Street's centre line (negative: south)
    return (ll[1] - at(0, 0)[1]) * 110_574


def test_the_address_street_not_the_side_street_at_a_corner():
    g = town().graph()
    # 8 m north of Sample Street's side, 3 m west of Example Avenue: the avenue is nearer, the address says the street
    lines = sp.find_lines(g, call("12 Sample St", 3.96, 0.15))
    assert len(lines) == 1
    ln = lines[0]
    assert all(abs(south(p)) < 0.5 for p in ln["pts"])                    # on Sample Street only
    assert not ln["fixed"] and ln["dir"] == 1
    a, b = ln["pts"][0], ln["pts"][-1]
    assert sp.bearing(a, b) == pytest.approx(270, abs=1)                  # westward: the building (north) on its right
    assert ln["step"] == 1                                                 # the corner behind: the queue grows off it
    assert sp.find_lines(g, call("12 Sample St", 2, 0.15))[0]["step"] == -1    # mid-block: behind the first rig


def test_the_nearest_road_when_the_address_street_is_not_there():
    g = town().graph()
    ln = sp.find_lines(g, call("5 Nowhere Rd", 2, 0.2))[0]
    assert all(abs(south(p)) < 0.5 for p in ln["pts"])
    assert sp.find_lines(g, call("@SAMPLE PLAZA", 2, 0.2))[0]["pts"] == ln["pts"]


def test_no_road_near_has_no_lines():
    g = town().graph()
    assert sp.find_lines(g, call("1 Far Field Way", 1, 3)) == []          # 260 m from the street
    assert sp.find_lines(g, {"address": "12 Sample St", "lat": None, "lon": None}) == []


def test_a_setback_building_still_finds_its_own_street():
    g = town().graph()
    assert sp.find_lines(g, call("12 Sample St", 2, 1.1))                  # 97 m back
    assert sp.find_lines(g, call("12 Other St", 2, 1.1)) == []             # not another's from there


def test_an_intersection_parks_on_both_streets_out_from_the_corner():
    g = town().graph()
    lines = sp.find_lines(g, call("Sample St & Example Ave", 4.02, 0.02))
    assert len(lines) == 2
    for ln in lines:
        assert ln["at"] == 0 and ln["step"] == 1 and ln["dir"] == -1       # from the corner, facing it
        assert sp.metres(ln["pts"][0], at(4, 0)) < 1
    assert abs(south(lines[0]["pts"][-1])) < 0.5 and abs(south(lines[1]["pts"][-1])) > 100


def test_the_line_bends_with_the_road_and_runs_on_past_a_rename():
    w = Ways()
    w.add([at(0, 0), at(1, 0), at(1.4, 0.15), at(1.7, 0.5)], name="Sample Street")
    w.add([at(1.7, 0.5), at(1.85, 0.9), at(2.0, 1.3)], name="Other Road")
    ln = sp.find_lines(w.graph(), call("3 Sample St", 0.8, -0.15))[0]
    assert [round(x, 6) for x in at(2.0, 1.3)] in (ln["pts"][0], ln["pts"][-1])   # round the bends, onto Other Road
    assert len(ln["pts"]) >= 6


def test_at_the_end_of_a_street_the_line_goes_on_round_the_corner():
    w = Ways()
    w.add([at(0, 0), at(0.6, 0)], name="Short Court")
    w.add([at(0.6, -2), at(0.6, 0), at(0.6, 2)], name="Cross Road")
    ln = sp.find_lines(w.graph(), call("2 Short Ct", 0.3, 0.12))[0]
    assert any(abs(south(p)) > 100 for p in ln["pts"])                     # Short Court is 50 m: on up Cross Road
    assert sum(sp.metres(a, b) for a, b in zip(ln["pts"], ln["pts"][1:])) > 200
    assert len(ln["gaps"]) == 1                                            # the corner, a junction of three


def test_a_one_way_street_sets_the_heading():
    w = Ways()
    w.add([at(i, 0) for i in range(5)], name="Sample Street", oneway="yes")      # eastbound
    ln = sp.find_lines(w.graph(), call("12 Sample St", 2, 0.2))[0]
    assert ln["fixed"] and ln["dir"] == 1
    assert sp.bearing(ln["pts"][0], ln["pts"][-1]) == pytest.approx(90, abs=1)
    assert sp.heading_on(ln, [at(4, 0), at(2, 0)]) == 1


def test_the_rig_faces_the_way_it_came():
    ln = sp.find_lines(town().graph(), call("12 Sample St", 2, 0.2))[0]    # its own way: westward
    assert sp.heading_on(ln, [at(0, 0), at(2, 0)]) == -1                   # came from the west, heading east
    assert sp.heading_on(ln, [at(4, 0), at(2, 0)]) == 1                    # from the east, heading west
    assert sp.heading_on(ln, [at(4, 1), at(4, 0), at(3, 0), at(2, 0)]) == 1
    assert sp.heading_on(ln, [at(2, 3), at(2, 1)]) == ln["dir"]            # nothing on this road: the line's own
    assert sp.heading_on(ln, None) == ln["dir"]


def test_a_highway_call_parks_on_the_highway_and_others_never_do():
    w = Ways()
    w.add([at(i, 0) for i in range(5)], hw="motorway", ref="I 95", name="I 95")
    g = w.graph()
    assert sp.find_lines(g, call("12 Sample St", 2, 0.2)) == []
    hwy = rg.highway_call("I-95 NB @ Exit 1")
    assert sp.find_lines(g, call("I-95 NB @ Exit 1", 2, 0.1), hwy)
    assert sp.find_lines(g, call("I-95 NB @ Exit 1", 2, 3), hwy) == []


def test_the_geometry_for_a_later_real_position():
    g = town().graph()
    s = sp.nearest_stretch(g, *at(2, 0.1))
    assert s["d"] == pytest.approx(8.8, abs=0.3) and s["bearing"] in (pytest.approx(90, abs=1), pytest.approx(270, abs=1))
    edge = sp.offset_m(s["ll"], 90, sp.edge_offset_m(g, s["edge"]))
    assert south(edge) == pytest.approx(-4.0, abs=0.1)                     # to the right of eastbound: south
    assert sp.spot(edge, 90, on="street_edge", estimated=False)["estimated"] is False
    with pytest.raises(ValueError):
        sp.spot(edge, 90, on="roof")


# ---- who holds which place ---------------------------------------------------------------------------------------------


def rig(unit, icon="engine", **kw):
    ll = at(2, 0.2)
    return {"unit": unit, "icon": icon, "place": "incident", "ring": 0, "incident_id": 7, "lon": ll[0], "lat": ll[1], **kw}


INC = call("12 Sample St", 2, 0.2)


def times(*rows):
    """history(): (unit, icon, on location at, cleared at)."""
    return lambda ids: [{"incident_id": 7, "unit": u, "icon": i, "onscene_at": t, "cleared_at": c} for u, i, t, c in rows]


def take(parking, g, rigs, inc=INC, **kw):
    out = {"markers": [dict(r) for r in rigs]}
    parking.apply(out, [inc], g, **kw)
    return out, {m["unit"]: m.get("park") for m in out["markers"]}


def test_rigs_arriving_together_line_up_aerials_first_chiefs_last():
    at_once = [(u, i, NOW, None) for u, i in (("2391", "suv"), ("R40", "rescue"), ("E60", "engine"), ("U65", "other"),
                                              ("TL2", "tower"))]
    got, slots = sp.places(times(*at_once)([7]))
    assert sorted(got, key=got.get) == ["TL2", "E60", "R40", "U65", "2391"]
    assert slots == ["tower", "engine", "rescue", "other", "suv"]
    got, _ = sp.places(times(("2391", "suv", NOW, None), ("TL2", "tower", NOW + 60, None))([7]))
    assert got == {"2391": 0, "TL2": 1}                                       # later: the place taken is kept


def test_places_are_kept_as_rigs_arrive_and_leave():
    tl, r40, car = ("TL2", "tower", NOW, None), ("R40", "rescue", NOW + 10, None), ("C9", "suv", NOW + 20, None)
    assert sp.places(times(tl, r40, car)([7])) == ({"TL2": 0, "R40": 1, "C9": 2}, ["tower", "rescue", "suv"])
    gone = ("R40", "rescue", NOW + 10, NOW + 30)
    assert sp.places(times(tl, gone, car)([7])) == ({"TL2": 0, "C9": 2}, ["tower", "rescue", "suv"])
    # too long for the empty place: at the end; short enough: in it
    assert sp.places(times(tl, gone, car, ("L31", "ladder", NOW + 40, None))([7]))[0]["L31"] == 3
    assert sp.places(times(tl, gone, car, ("E60", "engine", NOW + 40, None))([7]))[0]["E60"] == 1
    # the empty end is forgotten
    assert sp.places(times(tl, r40, ("C9", "suv", NOW + 20, NOW + 30))([7]))[1] == ["tower", "rescue"]


def test_a_restarted_hub_draws_a_call_the_same(tmp_path):
    g = town().graph()
    clock = Clock()

    def cad():
        c = Cad(Settings(db=str(tmp_path / "cad.sqlite")), log=lambda m: None, clock=clock)
        c.routes = Routes(lambda: g, lambda: c.eta, lambda: [], lambda: c.firehouses, log=lambda m: None,
                          spawn=lambda fn: fn(), clock=clock)
        return c
    c = cad()
    iid = c.store.create_incident(type="STRU", address="12 Sample St", lat=INC["lat"], lon=INC["lon"])
    ids = {u["name"]: u["id"] for u in c.store.units()}
    op = {"operator": "Lt. Example"}
    c.dispatch(iid, {"unit_ids": [ids[n] for n in ("2391", "R40", "E60", "TL2")], **op})
    for name in ("2391", "R40"):                      # the car first, then the rest a minute apart
        clock.t += 60
        c.unit_status(ids[name], {"status": "OL", **op})
    clock.t += 60
    c.unit_status(ids["E60"], {"status": "OL", **op})
    c.unit_status(ids["TL2"], {"status": "OL", **op})

    def seen(c):
        m = c.state()["map"]
        return ({x["unit"]: x.get("park") for x in m["markers"] if x["place"] == "incident"}, m["parking"][str(iid)])
    before = seen(c)
    assert before[0] == {"2391": 0, "R40": 1, "TL2": 2, "E60": 3}
    assert seen(cad()) == before
    clock.t += 60
    c.unit_status(ids["R40"], {"status": "AV", **op})
    before = seen(c)
    assert seen(cad()) == before and before[0] == {"2391": 0, "TL2": 2, "E60": 3}


def test_a_real_position_wins_and_a_rig_not_there_yet_takes_no_slot():
    g, p = town().graph(), sp.Parking()
    fix = rig("E61", place="position", lon=at(6, 2)[0], lat=at(6, 2)[1])
    waiting = rig("E62", ring=1)
    out, got = take(p, g, [fix, waiting, rig("E60")], history=times(("E60", "engine", NOW, None)))
    assert got == {"E61": None, "E62": None, "E60": 0}
    m = out["markers"][0]
    assert (m["lon"], m["lat"]) == tuple(at(6, 2))


def test_no_graph_no_parking_and_no_road_search_on_a_refresh(monkeypatch):
    p = sp.Parking()
    assert take(p, None, [rig("E60")])[0]["parking"] == {}
    g, n = town().graph(), []
    real = sp.find_lines
    monkeypatch.setattr(sp, "find_lines", lambda *a: n.append(1) or real(*a))
    for _ in range(5):
        take(p, g, [rig("E60")])
    assert n == [1]


def test_the_way_it_came_comes_from_its_route():
    g, p = town().graph(), sp.Parking()
    out, _ = take(p, g, [rig("E60")], path_of=lambda unit, iid: [at(0, 0), at(2, 0)])
    assert out["markers"][0]["park_dir"] == -1
    out, _ = take(p, g, [rig("E60")])                                      # the route gone: as it was
    assert out["markers"][0]["park_dir"] == -1
    out, _ = take(sp.Parking(), g, [rig("E60")])                           # a restart: not known, the line's own
    assert "park_dir" not in out["markers"][0]


def test_a_pin_by_a_junction_gets_one_line_not_one_doubled_back():
    ln = sp.find_lines(town().graph(), call("5 Nowhere Rd", 3, 0.001))[0]      # snaps onto a node
    assert len({tuple(p) for p in ln["pts"]}) == len(ln["pts"])


def test_a_rig_that_drove_its_route_parks_facing_the_way_it_came():
    g = town().graph()
    clock = Clock()
    c = Cad(Settings(), log=lambda m: None, clock=clock)
    hq = {"name": "HQ", "ll": at(0, 0)}                                    # west of the call: it comes heading east
    c.firehouses = [hq]
    c.routes = Routes(lambda: g, lambda: c.eta, lambda: [], lambda: c.firehouses, log=lambda m: None,
                      spawn=lambda fn: fn(), clock=clock)
    unit = {"id": 1, "name": "E60", "kind": "engine", "board": "main", "station": "HQ", "incident_id": 7}
    inc = dict(INC, number="26-000007")
    out = c.map_slice([dict(unit, status="RS", status_at=NOW)], [inc], {}, NOW)
    assert out["routes"] and "park" not in out["markers"][0]
    clock.t += 120
    out = c.map_slice([dict(unit, status="OL", status_at=clock.t)], [inc], {}, clock.t)
    m = out["markers"][0]
    line = out["parking"]["7"]["lines"][0]
    assert m["place"] == "incident" and line["dir"] == 1 and m["park_dir"] == -1     # against the line: eastward


def test_the_cads_map_has_the_lines_and_the_apps_does_not():
    c = Cad(Settings(), log=lambda m: None)
    g = town().graph()

    class R:
        def graph(self): return g
        def call_of(self, inc): return rg.LOCAL
        def path_of(self, u, i): return None
        def for_map(self, *a): return {}
    c.routes = R()
    unit = {"id": 1, "name": "E60", "kind": "engine", "status": "OL", "board": "main", "incident_id": 7}
    out = c.map_slice([unit], [dict(INC, number="26-000007")], {}, NOW)
    assert out["markers"][0]["place"] == "incident" and out["markers"][0]["park"] == 0 and out["parking"]["7"]["lines"]
    assert "park" not in mapview.map_slice([unit], [INC], c.lists.role, c.firehouses)["markers"][0]   # (/api/v1/rigs)


# ---- the spots, in node -------------------------------------------------------------------------------------------------

JS = r"""
const fs = require("fs");
global.window = global;
eval(fs.readFileSync(process.argv[2], "utf8"));
const IN = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
const SIZE = { engine: [10.5, 2.5, 32, 12], tower: [14.2, 2.5, 38, 12], rescue: [11.5, 2.5, 34, 13], suv: [5.3, 2.05, 20, 10], ladder: [15, 2.5, 40, 12] };
const state = {};
const out = IN.runs.map(([ppm, markers]) => {
  const size = (i, p) => [Math.max(SIZE[i][2], SIZE[i][0] * p), Math.max(SIZE[i][3], SIZE[i][1] * p)];
  return { markers: StreetPark.park(markers, IN.M, ppm, size, state), stale: StreetPark.stale(state, ppm * 1.5) };
});
console.log(JSON.stringify(out));
"""


def spots(tmp_path, M, runs):
    (tmp_path / "h.js").write_text(JS)
    (tmp_path / "in.json").write_text(json.dumps({"M": M, "runs": runs}))
    r = subprocess.run([NODE, str(tmp_path / "h.js"), str(STATIC / "streetpark.js"), str(tmp_path / "in.json")],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def built(g, inc, rigs, parking=None, **kw):
    out = {"markers": [dict(r) for r in rigs], "incidents": [{"id": inc["id"], "lat": inc["lat"], "lon": inc["lon"]}]}
    (parking or sp.Parking()).apply(out, [inc], g, **kw)
    return out


def size_m(icon, ppm):
    px = {"engine": (10.5, 2.5, 32, 12), "tower": (14.2, 2.5, 38, 12), "rescue": (11.5, 2.5, 34, 13), "suv": (5.3, 2.05, 20, 10),
          "ladder": (15, 2.5, 40, 12)}[icon]
    return max(px[2], px[0] * ppm) / ppm, max(px[3], px[1] * ppm) / ppm


def corners(m, ppm):
    """The drawn box's corners, metres from at(0, 0)."""
    L, W = size_m(m["icon"], ppm)
    o = at(0, 0)
    cx, cy = (m["lon"] - o[0]) * 111_320 * math.cos(math.radians(o[1])), (m["lat"] - o[1]) * 110_574
    h = math.radians(m["heading"])
    ux, uy = math.sin(h), math.cos(h)
    return [(cx + a * ux * L / 2 + b * uy * W / 2, cy + a * uy * L / 2 - b * ux * W / 2) for a, b in ((1, 1), (1, -1), (-1, -1), (-1, 1))]


def apart(a, b):
    for poly in (a, b):
        for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
            nx, ny = y2 - y1, x1 - x2
            pa, pb = [x * nx + y * ny for x, y in a], [x * nx + y * ny for x, y in b]
            if max(pa) <= min(pb) + 1e-6 or max(pb) <= min(pa) + 1e-6:
                return True
    return False


def check(out, ppm, pin):
    parked = [m for m in out["markers"] if m.get("spot")]
    boxes = [corners(m, ppm) for m in parked]
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            assert apart(a, b)
    o = at(0, 0)
    px, py = (pin[0] - o[0]) * 111_320 * math.cos(math.radians(o[1])), (pin[1] - o[1]) * 110_574
    r = 6 / ppm
    for a in boxes:
        assert apart(a, [(px - r, py - r), (px + r, py - r), (px + r, py + r), (px - r, py + r)])
    return parked


@needs_node
@pytest.mark.parametrize("ppm", [1.2, 2.2, 4.4])
def test_a_line_of_many_rigs_never_overlaps_and_starts_in_front(tmp_path, ppm):
    g = town().graph()
    rigs = [rig(f"E{60 + i}", ("tower", "rescue", "suv", "engine", "ladder")[i % 5]) for i in range(9)]
    M = built(g, INC, rigs)
    [got] = spots(tmp_path, M, [[ppm, M["markers"]]])
    parked = check(got, ppm, at(2, 0.2))
    assert len(parked) == 9
    assert abs((parked[0]["lon"] - at(2, 0)[0]) * 84_000) < 25                 # the first in front of the address
    assert all(m["heading"] == pytest.approx(270, abs=1) and abs(south([m["lon"], m["lat"]]) - 1.5) < 0.2 for m in parked)
    assert all(m["spot"]["estimated"] and m["spot"]["on"] == "street_centre" for m in parked)


@needs_node
def test_rigs_with_no_room_are_at_the_calls_own_spot(tmp_path):
    """An isolated stub holds only some of six: the rest are at the address's spot on the street, never round the pin."""
    w = Ways()
    w.add([at(0, 0), at(0.6, 0)], name="Short Court")
    inc = call("2 Short Ct", 0.3, 0.15)
    M = built(w.graph(), inc, [rig(f"E{60 + i}") for i in range(6)])
    [got] = spots(tmp_path, M, [[2.2, M["markers"]]])
    assert all(m.get("spot") for m in got["markers"])
    extra = Counter((m["lon"], m["lat"]) for m in got["markers"])
    (own, n), = [(k, n) for k, n in extra.items() if n > 1]                    # one spot shared: theirs
    assert n > 1 and abs(south(list(own)) - 1.5) < 0.2 and abs((own[0] - at(0.3, 0)[0]) * 84_000) < 5


@needs_node
def test_a_corner_and_a_bend(tmp_path):
    inc = call("Sample St & Example Ave", 4, 0)
    M = built(town().graph(), inc, [rig(f"E{60 + i}") for i in range(4)])
    [got] = spots(tmp_path, M, [[2.0, M["markers"]]])
    parked = check(got, 2.0, at(4, 0))
    assert len(parked) == 4
    assert {round(m["heading"]) % 180 for m in parked} == {90, 0}                # both streets
    w = Ways()
    w.add([at(0, 0), at(1, 0), at(1.4, 0.15), at(1.6, 0.5), at(1.7, 1.2)], name="Sample Street")
    inc = call("9 Sample St", 0.9, -0.2)
    M = built(w.graph(), inc, [rig(f"E{60 + i}") for i in range(8)])
    [got] = spots(tmp_path, M, [[1.6, M["markers"]]])
    parked = check(got, 1.6, at(0.9, -0.2))
    assert len(parked) == 8 and len({round(m["heading"] / 10) for m in parked}) > 2


@needs_node
def test_leaving_moves_nobody(tmp_path):
    g = town().graph()
    rigs = [rig("TL2", "tower"), rig("R40", "rescue"), rig("C2410", "suv")]
    rows = [("TL2", "tower", NOW, None), ("R40", "rescue", NOW + 10, None), ("C2410", "suv", NOW + 20, None)]
    gone = [rows[0], ("R40", "rescue", NOW + 10, NOW + 30), rows[2]]
    runs = [built(g, INC, rigs, history=times(*rows)),
            built(g, INC, [rigs[0], rigs[2]], history=times(*gone)),
            built(g, INC, [rigs[0], rigs[2], rig("E60")], history=times(*gone, ("E60", "engine", NOW + 40, None)))]
    got = [spots(tmp_path, o, [[2.0, o["markers"]]])[0] for o in runs]
    where = [{m["unit"]: (m["lon"], m["lat"]) for m in o["markers"]} for o in got]
    assert where[0]["C2410"] == where[1]["C2410"] == where[2]["C2410"]
    assert where[0]["TL2"] == where[2]["TL2"]


def along(m):
    """Metres east of at(0, 0) of a drawn rig's two ends."""
    xs = [x for x, _ in corners(m, 2.0)]
    return min(xs), max(xs)


@needs_node
def test_an_address_at_the_tip_of_a_dead_end(tmp_path):
    w = Ways()
    w.add([at(0, 0), at(0.3, 0)], name="Short Court")
    w.add([at(0.3, -2), at(0.3, 0), at(0.3, 2)], name="Cross Road")
    inc = call("1 Short Ct", 0.0, 0.1)                                     # the very end of it
    M = built(w.graph(), inc, [rig(f"E{60 + i}") for i in range(4)])
    [got] = spots(tmp_path, M, [[2.0, M["markers"]]])
    assert len(check(got, 2.0, at(0.0, 0.1))) == 4                         # round the corner onto Cross Road


@needs_node
def test_no_rig_across_an_intersection(tmp_path):
    g = town().graph()
    inc = call("12 Sample St", 3.9, 0.2)                                   # just short of the corner at i = 4
    M = built(g, inc, [rig(f"E{60 + i}") for i in range(6)])
    [got] = spots(tmp_path, M, [[2.0, M["markers"]]])
    corner = 4 * 0.001 * 111_320 * math.cos(math.radians(at(0, 0)[1]))
    parked = check(got, 2.0, at(3.9, 0.2))
    assert len(parked) == 6
    for m in parked:
        lo, hi = along(m)
        assert hi < corner - 4 or lo > corner + 4


@needs_node
def test_a_short_rig_never_slips_ahead_of_a_longer_one_that_cleared_the_junction(tmp_path):
    g = town().graph()
    M = built(g, INC, [rig(f"E{60 + i}", "tower" if i % 2 == 0 else "suv") for i in range(8)],   # the queue: eastward
              history=times(*[(f"E{60 + i}", "tower" if i % 2 == 0 else "suv", NOW + 10 * i, None) for i in range(8)]))
    [got] = spots(tmp_path, M, [[2.0, M["markers"]]])
    lons = [m["lon"] for m in check(got, 2.0, at(2, 0.2))]
    assert len(lons) == 8 and lons == sorted(lons)


@needs_node
def test_a_real_rig_standing_on_the_line_keeps_its_stretch(tmp_path):
    g = town().graph()
    M = built(g, INC, [rig("E60")])
    [got] = spots(tmp_path, M, [[2.0, M["markers"]]])
    spot = (got["markers"][0]["lon"], got["markers"][0]["lat"])            # where E60 would be
    real = rig("E61", place="position", lon=spot[0], lat=spot[1], heading=270.0)
    M = built(g, INC, [rig("E60"), real])
    [got] = spots(tmp_path, M, [[2.0, M["markers"]]])
    e60, e61 = got["markers"]
    assert (e61["lon"], e61["lat"]) == spot and not e61.get("spot")        # never moved
    assert apart(corners(e60, 2.0), corners(dict(e61, heading=270.0), 2.0))
    [moving] = spots(tmp_path, M, [[2.0, [e60 | {"place": "incident"}, real | {"speed": 9.0}]]])
    assert (moving["markers"][0]["lon"], moving["markers"][0]["lat"]) == pytest.approx(spot)     # driving by: no


@needs_node
def test_zooming_out_never_moves_a_rig_aside(tmp_path):
    """#1752: further out than MIN_PPM (1.1 px a metre) the places stay those of MIN_PPM; a real position never moves."""
    M = built(town().graph(), INC, [rig("E60"), rig("E61"), rig("E62", place="position")])
    got = spots(tmp_path, M, [[z, M["markers"]] for z in (1.1, 0.5, 0.05, 0.0, 1.1)])
    first = [(m["lon"], m["lat"]) for m in got[0]["markers"]]
    for o in got:
        assert [(m["lon"], m["lat"]) for m in o["markers"]] == first
        assert [bool(m.get("spot")) for m in o["markers"]] == [True, True, False]


@needs_node
def test_a_rig_not_there_yet_is_at_the_calls_spot_and_with_no_lines_at_its_point(tmp_path):
    g = town().graph()
    M = built(g, INC, [rig("E62", ring=1)])                                # no rig on location: the call has lines anyway
    assert M["parking"]["7"]["slots"] == [] and M["parking"]["7"]["lines"]
    [got] = spots(tmp_path, M, [[2.0, M["markers"]]])
    m, = got["markers"]
    assert m["spot"]["estimated"] and abs(south([m["lon"], m["lat"]]) - 1.5) < 0.2
    M = built(None, INC, [rig("E62", ring=1), rig("E60")])
    [got] = spots(tmp_path, M, [[2.0, M["markers"]]])
    assert [(m["lon"], m["lat"]) for m in got["markers"]] == [(rig("x")["lon"], rig("x")["lat"])] * 2


def test_a_call_that_cannot_be_read_has_no_lines_and_the_others_park():
    g, parking = town().graph(), sp.Parking()
    good, bad = call("12 Sample St", 2, 0.15), call("14 Sample St", 2, 0.15, id=8)
    bad["lon"] = float("inf")
    markers = [{"unit": u, "place": "incident", "ring": 0, "incident_id": i} for u, i in (("E1", 8), ("E2", 7))]

    def apply():
        out = {"markers": [dict(m) for m in markers]}
        parking.apply(out, [good, bad], g)
        return out
    out = apply()
    assert set(out["parking"]) == {"7"} and "park" not in out["markers"][0]
    assert parking.calls[8]["lines"] == []                                # not searched for again
    assert set(apply()["parking"]) == {"7"}
