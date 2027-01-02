"""No mark covers another, a drawn rig or the call's pin (#1752), measured on the page in a real browser.

An invented call with live, estimated and stale rigs all at its one point (no road graph: nothing spreads them), on the
console and the wall board, close in and far out. SIZEUP_SHOTS=<dir> keeps a picture of each."""

import itertools
import math
import os
import re
import threading
import time

import pytest

from sizeup.cad.api import CadApi
from sizeup.cad.mapview import POSITION_STALE_S
from sizeup.cad.routes import Routes
from sizeup.cad.service import Cad, Settings
from sizeup.web.server import WebServer

from tests.test_rig_routes import Ways, at

OP = {"operator": "Lt. Example"}
RIGS = ("E60", "E61", "E62", "E63", "E64")
MIXES = {                     # (live fix, stale fix): the rest are estimated
    "two-live-two-estimated-one-stale": (("E60", "E61"), ("E64",)),
    "one-live-four-estimated": (("E63",), ()),
    "four-live-one-estimated": (("E60", "E61", "E62", "E63"), ()),
    "one-live-one-stale-three-estimated": (("E62",), ("E60",)),
    "all-stale": ((), RIGS),
    "two-stale-two-live-one-estimated": (("E61", "E63"), ("E60", "E62")),
}
HOOK = """addEventListener("DOMContentLoaded", () => { if (!window.CadMap) return; const u = CadMap.RigMap.prototype.update;
            CadMap.RigMap.prototype.update = function (...a) { const c = this.map.getContainer(); if (c.offsetParent) window.testRig = this; return u.apply(this, a); }; }, { once: true });"""
MEASURE = r"""() => {
  const root = window.testRig.map.getContainer(), out = [];
  const box = (e) => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width && s.display !== "none" && s.visibility !== "hidden" ? [r.left, r.top, r.right, r.bottom] : null; };
  const add = (kind, e, who, text) => { const b = box(e); if (b) out.push({ kind, who, text, b }); };
  root.querySelectorAll(".cm-group").forEach((e, i) => add("mark", e, "m" + i, e.innerText.replace(/\s+/g, " ").trim()));
  root.querySelectorAll(".cm-rig:not(.folded)").forEach((e) => {
    const unit = e.dataset.remUnit;
    if (e.classList.contains("rig-dot")) return add("rig", e, unit, "");
    add("rig", e.querySelector(".cm-veh"), unit, "");
    add("label", e.querySelector(".lbl"), unit, e.querySelector(".lbl .n").textContent);
  });
  root.querySelectorAll(".inc-marker .dot, .cm-pin .dot, .cm-pin .lbl").forEach((e) => add("pin", e, "pin", ""));
  return out;
}"""


def overlaps(items):
    """Pairs with a mark or a code in them that overlap (more than a px each way); a code may touch its own vehicle."""
    bad = []
    for a, b in itertools.combinations(items, 2):
        if not {a["kind"], b["kind"]} & {"mark", "label"} or (a["who"] == b["who"] and {a["kind"], b["kind"]} == {"rig", "label"}):
            continue
        w = min(a["b"][2], b["b"][2]) - max(a["b"][0], b["b"][0])
        h = min(a["b"][3], b["b"][3]) - max(a["b"][1], b["b"][1])
        if w > 1 and h > 1:
            bad.append((a["kind"], a["who"], a["text"], b["kind"], b["who"], b["text"]))
    return bad


def readable(items):
    """How many rigs are named in a code or a mark, or counted in a mark's +n; and the codes written out."""
    n, codes = 0, set()
    for i in items:
        if i["kind"] == "label":
            n, codes = n + 1, codes | {i["text"]}
        elif i["kind"] == "mark":
            named = re.findall(r"\b(E\d\d)\b", i["text"])
            more = re.search(r"\+(\d+)", i["text"])
            n += 1 + int(more.group(1)) if more else len(named)
            codes |= set(named)
    return n, codes


