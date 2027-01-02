"""No ring or arc of rigs, round a firehouse or round a call (GitHub #1752).

The admin: rigs are never fanned out. At a call each is where it really is (a live fix) or on its estimated spot on the
street, and rigs on top of one another are one mark with their codes. In quarters they stand side by side as in the
bays, noses the way out; zoomed out they are the firehouse's count, and a mark for those dispatched but still there.

cadmap.js in node with the stand-in MapLibre from test_unit_follow.py. The stations, statuses, calls and fixes are made
up."""

import math
import re

import pytest

from sizeup.cad import mapview
from sizeup.cad.routes import way_out
from sizeup.cad.service import Cad, Settings

from tests.test_api_v1_map import HOUSES, read, v1_of
from tests.test_api_v1_reads import LAT, LON, conforms, get, seed
from tests.test_rig_routes import Ways, at
from tests.test_unit_follow import STATIC, Clock, needs_node, run

OP = {"operator": "Lt. Example"}
CALL = [-73.6600, 41.0085]
RIGS = ("E60", "E61", "E62", "E63", "E64")


def page_state(on_call=(), dispatched=(), oos=(), **kw):
    """Made up: five engines at HQ; `on_call` on location at a call, `dispatched` to it but still in quarters."""
    c = Cad(Settings(), log=lambda m: None, clock=Clock())
    hq = c.firehouses[0]["name"]
    uid = {u["name"]: u["id"] for u in c.store.units()}
    for name in RIGS:
        c.unit_station(uid[name], {"station": hq, **OP})
    for name in oos:
        c.unit_status(uid[name], {"status": "OS", **OP})
    inc = c.create({"type": "ALARM", "address": "100 Example Ave", "lat": CALL[1], "lon": CALL[0], **OP})
    if on_call:
        c.attach(inc["id"], {"unit_ids": [uid[n] for n in on_call], "status": "OL", **OP})
    if dispatched:
        c.dispatch(inc["id"], {"unit_ids": [uid[n] for n in dispatched], **OP})
    st = c.state()
    return {"map": st["map"], "lists": st["lists"], "static": str(STATIC), "hq": hq, "firehouses": c.firehouses, **kw}


PRE = r"""
const zoomTo = (z) => { rm.userMoved = true; rm.map.zoom = z; rm.map.emit("zoom"); rm.map.emit("zoomend"); };
rm.opts.scene.firehouses = IN.firehouses;
L.opts.quarters = IN.quarters || "always";
rm.map.addSource("firehouses"); L.fhSig = null; L.draw();
const marks = () => [...L.marks.entries()].map(([k, r]) => [k, r.words, r.marker.off, r.marker.getLngLat()]);
const where = (u) => [chip(u).marker.off, chip(u).marker.getLngLat().lng, chip(u).marker.getLngLat().lat, cls(u).includes("folded")];
const house = () => rm.map.sources.firehouses.data.features.find((f) => f.properties.name === IN.hq);
"""


@needs_node
@pytest.mark.parametrize("board", [False, True])
def test_no_rig_at_a_call_or_a_firehouse_gets_a_ring_offset(tmp_path, board):
    """At every zoom: a rig at a call has no pixel offset and is at the call; in quarters the offsets are straight rows."""
    o = run(tmp_path, PRE + r"""
L.opts.board = IN.board;
out.z = [];
for (let z = 8; z <= 19.5; z += 0.5) {
  zoomTo(z);
  out.z.push({ z, call: ["E60", "E61", "E62"].map(where), home: ["E63", "E64"].map(where), marks: marks() });
}
""", page_state(on_call=("E60", "E61", "E62"), board=board))
    for at_zoom in o["z"]:
        for off, lng, lat, _ in at_zoom["call"]:
            assert off == [0, 0] and [lng, lat] == CALL, at_zoom["z"]                 # no lines here: the call's point
        (a, *_), (b, *_) = at_zoom["home"]
        if at_zoom["z"] >= (16 if board else 15):
            ppm = 512 * 2 ** at_zoom["z"] / (40075016.686 * math.cos(math.radians(41.02)))
            pitch = max(round(max(12, 2.5 * ppm)) + 4, 16)                              # an engine is 2.5 m wide
            assert abs(a[1]) <= 1 and abs(b[1]) <= 1 and abs(b[0] - a[0] - pitch) <= 1, at_zoom["z"]   # one straight line
        else:
            assert a == b == [0, 0]
        for key, _, off, ll in at_zoom["marks"]:
            # a mark's label is on its place, or just below the call's pin (#1752): never aside
            assert off[0] == 0 and off[1] >= 0 and [ll["lng"], ll["lat"]] == CALL, key