def server(live, stale):
    c = Cad(Settings(), log=lambda m: None)
    c.auto.hand_dispatch = lambda: None
    pin = at(3.8, 0.22)
    iid = c.store.create_incident(type="STRU", address="12 Sample St", lat=pin[1], lon=pin[0])
    ids = {u["name"]: u["id"] for u in c.store.units()}
    c.dispatch(iid, {"unit_ids": [ids[n] for n in RIGS], **OP})
    for name in RIGS:
        c.unit_status(ids[name], {"status": "OL", **OP})
    for name in (*live, *stale):
        c._feed_position({"unit": name, "lat": pin[1], "lon": pin[0], "source": "test",
                          "speed": 12.0 if name in stale else 0.0,      # (its signal lost on the move: drawn standing)
                          "at": c.clock() - (POSITION_STALE_S + 200 if name in stale else 0)})
    scene = {"timezone": "America/New_York", "home": {"center": [pin[1], pin[0]], "zoom": 16.3},
             "glyphs": "https://tiles.openfreemap.org/fonts/{fontstack}/{range}.pbf"}
    ws = WebServer("127.0.0.1", 0, scene, lambda: {"time": 0}, lambda cid: None, cad=CadApi(c))
    threading.Thread(target=ws.serve_forever, daemon=True).start()
    return ws, iid, pin, f"http://127.0.0.1:{ws.httpd.server_address[1]}"


@pytest.fixture(scope="module")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api", reason="needs Playwright")
    pw = sync_api.sync_playwright().start()
    try:
        b = pw.chromium.launch(args=["--disable-audio-output"])
    except sync_api.Error as e:
        pw.stop()
        pytest.skip(f"no Chromium: {str(e).splitlines()[0]}")
    yield b
    b.close()
    pw.stop()


@pytest.mark.parametrize("path", ["/cad", "/monitor"])
@pytest.mark.parametrize("mix", list(MIXES))
def test_every_rig_at_one_spot_is_readable_and_nothing_covers_anything(browser, path, mix):
    live, stale = MIXES[mix]
    ws, iid, pin, base = server(live, stale)
    pg = browser.new_page(viewport={"width": 1300, "height": 850})
    try:
        pg.set_default_timeout(20000)
        pg.route(lambda url: not url.startswith(base), lambda r: r.abort())
        warnings = []
        pg.on("console", lambda m: warnings.append(m.text) if "xpected" in m.text else None)
        pg.add_init_script(HOOK)
        pg.goto(base + path)
        if path == "/cad":
            pg.fill("#operator", "JD")
        pg.wait_for_function("""() => typeof cad !== "undefined" && cad.state && cad.state.incidents.length""")
        if path == "/cad":
            pg.evaluate(f"() => selectIncident({iid})")
        pg.wait_for_function("() => window.testRig && testRig.layer.ready && testRig.layer.chips.size")
        pg.wait_for_timeout(500)

        def at_zoom(z):
            pg.evaluate("([c, z]) => { testRig.userMoved = true; testRig.map.jumpTo({ center: c, zoom: z }); }", [pin, z])
            pg.wait_for_timeout(900)
            return pg.evaluate(MEASURE)

        def check(items, z):
            n, codes = readable(items)
            assert n == len(RIGS), (z, items)
            assert {"E60", "E62", "E64"} & codes, z
            assert set(stale) <= {i["text"] for i in items if i["kind"] == "label"}, (z, items)
            assert not overlaps(items), (z, overlaps(items))

        for z in (17.0, 13.0, 9.0):
            items = at_zoom(z)
            if os.environ.get("SIZEUP_SHOTS") and mix == "two-live-two-estimated-one-stale":
                r = pg.evaluate("() => testRig.map.getContainer().getBoundingClientRect().toJSON()")
                p = pg.evaluate("(c) => testRig.map.project(c)", pin)
                pg.screenshot(path=os.path.join(os.environ["SIZEUP_SHOTS"], f"after-8-mixed-{path[1:]}-z{int(z)}.png"),
                              clip={"x": r["x"] + p["x"] - 200, "y": r["y"] + p["y"] - 130, "width": 400, "height": 300})
            check(items, z)
        # a reminder of a rig in a mark: its minutes shown there, and still nothing covered
        pg.evaluate("""() => { const now = Date.now() / 1000;
            cad.state.reminders = { snooze_min: 5, items: [{ key: "t1", kind: "onscene", unit: "E63", status: "OL", since: now - 600, due: now - 1 }] };
            Reminders.apply(true); }""")
        pg.wait_for_timeout(300)
        items = pg.evaluate(MEASURE)
        assert pg.evaluate("""() => [...testRig.map.getContainer().querySelectorAll('[data-rem-unit="E63"] .rem-chip')]
            .some((c) => /\\d+ min/.test(c.textContent) && c.offsetWidth > 0)"""), items
        assert not overlaps(items), overlaps(items)
        assert not warnings, warnings
    finally:
        pg.close()
        ws.shutdown()