@needs_node
def test_a_row_is_in_board_order_behind_the_icon_and_nobody_changes_places(tmp_path):
    data = page_state(dispatched=("E62",), oos=("E61",))
    for f in data["map"]["stations"]:
        if f["name"] == data["hq"]:
            f["out"] = 180.0                                    # out of the bays southward
    o = run(tmp_path, PRE + r"""
zoomTo(15.5);
const row = () => ["E60", "E61", "E62", "E63", "E64"].map((u) => chip(u).marker.off);
out.row = row(); out.rot = chip("E60").el.style["--rot"]; out.cls = cls("E61"); out.lbl = chip("E61").lbl.className;
out.house = [house().properties.side, house().geometry.coordinates];
setMap({ ...IN.map, markers: IN.map.markers.map((m) => (m.unit === "E60" ? { ...m, status: "OS", look: "oos" } : m)) });
out.status = row();
setMap({ ...IN.map, markers: IN.map.markers.map((m) => (m.unit === "E62" ? { ...m, place: "incident", lon: IN.map.incidents[0].lon, lat: IN.map.incidents[0].lat, look: "onscene" } : m)) });
out.away = ["E60", "E61", "E63", "E64"].map((u) => chip(u).marker.off);
""", data)
    assert o["row"] == [[32, 0], [16, 0], [0, 0], [-16, 0], [-32, 0]]      # board order, from the rigs' left as they face out
    assert o["rot"] == "180deg" and "row" in o["cls"] and "look-oos" in o["cls"] and "lbl-row" in o["lbl"]
    assert o["status"] == o["row"] and o["away"] == [o["row"][i] for i in (0, 1, 3, 4)]
    hq = next(f for f in data["firehouses"] if f["name"] == data["hq"])
    side, (lon, lat) = o["house"]
    assert side == "bottom" and lat > hq["ll"][1] and abs(lon - hq["ll"][0]) < 1e-9       # behind: north, the name above


@needs_node
def test_row_layout_numbers(tmp_path):
    """The numbers the app matches: 4 px between drawn widths (16 centre to centre at least), one row however many, tails
    on one line, the icon 22 px behind it."""
    o = run(tmp_path, r"""
out.eleven = CadMap.rowLayout(Array(11).fill([32, 12]), 0);
out.mixed = CadMap.rowLayout([[40, 20], [20, 10], [48, 12]], 0); out.east = CadMap.rowLayout([[40, 20], [40, 20]], 90);
out.words = [["E1"], ["E1", "L1"], ["E1", "L1", "R1"]].map(CadMap.markWords); out.px = CadMap.GROUP_PX;
""", page_state())
    assert o["eleven"]["at"] == [[16 * (i - 5), 0] for i in range(11)] and o["eleven"]["icon"] == 16 + 22
    # centres: 19 and 16 px apart (half the two widths + 4, 16 at least), centred; the shorter ones back to the tail line
    assert o["mixed"]["at"] == [[-17, 4], [2, 14], [18, 0]] and o["mixed"]["icon"] == 24 + 22
    assert o["east"]["at"] == [[0, -12], [0, 12]] and o["east"]["icon"] == 42
    assert o["words"] == ["E1", "E1 · L1", "E1 +2"] and o["px"] == 32