# ---- every rig that is out is there to be seen: its vehicle really painted, or counted in a mark ------------------

OUT = {"E60": "live responding", "E61": "live on location", "E62": "estimated on location",
       "E63": "estimated on location", "E64": "stale", "E59": "returning"}
LEAST = (32, 12)                          # an engine is drawn at least this long and wide (px)
STILL = "*, *::before, *::after { animation: none !important; transition: none !important; }"
ONLY_VEHICLES = ".cm-rig .lbl, .cm-group { visibility: hidden !important; }"
NO_RIGS = ".cm-rig, .cm-group { visibility: hidden !important; }"
LOOK = r"""(units) => {
  const L = window.testRig.layer, map = window.testRig.map.getContainer().getBoundingClientRect(), out = {};
  const opacity = (e) => { let o = 1; for (; e; e = e.parentElement) o *= +getComputedStyle(e).opacity; return o; };
  for (const u of units) {
    const rec = L.chips.get(u);
    if (!rec) { out[u] = { gone: true }; continue; }
    const mark = [...L.marks.values()].find((m) => m.rigs.some((r) => r.unit === u));
    const dot = rec.el.classList.contains("rig-dot");
    const e = dot ? rec.el : rec.el.querySelector(".cm-veh");
    const r = e && e.getBoundingClientRect();
    const seen = !!r && r.width > 0 && getComputedStyle(e).visibility !== "hidden" && !rec.el.classList.contains("folded");
    const markSeen = !!mark && mark.el.getBoundingClientRect().width > 0 && getComputedStyle(mark.el).visibility !== "hidden";
    out[u] = { dot, seen, mark: markSeen, size: seen ? [e.offsetHeight, e.offsetWidth] : [0, 0], opacity: seen ? opacity(e) : 0,
               at: seen ? [r.left + r.width / 2, r.top + r.height / 2] : null,
               inside: seen && r.left >= map.left && r.top >= map.top && r.right <= map.right && r.bottom <= map.bottom };
  }
  return out;
}"""


def out_server():
    """A call on a drawn street with six rigs out, each its own way."""
    w = Ways()
    for name, pts in {"Sample Street": [at(i, 0) for i in range(-6, 14)], "Example Avenue": [at(4, j) for j in range(-3, 4)]}.items():
        w.add(pts, name=name)
    g = w.graph()
    clock = [time.time()]                  # held: the rig going home stays near the call, and nothing moves between shots
    c = Cad(Settings(), log=lambda m: None, clock=lambda: clock[0])
    c.auto.hand_dispatch = lambda: None
    c.firehouses = [{"id": "a", "name": "Sample Firehouse", "address": "3 Sample Street", "ll": at(-3, 0.3)}]
    c.routes = Routes(lambda: g, lambda: c.eta, lambda: [], lambda: c.firehouses, log=lambda m: None, spawn=lambda fn: fn())
    pin = at(3.5, 0.22)
    iid = c.store.create_incident(type="STRU", address="12 Sample St", lat=pin[1], lon=pin[0])
    ids = {u["name"]: u["id"] for u in c.store.units()}
    for name in OUT:
        c.unit_station(ids[name], {"station": "Sample Firehouse", **OP})
    c.dispatch(iid, {"unit_ids": [ids[n] for n in OUT], **OP})
    c.unit_status(ids["E60"], {"status": "RS", **OP})
    for name in ("E61", "E62", "E63", "E59"):
        c.unit_status(ids[name], {"status": "OL", **OP})
    c.unit_status(ids["E59"], {"status": "AQ", **OP})                       # released: on its way home
    clock[0] += 3
    for name, (i, j), old in (("E60", (3.05, -0.3), 0), ("E61", (4.05, 0.55), 0), ("E64", (3.0, 0.6), POSITION_STALE_S + 200)):
        c._feed_position({"unit": name, "lat": at(i, j)[1], "lon": at(i, j)[0], "speed": 0.0, "source": "test",
                          "at": c.clock() - old})
    scene = {"timezone": "America/New_York", "home": {"center": [pin[1], pin[0]], "zoom": 16.3}, "firehouses": c.firehouses,
             "glyphs": "https://tiles.openfreemap.org/fonts/{fontstack}/{range}.pbf"}
    ws = WebServer("127.0.0.1", 0, scene, lambda: {"time": 0}, lambda cid: None, cad=CadApi(c))
    threading.Thread(target=ws.serve_forever, daemon=True).start()
    return ws, iid, pin, clock[0], f"http://127.0.0.1:{ws.httpd.server_address[1]}"