@needs_node
def test_the_count_is_the_rigs_that_can_be_sent_even_one_and_none_has_none(tmp_path):
    o = run(tmp_path, PRE + r"""
zoomTo(13);
out.one = [L.badges.get(IN.hq).el.textContent, marks()];
CadMap.hoverUnits(["E60"]); out.hover = [L.badges.get(IN.hq).el.textContent, marks().map((m) => m[1])]; CadMap.hoverUnits([]);
setMap({ ...IN.map, markers: IN.map.markers.map((m) => (m.unit === "E60" ? { ...m, status: "OS", look: "oos" } : m)) });
out.none = [[L.badges.get(IN.hq).el.textContent, L.badges.get(IN.hq).el.className.includes("none")], marks(), ["E60", "E61"].map((u) => where(u)[3])];
""", page_state(oos=("E61", "E62", "E63", "E64")))
    assert o["one"] == ["1", []] and o["hover"] == ["1", ["E60"]]
    assert o["none"] == [["", True], [], [True, True]]


@needs_node
def test_rigs_on_one_spot_are_one_mark_with_their_codes(tmp_path):
    data = page_state(on_call=("E60", "E61", "E62"), dispatched=("E63",))
    for m in data["map"]["markers"]:
        if m["unit"] == "E63":                                    # there too, not there yet (no home station's case)
            m.update(place="incident", lon=CALL[0], lat=CALL[1], ring=1, station="")
    o = run(tmp_path, PRE + r"""
zoomTo(16);
const mk = () => L.marks.get("call:E60");
out.first = [marks().map((m) => m.slice(0, 2)), mk().el.style["--c"], ["E60", "E63"].map(where).map((w) => w[3])];
CadMap.hoverUnits(["E62"]); out.hover = [mk().words, mk().el.className.includes("hot")]; CadMap.hoverUnits([]);
talking.E61 = { rig: "E61", channel: "FG1", key: "k" }; setMap(IN.map); out.talk = mk().words; delete talking.E61; setMap(IN.map);
mk().el.fire("click");
out.list = [L.pop.hidden, L.pop.find("cm-pop-head")[0].textContent.replace(/\u00a0/g, " "), L.pop.find("cm-st-row").map((r) => r.dataset.unit)];
L.pop.find("cm-st-row")[1].fire("click"); out.follow = [rm.fol.id, L.pop.hidden]; rm.map.emit("zoomend");
out.followed = [mk().words, mk().el.className.includes("followed")];
""", data)
    st = {s["code"]: s["bg"] for s in data["lists"]["unit_statuses"]}
    marks, color, folded = o["first"]
    assert marks == [["call:E60", "E60 +3"]] and folded == [True, True]
    assert color == st["DP"]                                        # dispatched is the most urgent
    assert o["hover"] == ["E62 +3", True] and o["talk"] == "E61 +3"
    assert o["list"] == [False, "4 rigs 4 rigs · 4 on calls", ["E60", "E61", "E62", "E63"]]
    assert o["follow"] == ["E61", True] and o["followed"] == ["E61 +3", True]


@needs_node
def test_apart_rigs_are_not_marked_and_a_moving_one_never(tmp_path):
    """The stand-in map is 1e5 px a degree: 32 px is 0.00032 deg. A live fix standing on location joins; moving, never."""
    data = page_state(on_call=("E60", "E61", "E62"))
    lons = {"E60": CALL[0], "E61": CALL[0] + 0.00033, "E62": CALL[0] + 0.00001}
    for m in data["map"]["markers"]:
        if m["unit"] in lons:
            m["lon"] = lons[m["unit"]]
    o = run(tmp_path, PRE + r"""
zoomTo(16);
out.apart = marks().map((m) => m.slice(0, 2)); out.e61 = where("E61");
const live = (speed) => ({ ...IN.map, markers: IN.map.markers.map((m) => (m.unit === "E62" || m.unit === "E60" ? { ...m, place: "position", at: Date.now() / 1000, speed: m.unit === "E62" ? speed : 0 } : m)) });
setMap(live(0)); out.standing = marks().map((m) => m.slice(0, 2));
setMap(live(9)); out.moving = [marks(), where("E62")[3], where("E60")[3]];
""", data)
    assert o["apart"] == [["call:E60", "E60 · E62"]] and o["e61"][3] is False and o["e61"][0] == [0, 0]
    assert o["standing"] == [["call:E60", "E60 · E62"]]                          # both really seen
    assert o["moving"] == [[], False, False]


@needs_node
def test_dispatched_but_still_in_quarters_is_a_mark_left_of_the_icon(tmp_path):
    o = run(tmp_path, PRE + r"""
zoomTo(13);
out.marks = marks().map((m) => m.slice(0, 3));
out.badge = L.badges.get(IN.hq).el.textContent; out.side = house().properties.side;
""", page_state(dispatched=("E61", "E63")))
    assert o["marks"] == [["station:PCFD Headquarters", "E61 · E63", [-18, 0]]]
    assert o["badge"] == "3" and o["side"] == "left"


def test_the_ring_is_gone():
    js = (STATIC / "cadmap.js").read_text()
    for gone in ("STATION_R", "INC_R", "RING_GAP", "DOT_R", "DOT_W", "CHIP_W", "setGrow", '" outer"'):
        assert not re.search(rf"\b{gone}\b", js) if gone[0].isalpha() else gone not in js, gone


@needs_node
def test_rigs_in_quarters_are_drawn_only_on_a_tap(tmp_path):
    """The admin, "at the moment": the icon, the name and the count; a tap lists, and close in draws that one row."""
    assert 'const QUARTERS = "onTap";' in (STATIC / "cadmap.js").read_text()
    o = run(tmp_path, PRE + r"""
const drawn = () => ["E60", "E61", "E62", "E63", "E64"].filter((u) => !where(u)[3]);
const count = () => L.badges.get(IN.hq).el.textContent;
out.z = [9, 13, 15.5, 18].map((z) => { zoomTo(z); return [drawn(), count(), marks().map((m) => m[1])]; });
zoomTo(15.5);
L.badges.get(IN.hq).el.fire("click");                                       // (a button: Enter is its click)
out.open = [drawn(), L.pop.hidden, L.pop.find("cm-st-row").length, count(), marks(), house().properties.side];
zoomTo(13); out.far = [drawn(), L.pop.hidden, marks().map((m) => m[1])];
zoomTo(15.5); out.back = drawn().length;
L.closePicker(); out.closed = [drawn(), house().properties.side || ""];
L.openStation(IN.hq); L.openStation("Another firehouse"); out.other = drawn();
L.closePicker();
L.opts.board = true; zoomTo(17); L.openStation(IN.hq); out.board = [drawn(), L.pop.hidden]; L.closePicker();   // no row
""", page_state(dispatched=("E62",), oos=("E61",), quarters="onTap"))
    for drawn, count, marks in o["z"]:
        assert (drawn, count, marks) == ([], "3", ["E62"])
    assert o["open"] == [["E60", "E61", "E62", "E63", "E64"], False, 5, "3", [], "top"]
    assert o["far"] == [[], False, ["E62"]] and o["back"] == 5
    assert o["closed"] == [[], "left"] and o["other"] == []
    assert o["board"] == [[], False]


@needs_node
def test_a_rig_in_quarters_is_found_by_its_code_not_its_vehicle(tmp_path):
    o = run(tmp_path, PRE + r"""
zoomTo(16);
const state = () => [marks().map((m) => m[1]), where("E63")[3]];
CadMap.hoverUnits(["E63"]); out.hover = state(); CadMap.hoverUnits([]); out.off = state();
talking.E61 = { rig: "E61", channel: "FG1", key: "k" }; setMap(IN.map); out.talk = state(); delete talking.E61;
L.fol = { id: "E64", pan() {}, chip() {} }; L.draw(); out.followed = marks().map((m) => m[1]);
""", page_state(quarters="onTap"))
    assert o["hover"] == [["E63"], True] and o["off"] == [[], True] and o["talk"] == [["E61"], True]
    assert o["followed"] == ["E64"]