def unseen(pg, zoom, detail):
    """What is wrong with the rigs that are out, at this view: [] when each is a painted vehicle (a dot where dots are
    meant) or counted in a mark."""
    rigs, bad = pg.evaluate(LOOK, list(OUT)), []
    drawn = {}
    for u, r in rigs.items():
        dots = u == "E59" and zoom < detail                                 # idle, zoomed out: a dot
        if r.get("gone"):
            bad.append((u, "no marker"))
        elif r["mark"] and not r["seen"]:
            continue
        elif not r["seen"]:
            bad.append((u, "neither a vehicle nor in a mark"))
        elif r["dot"] != dots:
            bad.append((u, "a dot" if r["dot"] else "not a dot"))
        elif not r["dot"] and (r["size"][0] < LEAST[0] - 1 or r["size"][1] < LEAST[1] - 1):
            bad.append((u, f"too small {r['size']}"))
        elif r["opacity"] < 0.3 or not r["inside"]:
            bad.append((u, f"opacity {r['opacity']:.2f}, inside {r['inside']}"))
        else:
            drawn[u] = r["at"]

    def pixels(css):
        style = pg.add_style_tag(content=css)
        shots = {u: pg.screenshot(clip={"x": x - 2, "y": y - 2, "width": 4, "height": 4}) for u, (x, y) in drawn.items()}
        style.evaluate("(s) => s.remove()")
        return shots

    with_rigs, without = pixels(ONLY_VEHICLES), pixels(NO_RIGS)
    return bad + [(u, "nothing painted there") for u in drawn if with_rigs[u] == without[u]]


@pytest.mark.parametrize("path, detail", [("/cad", 15), ("/monitor", 16)])
def test_every_rig_that_is_out_is_painted_or_counted_in_a_mark(browser, path, detail):
    ws, iid, pin, now, base = out_server()
    pg = browser.new_page(viewport={"width": 1300, "height": 850})
    try:
        pg.set_default_timeout(20000)
        pg.route(lambda url: not url.startswith(base), lambda r: r.abort())
        pg.add_init_script(HOOK)
        pg.goto(base + path)
        if path == "/cad":
            pg.fill("#operator", "JD")
        pg.wait_for_function("""() => typeof cad !== "undefined" && cad.state && cad.state.incidents.length""")
        if path == "/cad":
            pg.evaluate(f"() => selectIncident({iid})")
        pg.wait_for_function("(n) => window.testRig && testRig.layer.ready && testRig.layer.chips.size >= n", arg=len(OUT))
        pg.add_style_tag(content=STILL)
        pg.evaluate("(t) => { Date.now = () => t * 1000; }", now)

        def view(zoom):
            pg.evaluate("([c, z]) => { testRig.userMoved = true; testRig.map.jumpTo({ center: c, zoom: z }); testRig.layer.draw(); }",
                        [pin, zoom])
            pg.wait_for_timeout(1800)                                       # glides done, the codes placed
            return unseen(pg, zoom, detail)

        for zoom in (18, 17, 16, 15, 14):
            bad = view(zoom)
            if os.environ.get("SIZEUP_SHOTS"):
                pg.screenshot(path=os.path.join(os.environ["SIZEUP_SHOTS"], f"out-{path[1:]}-z{zoom}.png"))
            assert not bad, (zoom, bad)
        # the check itself: it fails when the vehicles are hidden, faded out, or drawn with nothing in them
        assert not view(18)
        assert not [u for u, r in pg.evaluate(LOOK, list(OUT)).items() if r["mark"]]       # close in: six vehicles
        for css in (".cm-veh { display: none !important; }", ".cm-veh { visibility: hidden !important; }",
                    ".cm-veh { opacity: 0 !important; }", ".cm-veh svg { display: none !important; }"):
            style = pg.add_style_tag(content=css)
            bad = unseen(pg, 18, detail)
            style.evaluate("(s) => s.remove()")
            assert {u for u, _ in bad} == set(OUT), (css, bad)
    finally:
        pg.close()
        ws.shutdown()


# ---- a mark stays with what it belongs to -------------------------------------------------------------------------