@needs_node
def test_only_a_rig_the_hub_puts_in_quarters_goes_and_a_sent_one_we_see_never(tmp_path):
    data = page_state(dispatched=("E62",), quarters="onTap")
    o = run(tmp_path, PRE + r"""
zoomTo(16);
const hq = IN.firehouses.find((f) => f.name === IN.hq);
const fix = (unit, extra) => ({ ...IN.map, markers: IN.map.markers.map((m) => (m.unit === unit
  ? { ...m, place: "position", group: `unit:${unit}`, lon: hq.ll[0], lat: hq.ll[1], at: Date.now() / 1000, ...extra } : m)) });
const count = () => L.badges.get(IN.hq).el.textContent;
setMap(fix("E60", { quarters: true })); out.home = [where("E60")[3], count(), !!chip("E60").settle];
setMap(fix("E60", { speed: 9 })); out.passing = [where("E60")[3], count()];
setMap(IN.map); out.arrived = [where("E60")[3], !!chip("E60").settle];
out.unsent = marks().map((m) => m[1]);
setMap(fix("E62", { quarters: true, speed: 0 })); out.sent = [where("E62")[3], marks()];
""", data)
    assert o["home"] == [True, "4", False] and o["passing"] == [False, "3"] and o["arrived"] == [True, False]
    assert o["unsent"] == ["E62"] and o["sent"] == [False, []]


@needs_node
def test_a_rig_we_see_is_never_in_a_mark_with_one_we_do_not(tmp_path):
    data = page_state(on_call=("E60", "E61", "E62", "E63"))
    data["map"]["markers"] = [({**m, "assumed": True} if m["unit"] == "E63" else m) for m in data["map"]["markers"]]
    o = run(tmp_path, PRE + r"""
zoomTo(16);
const seen = (units, at) => ({ ...IN.map, markers: IN.map.markers.map((m) => (units.includes(m.unit)
  ? { ...m, place: "position", at, speed: 0 } : m)) });
setMap(seen(["E60"], Date.now() / 1000)); out.one = [marks().map((m) => m[1]), where("E60")[3]];
setMap(seen(["E60", "E61"], Date.now() / 1000)); out.two = marks().map((m) => m[1]);
setMap(seen(["E60"], Date.now() / 1000 - 3600 * 0.05)); out.stale = [marks().map((m) => m[1]), chip("E60").el.className.includes("stale")];
L.marks.get([...L.marks.keys()][0]).el.fire("click");
out.list = L.pop.find("cm-st-row").map((r) => [r.dataset.unit, r.find("unsure").length]);
""", data)
    assert o["one"] == [["E61 +2"], False]
    assert sorted(o["two"]) == ["E60 · E61", "E62 · E63"]
    assert o["stale"] == [["E61 +2"], True]                                   # a stale one in no mark
    assert ["E63", 1] in o["list"] and ["E61", 0] in o["list"]


def test_the_hub_says_a_fix_is_in_quarters():
    station = {"name": "Sample Firehouse", "ll": [LON, LAT]}
    unit = {"name": "E60", "id": 1, "status": "AQ", "kind": "engine"}

    def quarters(role, north=0.0, **kw):
        m = mapview.place(unit, role, station, position={"lat": LAT + north, "lon": LON, "at": 100.0, **kw}, now=100.0, fire=True)
        assert m["place"] == "position"
        return m.get("quarters", False)

    assert quarters("free") and quarters("oos") and quarters("free", speed=1.0)
    assert not quarters("free", north=0.01) and not quarters("free", speed=9.0)       # out, or not in yet
    assert not quarters("dispatched") and not quarters("enroute") and not quarters("onscene")


@needs_node
def test_a_sent_rig_without_a_fix_is_a_code_until_its_estimate_leaves(tmp_path):
    data = page_state(dispatched=("E62",), quarters="onTap")
    o = run(tmp_path, PRE + r"""
zoomTo(16);
const hq = IN.firehouses.find((f) => f.name === IN.hq);
const t = Date.now() / 1000;
const move = (t0) => ({ ...IN.map, markers: IN.map.markers.map((m) => (m.unit === "E62" ? { ...m, line_to: [-73.66, 41.0085] } : m)),
  routes: [{ unit: "E62", incident_id: IN.map.markers.find((m) => m.unit === "E62").incident_id, kind: "call",
             coords: [hq.ll, [-73.66, 41.0085]], move: { t0, mps: 10, hold_m: 500, done_at: t0 + 120, ease_s: 0 } }] });
setMap(move(t + 60)); out.waiting = [marks().map((m) => m[1]), where("E62")[3]];
setMap(move(t - 20)); out.gone = [marks().map((m) => m[1]), where("E62")[3]];
""", data)
    assert o["waiting"] == [["E62"], True]
    assert o["gone"] == [[], False]


# ---- the way out of a firehouse: the hub works it out once, for the website and the app ------------------------------


HOUSE = {"id": "a", "name": "Sample Firehouse", "address": "3 Sample Street", "ll": at(2, 0.3)}


def streets():
    return Ways().add([at(i, 0) for i in range(5)], name="Sample Street").graph()


def test_way_out_is_to_the_egress_else_to_the_addresss_street_else_none():
    east = dict(HOUSE, egress={"lat": at(2, 0.3)[1], "lon": at(3, 0.3)[0], "street": "Sample Street"})
    assert way_out(east, streets()) == pytest.approx(90.0, abs=0.1) and way_out(east, None) == way_out(east, streets())
    assert way_out(HOUSE, streets()) == pytest.approx(180.0, abs=0.1)              # the street is south of it
    assert way_out(HOUSE, None) is None                                            # no road graph (yet)
    assert way_out(dict(HOUSE, address="3 Missing Road"), streets()) is None       # never another street's
    assert way_out(dict(HOUSE, address=""), streets()) is None
    assert way_out(dict(HOUSE, egress={"lat": HOUSE["ll"][1], "lon": HOUSE["ll"][0], "street": ""}), streets()) is None


def test_the_scene_the_state_and_the_app_give_the_same_way_out(tmp_path):
    from types import SimpleNamespace

    from sizeup.app import App

    cad = seed(tmp_path, calls=1)[0]
    real = cad.firehouses
    graph = Ways().add([[real[0]["ll"][0] - 0.01, real[0]["ll"][1] - 0.0005], [real[0]["ll"][0] + 0.01, real[0]["ll"][1] - 0.0005]],
                       name="Westchester Avenue").graph()
    assert "out" not in next(f for f in cad.state()["map"]["stations"] if f["id"] == "hq")
    cad.routes = SimpleNamespace(graph=lambda: graph)                                # the graph, loaded after the start
    ours = {f["name"]: f.get("out") for f in cad.firehouses_out()}
    assert ours[real[0]["name"]] == pytest.approx(180.0, abs=0.5)
    scene = App.scene(SimpleNamespace(cad=cad, cfg=SimpleNamespace(home=(LON, LAT, 13), station_id="t", station_name="Test")))
    assert {f["name"]: f.get("out") for f in scene["firehouses"]} == ours
    status, body, _ = read(cad, HOUSES)
    assert status == 200 and {f["name"]: f.get("out") for f in body["firehouses"]} == ours
    none = [f for f in body["firehouses"] if ours[f["name"]] is None]
    assert none and all("out" not in f for f in none)                              # left out, never a null