PLACED = r"""(pin) => {
  const L = testRig.layer, map = testRig.map, box = map.getContainer().getBoundingClientRect();
  const rel = (e) => { const r = e.getBoundingClientRect(); return [r.left - box.left, r.top - box.top, r.right - box.left, r.bottom - box.top]; };
  const p = map.project(pin);
  return { pin: [p.x, p.y], words: [...map.getContainer().querySelectorAll(".inc-marker .lbl, .cm-pin .lbl")]
             .filter((e) => getComputedStyle(e).visibility !== "hidden").map(rel),
           marks: [...L.marks].map(([key, m]) => { const at = map.project(m.marker.getLngLat());
             return { key, box: rel(m.el), at: [at.x, at.y], text: m.el.innerText.replace(/\s+/g, " ").trim(),
                      line: !!m.el.querySelector(".tether") }; }) };
}"""


def page_at(browser, base, path, iid):
    pg = browser.new_page(viewport={"width": 1300, "height": 850})
    pg.set_default_timeout(20000)
    pg.route(lambda url: not url.startswith(base), lambda r: r.abort())
    pg.add_init_script(HOOK)
    pg.goto(base + path)
    if path == "/cad":
        pg.fill("#operator", "JD")
    pg.wait_for_function("""() => typeof cad !== "undefined" && cad.state && cad.state.incidents.length""")
    if path == "/cad":
        pg.evaluate(f"() => selectIncident({iid})")
    pg.wait_for_function("() => window.testRig && testRig.layer.ready && testRig.layer.chips.size")
    pg.add_style_tag(content=STILL)
    return pg


def jump(pg, center, zoom):
    pg.evaluate("([c, z]) => { testRig.userMoved = true; testRig.map.jumpTo({ center: c, zoom: z }); testRig.layer.draw(); }",
                [center, zoom])
    pg.wait_for_timeout(900)


def serve(c, center):
    scene = {"timezone": "America/New_York", "home": {"center": [center[1], center[0]], "zoom": 14}, "firehouses": c.firehouses,
             "glyphs": "https://tiles.openfreemap.org/fonts/{fontstack}/{range}.pbf"}
    ws = WebServer("127.0.0.1", 0, scene, lambda: {"time": 0}, lambda cid: None, cad=CadApi(c))
    threading.Thread(target=ws.serve_forever, daemon=True).start()
    return ws, f"http://127.0.0.1:{ws.httpd.server_address[1]}"


def sent_from(house, pin, names=("E60", "E61")):
    c = Cad(Settings(), log=lambda m: None)
    c.auto.hand_dispatch = lambda: None
    c.firehouses = [{"id": "a", "name": "Sample Firehouse", "address": "3 Sample Street", "ll": house}]
    iid = c.store.create_incident(type="STRU", address="12 Sample St", lat=pin[1], lon=pin[0])
    ids = {u["name"]: u["id"] for u in c.store.units()}
    for name in names:
        c.unit_station(ids[name], {"station": "Sample Firehouse", **OP})
    c.dispatch(iid, {"unit_ids": [ids[n] for n in names], **OP})
    return c, iid


@pytest.mark.parametrize("path", ["/cad", "/monitor"])
@pytest.mark.parametrize("west_m", [150, 400])
def test_a_firehouses_mark_stays_with_its_firehouse_beside_a_near_call(browser, path, west_m):
    house = at(3.8, 0.22)
    pin = [house[0] - west_m / 84_000, house[1]]
    c, iid = sent_from(house, pin)
    ws, base = serve(c, house)
    pg = page_at(browser, base, path, iid)
    try:
        for zoom in (12, 12.5, 13, 13.5, 14):
            jump(pg, house, zoom)
            got = pg.evaluate(PLACED, pin)
            m, = got["marks"]
            assert m["key"].startswith("station:")
            (x0, y0, x1, y1), (hx, hy), (px, py) = m["box"], m["at"], got["pin"]
            assert math.hypot(max(x0 - hx, 0, hx - x1), max(y0 - hy, 0, hy - y1)) <= 41, (zoom, m)    # with its firehouse
            assert x1 <= hx - 17 and y1 >= hy - 13, (zoom, m, (hx, hy))             # left of the icon, or lower: never above it
            assert math.hypot(max(x0 - px, 0, px - x1), max(y0 - py, 0, py - y1)) >= 7, (zoom, m, got["pin"])   # the dot clear
            assert not any(w[0] < x1 - 1 and x0 + 1 < w[2] and w[1] < y1 - 1 and y0 + 1 < w[3] for w in got["words"]), zoom
    finally:
        pg.close()
        ws.shutdown()


@pytest.mark.parametrize("due", [("E63",), ("E60", "E62")])
def test_a_reminders_minutes_stand_behind_their_own_rigs_code(browser, due):
    pin = at(3.8, 0.22)
    c, iid = sent_from(at(1.0, 0.22), pin, ("E60", "E61", "E62", "E63"))
    for name in ("E60", "E61", "E62", "E63"):
        c.unit_status(next(u["id"] for u in c.store.units() if u["name"] == name), {"status": "OL", **OP})
    ws, base = serve(c, pin)
    pg = page_at(browser, base, "/cad", iid)
    try:
        jump(pg, pin, 16)
        assert pg.evaluate(PLACED, pin)["marks"][0]["text"] == "E60 +3"
        pg.evaluate("""(due) => { const now = Date.now() / 1000;
            cad.state.reminders = { snooze_min: 5, items: due.map((u, i) => ({ key: u, kind: "onscene", unit: u, status: "OL",
                                                                           since: now - 60 * (6 + i) - 5, due: now - 1 })) };
            Reminders.apply(true); }""", list(due))
        pg.wait_for_timeout(300)
        text = pg.evaluate(PLACED, pin)["marks"][0]["text"]
        want = {("E63",): "E60 +3 · E63 6 min", ("E60", "E62"): "E60 6 min +3 · E62 7 min"}[due]
        assert text.replace(" ", "") == want.replace(" ", ""), text              # the order as painted (spaces: below)
        gaps = pg.evaluate("""() => [...testRig.map.getContainer().querySelectorAll(".cm-group .rem-chip")].map((chip) => {
            const r = document.createRange(), code = chip.parentElement; r.setStart(code, 0); r.setEndBefore(chip);
            return chip.getBoundingClientRect().left - r.getBoundingClientRect().right; })""")
        assert len(gaps) == len(due) and all(g >= 4 for g in gaps), gaps          # apart enough not to read as one word
    finally:
        pg.close()
        ws.shutdown()


def test_a_mark_set_far_gets_a_line_and_a_moving_rig_pushes_none(browser):
    pin = at(3.8, 0.22)
    c, iid = sent_from(at(1.0, 0.22), pin, ("E60", "E61", "E62", "E63", "E64"))
    ids = {u["name"]: u["id"] for u in c.store.units()}
    for name in ("E60", "E61", "E62", "E63"):
        c.unit_status(ids[name], {"status": "OL", **OP})
    for name, speed, dj in (("E60", 0.0, 0.0), ("E61", 0.0, 0.0), ("E64", 12.0, -0.12)):       # E64 passing by, south
        c._feed_position({"unit": name, "lat": at(3.8, 0.22 + dj)[1], "lon": pin[0], "speed": speed, "source": "test", "at": c.clock()})
    ws, base = serve(c, pin)
    pg = page_at(browser, base, "/cad", iid)
    try:
        jump(pg, pin, 16)
        marks = pg.evaluate(PLACED, pin)["marks"]
        assert len(marks) == 2
        for m in marks:                                                 # farther than TETHER_PX from its place: a line
            far = math.dist([(m["box"][0] + m["box"][2]) / 2, (m["box"][1] + m["box"][3]) / 2], m["at"])
            assert m["line"] == (far > 24), (far, m)
        assert any(m["line"] for m in marks)
        under = pg.add_style_tag(content=".cm-rig { visibility: hidden !important; }")     # the rig driving by is over them
        # a line passes under the marks between: at each mark's middle, that mark is what is seen
        assert pg.evaluate("""() => [...testRig.map.getContainer().querySelectorAll(".cm-group")].every((e) => {
            const r = e.getBoundingClientRect(); e.querySelectorAll(".tether").forEach((t) => (t.style.pointerEvents = "auto"));
            return document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2).closest(".cm-group") === e
                && !document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2).classList.contains("tether"); })""")
        under.evaluate("(s) => s.remove()")
        before = [m["box"] for m in marks]
        pg.evaluate("""() => { const L = testRig.layer, rec = L.chips.get("E64"), m = [...L.marks.values()][0];
            rec.marker.setLngLat(m.marker.getLngLat()); rec.marker.setOffset(m.off); L.placeLabels(); }""")   # right on a mark
        assert [m["box"] for m in pg.evaluate(PLACED, pin)["marks"]] == before
    finally:
        pg.close()
        ws.shutdown()