def test_a_firehouses_units_are_in_board_order_whatever_their_status(tmp_path):
    cad = seed(tmp_path, calls=1)[0]
    units = cad.store.units()
    names = {units[i]["name"] for i in (0, 1, 2)}
    cad.firehouses = [{"id": "a", "name": "Sample Firehouse", "address": "", "ll": [LON, LAT]}]
    cad.lists.station = lambda name: "Sample Firehouse" if name in names else ""
    order = [u["id"] for u in cad.store.units() if u["name"] in names]
    assert cad.mapobjects.homes()["Sample Firehouse"] == order
    cad.unit_status(order[0], {"status": "OS", **OP})
    assert cad.mapobjects.homes()["Sample Firehouse"] == order
    assert [u["id"] for u in cad.store.units() if u["name"] in names] == order


# ---- a stale fix, a mark at a call's pin, and "quarters" in the app's answers ---------------------------------------


@needs_node
def test_a_stale_fix_never_shares_a_mark_and_keeps_its_code_and_age(tmp_path):
    data = page_state(on_call=("E60", "E61", "E62", "E63"))
    o = run(tmp_path, PRE + r"""
const old = Date.now() / 1000 - 360;
const fixes = (units) => ({ ...IN.map, markers: IN.map.markers.map((m) => (units.includes(m.unit)
  ? { ...m, place: "position", at: old, speed: 0 } : m)) });
const seen = () => ["E60", "E61"].map((u) => [where(u)[3], chip(u).el.className.includes("stale"), chip(u).parts.n.textContent,
                                            chip(u).parts.age.textContent, chip(u).lbl.className.includes("lbl-none")]);
zoomTo(16);
setMap(fixes(["E60", "E61"])); out.two = [marks().map((m) => m[1]), seen(), ["E60", "E61"].map((u) => chip(u).lbl.style["--dy"] || "0px"),
                                        ["E60", "E61"].map((u) => chip(u).lblAt)];
zoomTo(9); out.far = [marks().map((m) => m[1]), seen().map((s) => s[0])];
""", data)
    marked, rigs, dy, at = o["two"]
    assert marked == ["E62 · E63"]                                              # the two estimated ones only
    assert [r[:3] for r in rigs] == [[False, True, "E60"], [False, True, "E61"]] and not any(r[4] for r in rigs)
    assert all(r[3] for r in rigs) and at[0] != at[1]                            # each its age, not on one another
    assert o["far"] == [["E62 · E63"], [False, False]]                           # full still where it lies on another


@needs_node
def test_a_mark_that_would_touch_the_pin_is_under_it_and_a_second_under_the_first(tmp_path):
    data = page_state(on_call=("E60", "E61", "E62", "E63"))
    o = run(tmp_path, PRE + r"""
zoomTo(16);
const live = { ...IN.map, markers: IN.map.markers.map((m) => (m.unit === "E60" || m.unit === "E61"
  ? { ...m, place: "position", at: Date.now() / 1000, speed: 0 } : m)) };
const pin = () => [...L.pins.values()][0].marker.getLngLat();
const at = (rec) => { const p = rm.map.project(rec.marker.getLngLat()), q = rm.map.project(pin()), o = rec.marker.off;
  return [Math.round(p.x + o[0] - q.x), Math.round(p.y + o[1] - q.y)]; };
setMap(live); out.two = [...L.marks.values()].map((r) => [r.words, ...at(r)]);
const away = { ...IN.map, markers: IN.map.markers.map((m) => ({ ...m, lon: m.lon + 0.002 })) };
setMap(away); out.away = [...L.marks.values()].map((r) => r.marker.off);
""", data)
    # the stand-in has no layout: the mark is LH + 4 = 19 px high; the dot's radius 8, 6 px under it, the next 4 px under that
    (_, x1, y1), (_, x2, y2) = o["two"]
    assert x1 == x2 == 0 and abs(y1 - (8 + 6 + 19 / 2)) <= 1 and abs(y2 - y1 - (19 + 4)) <= 1
    assert o["away"] == [[0, 0]]                                                 # anywhere else: on its place


def test_the_scene_and_both_answers_say_the_same_quarters(tmp_path):
    cad = seed(tmp_path, calls=1)[0]
    hq = cad.firehouses[0]
    units = {u["name"]: u["id"] for u in cad.store.units()}
    home, out, sent, quiet = "E61", "E62", "E63", "E64"             # (E60 and L31: on the seeded call)
    for name in (home, out, sent, quiet):
        cad.unit_station(units[name], {"station": hq["name"], **OP})
    inc = next(i["id"] for i in cad.state()["incidents"])
    cad.attach(inc, {"unit_ids": [units[sent]], "status": "OL", **OP})
    now = cad.clock()
    for name, north, speed in ((home, 0.0, 0.0), (out, 0.01, 0.0), (sent, 0.0, 0.0)):
        cad._feed_position({"unit": name, "lat": hq["ll"][1] + north, "lon": hq["ll"][0], "at": now, "speed": speed,
                            "source": "test"})
    scene = {m["unit"]: m.get("quarters") for m in cad.state()["map"]["markers"]}
    want = {home: True, out: False, sent: False, quiet: None}
    assert {n: scene[n] for n in want} == want
    status, body, _ = get(v1_of(cad, reads=True), "/api/v1/units", who="val")
    assert status == 200
    conforms(body, "GET", "/api/v1/units")
    assert {u["name"]: u.get("quarters") for u in body["items"] if u["name"] in want} == want
    assert all("quarters" not in u for u in body["items"] if u["name"] not in want)
    for path in ("/api/v1/snapshot", f"/api/v1/incidents/{inc}", "/api/v1/incidents"):
        status, body, _ = get(v1_of(cad, reads=True), path, who="val")
        assert status == 200, path
        calls = body.get("incidents", body.get("items", [body]))
        on = {u["name"]: u.get("quarters") for c in calls if c["id"] == str(inc) for u in c["units"]}
        assert on[sent] is False, path
        if path == "/api/v1/snapshot":
            assert {u["name"]: u.get("quarters") for u in body["units"] if u["name"] in want} == want
        conforms(body, "GET", path.replace(f"/incidents/{inc}", "/incidents/{id}"))


@needs_node
def test_a_rig_sent_in_an_open_row_faces_out_not_down_its_route_and_the_icon_follows_the_zoom(tmp_path):
    data = page_state(dispatched=("E62",), quarters="onTap")
    for f in data["map"]["stations"]:
        if f["name"] == data["hq"]:
            f["out"] = 180.0
    o = run(tmp_path, PRE + r"""
const hq = IN.firehouses.find((f) => f.name === IN.hq), t = Date.now() / 1000;
setMap({ ...IN.map, markers: IN.map.markers.map((m) => (m.unit === "E62" ? { ...m, line_to: [-73.66, 41.0085] } : m)),
  routes: [{ unit: "E62", incident_id: IN.map.markers.find((m) => m.unit === "E62").incident_id, kind: "call",
             coords: [hq.ll, [-73.66, 41.0085]], move: { t0: t + 60, mps: 10, hold_m: 500, done_at: t + 200, ease_s: 0 } }] });
zoomTo(16); L.openStation(IN.hq); L.draw(); L.tick(); out.rot = chip("E62").el.style["--rot"];
setMap({ ...IN.map, markers: IN.map.markers.map((m) => (m.station ? { ...m, place: "returning", lon: -73.66, lat: 41.0085 } : m)) });
const icon = () => house().geometry.coordinates;
const a = icon(); zoomTo(17); out.moved = [a, icon(), hq.ll];          // no rig in the row, the list open
""", data)
    assert o["rot"] == "180deg"
    a, b, ll = o["moved"]
    assert a != ll and b != ll and abs((b[1] - ll[1]) * 2 - (a[1] - ll[1])) < abs(a[1] - ll[1]) * 0.25
