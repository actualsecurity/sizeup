"""The console's "Edit buildings" (#1181: static/bldg-edit.js, bldg-geom.js): the geometry and words in node, then the
page in a real browser against the hub's own API. Invented buildings on Example Ave (tests/test_preplan.py's).
SIZEUP_SHOTS=<dir> keeps the screenshots."""

import json
import math
import os
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

from sizeup.cad.api import CadApi
from sizeup.web.server import WebServer

from tests.test_address_history import fake_geocode
from tests.test_cad import make_cad
from tests.test_preplan import LON, fake_gis, lat_of, square

STATIC = Path(__file__).resolve().parent.parent / "sizeup" / "web" / "static"
NODE = shutil.which("node") or ("/opt/homebrew/bin/node" if os.path.exists("/opt/homebrew/bin/node") else None)


def geom(js: str):
    r = subprocess.run([NODE, "-e", f"const G = require({json.dumps(str(STATIC / 'bldg-geom.js'))});\n{js}"],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


BOX = {"type": "Polygon", "coordinates": [[[0, 0], [10, 0], [10, 4], [0, 4], [0, 0]]]}


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_a_line_across_cuts_an_outline_in_two():
    out = geom(f"""const b = {json.dumps(BOX)};
      console.log(JSON.stringify([G.splitByLine(b, [[4, -1], [4, 5]]), G.splitByLine(b, [[3, -1], [3, 2], [7, 2], [7, 5]]),
        G.splitByLine(b, [[-1, 2], [11, 2]]), G.splitByLine(b, [[5, -1], [5, 2]]), G.splitByLine(b, [[20, 0], [20, 9]])]))""")
    area = lambda g: abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(g["coordinates"][0], g["coordinates"][0][1:]))) / 2
    for cut, want in ((out[0], [16, 24]), (out[1], [20, 20]), (out[2], [20, 20])):      # straight, bent, the other way
        assert sorted(area(p) for p in cut["parts"]) == want, cut
    assert "across" in out[3]["error"] and "across" in out[4]["error"]                  # ends inside; misses


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_courtyards_and_two_polygons_go_with_their_half():
    holed = {"type": "Polygon", "coordinates": [BOX["coordinates"][0], [[1, 1], [2, 1], [2, 2], [1, 2], [1, 1]]]}
    two = {"type": "MultiPolygon", "coordinates": [BOX["coordinates"], [[[20, 0], [22, 0], [22, 2], [20, 2], [20, 0]]]]}
    out = geom(f"""const h = {json.dumps(holed)}, m = {json.dumps(two)};
      console.log(JSON.stringify([G.splitByLine(h, [[5, -1], [5, 5]]), G.splitByLine(h, [[1.5, -1], [1.5, 5]]),
        G.splitByLine(m, [[5, -1], [5, 5]])]))""")
    assert sorted(len(p["coordinates"]) for p in out[0]["parts"]) == [1, 2]             # the courtyard stays in its half
    assert "courtyard" in out[1]["error"]
    assert sorted(p["type"] for p in out[2]["parts"]) == ["MultiPolygon", "Polygon"]


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_the_preview_in_a_few_words():
    preview = {"moves": [{"kind": "points"}] * 3 + [{"kind": "documents"}] * 2,
               "follows": {"points": 0, "documents": 0, "notes": 1, "calls": 4}}
    out = geom(f"console.log(JSON.stringify([G.moveWords({json.dumps(preview)}), G.moveWords({{moves: []}})]))")
    assert out == [[["Move", "3 points · 2 documents"], ["At its addresses", "1 note · 4 calls"]], [["Move", "none"]]]


# ---- the page -------------------------------------------------------------------------------------------------------

def wide(n):
    """A footprint big enough to click and to cut."""
    return square(lat_of(n), LON, 0.000038, 0.00009)


class Site:
    def __init__(self, tmp_path):
        self.cad = make_cad(tmp_path, geocoder=fake_geocode)
        more = [{"type": "Feature", "id": 7000 + n, "properties": {"ACTUAL_HEIGHT": 30}, "geometry": wide(n)}
                for n in (100, 102, 104, 106)]
        self.cad.gis = fake_gis(numbers=(), more_buildings=more,
                                more_lots=fake_gis(numbers=(100, 102, 104, 106)).data["parcels"])
        scene = {"timezone": "America/New_York", "home": {"center": [LON, lat_of(103)], "zoom": 18.6},
                 "glyphs": "https://tiles.openfreemap.org/fonts/{fontstack}/{range}.pbf"}                # no tiles
        self.ws = WebServer("127.0.0.1", 0, scene, self.state, lambda cid: None, cad=CadApi(self.cad), gis=self.cad.gis)
        threading.Thread(target=self.ws.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.ws.httpd.server_address[1]}"

    def state(self):
        return {"time": 0}

    def act(self, op, **body):
        return self.cad.own_buildings.act(op, {"operator": "Lt. Example", **body})

    def ours(self, state="live"):
        return self.cad.own_buildings.listing(state)["buildings"]


@pytest.fixture
def site(tmp_path):
    s = Site(tmp_path)
    yield s
    s.ws.shutdown()


@pytest.fixture(scope="module")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api", reason="needs Playwright")
    with sync_api.sync_playwright() as pw:
        try:
            b = pw.chromium.launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no Chromium for Playwright: {str(e).splitlines()[0]}")
        yield b
        b.close()


def shot(pg, name):
    if os.environ.get("SIZEUP_SHOTS"):
        pg.wait_for_timeout(500)
        pg.screenshot(path=os.path.join(os.environ["SIZEUP_SHOTS"], f"{name}.png"))


def open_page(browser, site, width=1400, height=900, who=None, **ctx_args):
    ctx = browser.new_context(viewport={"width": width, "height": height}, color_scheme="dark", **ctx_args)
    pg = ctx.new_page()
    pg.set_default_timeout(15000)
    pg.route(lambda url: not url.startswith(site.url), lambda route: route.abort())
    if who:
        pg.route("**/api/cad/whoami", lambda r: r.fulfill(json=who))
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.goto(site.url + "/cad")
    pg.fill("#operator", "Lt. Example") if not who else None
    pg.wait_for_function("typeof cad !== 'undefined' && cad.state && cad.state.incidents")
    return pg


def layers(pg):
    pg.click("#ov-map .cm-ctrls button[title='Map layers']")
    pg.wait_for_selector("#ov-map .ml-panel:visible")


def enter(pg):
    layers(pg)
    pg.click("text=Edit buildings")
    pg.wait_for_function("BldgEdit.state.ready && BldgEdit.state.map.getSource('be-bldg')._data && BldgEdit.state.box")
    pg.wait_for_timeout(300)


def px(pg, ll):
    """A [lon, lat] on the editor's map, in the page."""
    return pg.evaluate("""(ll) => { const m = BldgEdit.state.map, p = m.project(ll), r = m.getCanvas().getBoundingClientRect();
        return [r.left + p.x, r.top + p.y]; }""", ll)


def tap(pg, ll, touch=False):
    x, y = px(pg, ll)
    (pg.touchscreen.tap if touch else pg.mouse.click)(x, y)


def mid(n, dlon=0.0, dlat=0.0):
    return [LON + dlon, lat_of(n) + dlat]


def side(pg):
    return pg.inner_text("#be-side")


def press(pg, name):
    root = pg.locator("#be-root")
    root.get_by_role("button", name=name, exact=True).or_(root.get_by_role("tab", name=name, exact=True)).click()


def pick(pg, ll, expect):
    tap(pg, ll)
    pg.wait_for_function("(t) => document.querySelector('#be-side').innerText.includes(t)", arg=expect)


def saved(pg):
    pg.wait_for_selector("#be-side .be-done")
    return pg.inner_text("#be-side .be-done")


def test_only_an_app_admin_sees_anything(browser, site):
    who = {"source": "access", "enforced": True, "email": "val@example.org", "name": "Val", "callsign": "",
           "role": "dispatcher", "may": "dispatcher", "active": True, "admins": []}
    pg = open_page(browser, site, who=who)
    layers(pg)
    assert pg.locator("text=Edit buildings").count() == 0 and pg.locator("#be-root, #be-bar").count() == 0
    assert pg.errors == []
    pg.context.close()


def test_outline_review_save_undo(browser, site):
    pg = open_page(browser, site)
    layers(pg)
    shot(pg, "00-layers-entry")
    pg.click("#ov-map .cm-ctrls button[title='Map layers']")
    enter(pg)
    shot(pg, "01-edit-mode")
    pick(pg, mid(100), "100 Example Ave")
    shot(pg, "02-county-building")
    pg.fill("[data-key='f-name']", "Sample Hall")
    pg.fill("[data-key='f-height_ft']", "44")
    press(pg, "Outline")
    pg.wait_for_selector(".be-corner")
    assert pg.locator(".be-corner").count() == 4
    tap(pg, mid(100, dlat=0.000038))                                    # an edge: a fifth corner
    pg.wait_for_function("document.querySelectorAll('.be-corner').length === 5")
    x, y = px(pg, mid(100, dlat=0.000038))
    pg.mouse.move(x, y)                                                 # drag it out
    pg.mouse.down()
    pg.mouse.move(x, y - 25, steps=6)
    pg.mouse.up()
    assert pg.evaluate("Math.max(...BldgEdit.state.work.geom.coordinates[0].map((p) => p[1]))") > lat_of(100) + 0.000045
    shot(pg, "03-outline")
    press(pg, "Undo step")
    pg.keyboard.press("Control+z")
    pg.wait_for_function("document.querySelectorAll('.be-corner').length === 4")
    tap(pg, mid(100, dlat=0.000038))
    pg.wait_for_function("document.querySelectorAll('.be-corner').length === 5")
    press(pg, "Delete corner")
    pg.wait_for_function("document.querySelectorAll('.be-corner').length === 4")
    press(pg, "Done")
    press(pg, "Review")
    pg.wait_for_selector("#be-side .be-moves")
    assert "Move" in side(pg) and "Sample Hall" in side(pg) and "44 ft" in side(pg)
    assert site.ours() == []                                            # a preview writes nothing
    shot(pg, "04-preview")
    press(pg, "Save")
    assert "Saved" in saved(pg)
    (b,) = site.ours()
    assert (b["name"], b["height_ft"]) == ("Sample Hall", 44)
    shot(pg, "05-saved")
    press(pg, "Undo")
    pg.wait_for_function("document.querySelector('#be-side .be-done')?.innerText.includes('Undone')")
    assert site.ours() == []
    press(pg, "History")
    pg.wait_for_selector("#be-side .be-row")
    assert "Undo · " in side(pg) and "Edit · " in side(pg)
    shot(pg, "06-history")
    assert pg.errors == []
    pg.context.close()


def test_merge_then_split_it_again(browser, site):
    pg = open_page(browser, site)
    enter(pg)
    pick(pg, mid(100), "100 Example Ave")
    press(pg, "Merge")
    pick(pg, mid(102), "102 Example Ave")
    assert "Merge 2" in pg.inner_text("#be-tools")
    shot(pg, "07-merge-pick")
    press(pg, "Review")
    pg.wait_for_selector("#be-side .be-moves")
    assert "100 Example Ave" in side(pg) and "102 Example Ave" in side(pg)
    pg.uncheck("[data-key^='ma-102']")                                   # off the list: it still leads here
    pg.wait_for_function("!document.querySelector('#be-side .be-facts').innerText.includes('102')")
    pg.check("[data-key^='ma-102']")
    pg.wait_for_function("document.querySelector('#be-side .be-facts').innerText.includes('102')")
    shot(pg, "08-merge-preview")
    press(pg, "Save")
    saved(pg)
    (merged,) = site.ours()
    assert len(merged["addresses"]) == 2 and merged["geometry"]["type"] == "MultiPolygon"

    press(pg, "Split")
    press(pg, "Parts")
    for n in (100, 102):
        for ll in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
            tap(pg, mid(n, ll[0] * 0.00009, ll[1] * 0.000038))
        press(pg, "Add part")
    press(pg, "Review")
    pg.wait_for_selector("#be-side .be-moves")
    shot(pg, "09-split-preview")
    press(pg, "Save")
    saved(pg)
    assert sorted(b["addresses"][0][:3] for b in site.ours()) == ["100", "102"]
    assert pg.errors == []
    pg.context.close()


def test_a_line_split_asks_which_part_has_each_address(browser, site):
    site.act("edit", ref="buildings/7104", addresses=["104 Example Ave", "108 Example Ave", "110 Example Ave"])
    pg = open_page(browser, site)
    enter(pg)
    pick(pg, mid(104), "104 Example Ave")
    press(pg, "Split")
    tap(pg, mid(104, 0.00002, 0.00006))
    tap(pg, mid(104, 0.00002, -0.00006))
    shot(pg, "10-split-line")
    press(pg, "Cut")
    assert pg.locator(".be-num").all_inner_texts() == ["1", "2"]
    press(pg, "Undo step")                                              # the cut taken back, the line still there
    pg.wait_for_selector(".be-num", state="detached")
    press(pg, "Cut")
    press(pg, "Review")
    pg.wait_for_selector("#be-side [data-key^='as-']")
    keys = pg.eval_on_selector_all("#be-side [data-key^='as-']", "(els) => els.map((e) => e.dataset.key)")
    assert pg.is_disabled("#be-review")
    for i, k in enumerate(keys):
        pg.select_option(f"#be-side [data-key='{k}']", str(min(i, 1)))
    shot(pg, "11-split-assign")
    press(pg, "Review")
    pg.wait_for_selector("#be-side .be-moves")
    press(pg, "Save")
    saved(pg)
    got = [a for b in site.ours() for a in b["addresses"]]
    assert len(site.ours()) == 2
    assert {a.split(",")[0] for a in got} == {"104 Example Ave", "108 Example Ave", "110 Example Ave"}
    assert pg.errors == []
    pg.context.close()


def test_add_retire_restore_and_the_unmapped(browser, site):
    site.act("add", lat=lat_of(103), lon=LON + 0.0003, name="Sample Annex")
    pg = open_page(browser, site)
    enter(pg)
    press(pg, "Not on map 1")
    pg.wait_for_selector("#be-side .be-row")
    shot(pg, "12-not-on-map")
    pg.click("#be-side .be-pick")
    pg.wait_for_function("document.querySelector('#be-side').innerText.includes('Draw outline')")

    press(pg, "Building")
    pg.evaluate("BldgEdit.state.map.jumpTo({ center: [%s, %s] })" % (LON, lat_of(103)))
    pick(pg, mid(103), "No building here")
    press(pg, "Add building")
    for dlon, dlat in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
        tap(pg, mid(103, dlon * 0.00005, dlat * 0.00002))
    tap(pg, mid(103, -0.00005, -0.00002))                                # the first corner again: closed
    pg.wait_for_function("document.querySelectorAll('.be-corner').length === 4")
    pg.fill("[data-key='f-name']", "Sample Shed")
    press(pg, "Review")
    pg.wait_for_selector("#be-side .be-moves")
    press(pg, "Save")
    saved(pg)
    assert [b["name"] for b in site.ours()] == ["Sample Shed"]
    press(pg, "Retire")
    pg.wait_for_selector("#be-side .be-moves")
    shot(pg, "13-retire-preview")
    press(pg, "Save")
    saved(pg)
    press(pg, "Retired")
    pg.wait_for_selector("#be-side .be-row")
    pg.click("#be-side .be-pick")
    press(pg, "Restore")
    pg.wait_for_selector("#be-side .be-moves")
    press(pg, "Save")
    saved(pg)
    assert [b["name"] for b in site.ours()] == ["Sample Shed"]
    assert pg.errors == []
    pg.context.close()


def test_a_conflict_says_who_and_keeps_what_was_done(browser, site):
    out = site.act("edit", ref="buildings/7100", name="Sample Hall")
    bid = out["buildings"][0]["id"]
    pg = open_page(browser, site)
    enter(pg)
    pick(pg, mid(100), "Sample Hall")
    pg.fill("[data-key='f-floors']", "3")
    site.act("edit", id=bid, version=1, name="Example Hall", operator="Capt. Sample")
    press(pg, "Review")
    pg.wait_for_selector("#be-side .be-conflict")
    assert "Changed by Capt. Sample" in side(pg) and pg.input_value("[data-key='f-name']") == "Example Hall"
    shot(pg, "14-conflict")
    press(pg, "Put mine back")
    assert (pg.input_value("[data-key='f-floors']"), pg.input_value("[data-key='f-name']")) == ("3", "Example Hall")
    press(pg, "Review")
    pg.wait_for_selector("#be-side .be-moves")
    press(pg, "Save")
    saved(pg)
    (b,) = site.ours()
    assert (b["floors"], b["name"]) == (3, "Example Hall")
    assert pg.errors == []
    pg.context.close()


def county_redraws(site, geometry, height=55, gone=None):
    """The county's outline of number 100 changes under ours."""
    g = site.cad.gis
    g.data["buildings"][0] = {**g.data["buildings"][0], "properties": {"ACTUAL_HEIGHT": height}, "geometry": geometry}
    pts = geometry["coordinates"][0]
    g._boxes["buildings"][0] = [min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)]
    if gone is not None:                                                    # the neighbour, fused into it
        del g.data["buildings"][gone], g._boxes["buildings"][gone]
    g.status["buildings"]["at"] = 2.0
    g._changed("buildings")
    site.cad.own_buildings.settle()


def county_changed(browser, site):
    pg = open_page(browser, site)
    enter(pg)
    press(pg, "County changed 1")
    pg.wait_for_selector("#be-side .be-row")
    pg.click("#be-side .be-pick")
    pg.wait_for_selector("#be-side .be-decision")
    return pg


def test_the_county_changed_under_ours(browser, site):
    site.act("edit", ref="buildings/7100", name="Sample Hall")
    county_redraws(site, square(lat_of(100), LON, 0.000038, 0.00005))       # drawn anew, inside ours
    pg = county_changed(browser, site)
    assert pg.locator(".be-hides").count() == 0
    press(pg, "Keep ours")
    pg.wait_for_selector("#be-side .be-moves")
    press(pg, "Save")
    saved(pg)
    assert site.ours("decision") == []
    assert pg.errors == []
    pg.context.close()


def test_keep_ours_is_refused_where_the_county_reaches_beyond(browser, site):
    site.act("edit", ref="buildings/7100", name="Sample Hall")
    half = (lat_of(102) - lat_of(100)) / 2
    county_redraws(site, square(lat_of(100) + half, LON, half + 0.000038, 0.00009), gone=1)     # fused with 102
    lost = site.ours("decision")[0]["decision"]["disappear"]
    assert any(a.startswith("102 Example Ave") for a in lost)
    pg = county_changed(browser, site)
    assert all(a in pg.inner_text(".be-hides") for a in lost)               # said before the click
    assert pg.locator("#be-side .be-refused").count() == 0
    press(pg, "Keep ours")
    pg.wait_for_selector("#be-side .be-refused")
    assert pg.locator("#be-side .error, #be-side .be-moves").count() == 0
    shot(pg, "15-county-changed")
    pg.click("#be-side [data-key='instead-merge']")
    tap(pg, mid(101))                                                       # the county's, beyond ours
    pg.wait_for_function("document.querySelector('#be-tools').innerText.includes('Merge 2')")
    press(pg, "Review")
    pg.wait_for_selector("#be-side .be-moves")
    press(pg, "Save")
    saved(pg)
    assert len(site.ours()) == 1
    # the server still lists a decision (the outline it was made from is gone), now one that "Keep ours" takes
    assert [b["decision"]["disappear"] for b in site.ours("decision")] == [[]]
    press(pg, "Keep ours")
    pg.wait_for_selector("#be-side .be-moves")
    press(pg, "Save")
    saved(pg)
    assert site.ours("decision") == [] and len(site.ours()) == 1
    assert pg.errors == []
    pg.context.close()


def ring_of(n, corners=40, r_lat=0.00009, r_lon=0.00012):
    pts = [[round(LON + r_lon * math.cos(2 * math.pi * k / corners), 7),
            round(lat_of(n) + r_lat * math.sin(2 * math.pi * k / corners), 7)] for k in range(corners)]
    return {"type": "Polygon", "coordinates": [[*pts, pts[0]]]}


@pytest.mark.parametrize("touch", [False, True])
def test_on_a_detailed_outline_the_nearest_corner_is_the_one_taken(browser, site, touch):
    site.act("edit", ref="buildings/7100", geometry=ring_of(100))
    pg = open_page(browser, site, **({"width": 820, "height": 1180, "has_touch": True} if touch else {}))
    enter(pg)
    tap(pg, mid(100), touch=touch)
    pg.wait_for_selector("#be-side [data-key='Outline']")
    press(pg, "Outline")
    pg.wait_for_function("document.querySelectorAll('.be-corner').length === 40")
    pg.wait_for_timeout(300)
    ring = "BldgEdit.state.work.geom.coordinates[0]"
    before = pg.evaluate(ring)
    near = """() => { const m = BldgEdit.state.map, c = BldgEdit.state.work.geom.coordinates[0];
        const a = m.project(c[5]), b = m.project(c[6]); return Math.hypot(a.x - b.x, a.y - b.y); }"""
    size = pg.locator(".be-corner").first.bounding_box()["width"]
    assert pg.evaluate(near) < size / 2                                     # targets on top of each other
    x, y = px(pg, before[5])
    top = pg.evaluate("([x, y]) => document.elementFromPoint(x, y).getAttribute('aria-label')", [x, y])
    assert top != "Corner 6"                                                # a later corner lies over it
    if touch:
        cdp = pg.context.new_cdp_session(pg)
        send = lambda kind, pts: cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": pts})     # noqa: E731
        send("touchStart", [{"x": x, "y": y}])
        for k in range(1, 7):
            send("touchMove", [{"x": x + 6 * k, "y": y}])
        send("touchEnd", [])
    else:
        pg.mouse.move(x, y)
        pg.mouse.down()
        pg.mouse.move(x + 36, y, steps=6)
        pg.mouse.up()
    pg.wait_for_function("(b) => BldgEdit.state.work.geom.coordinates[0][5][0] > b", arg=before[5][0])
    after = pg.evaluate(ring)
    assert [k for k in range(40) if after[k] != before[k]] == [5]           # that one, and no other; none added
    assert len(after) == len(before)
    assert pg.evaluate("BldgEdit.state.corner.i") == 5
    press(pg, "Undo step")
    assert pg.evaluate(ring) == before
    pg.evaluate("(c) => BldgEdit.state.map.jumpTo({ center: c, zoom: 22 })", before[5])
    pg.wait_for_timeout(300)
    assert pg.evaluate(near) > size                                         # zoomed in: apart
    shot(pg, "18-dense-" + ("touch" if touch else "mouse"))
    assert pg.errors == []
    pg.context.close()


def test_a_new_call_takes_the_screen_and_the_work_is_kept(browser, site):
    pg = open_page(browser, site)
    enter(pg)
    pick(pg, mid(100), "100 Example Ave")
    pg.fill("[data-key='f-name']", "Sample Hall")
    site.cad.store.create_incident(type="STRU", address="106 Example Ave", lat=lat_of(106), lon=LON)
    pg.wait_for_selector("#be-bar:visible")
    assert not pg.is_visible("#be-root") and pg.is_visible("#ov-map")
    assert "unsaved" in pg.inner_text("#be-bar")
    shot(pg, "16-new-call-paused")
    pg.click("#be-bar >> text=Resume")
    assert pg.input_value("[data-key='f-name']") == "Sample Hall"
    pg.click("#q-pending li, #q-active li >> nth=0")                     # to the call, and back
    pg.wait_for_selector("#be-root", state="hidden")
    pg.reload()                                                          # (accepts the "leave?" prompt)
    pg.wait_for_selector("#be-bar", state="attached")
    pg.click("#overview-open")
    pg.click("#be-bar >> text=Resume")
    assert pg.input_value("[data-key='f-name']") == "Sample Hall"
    press(pg, "Exit")
    pg.get_by_role("button", name="Keep editing").click()
    assert pg.is_visible("#be-root")
    press(pg, "Exit")
    pg.get_by_role("alertdialog").get_by_role("button", name="Discard", exact=True).click()
    pg.wait_for_selector("#be-root", state="detached")
    assert pg.is_visible("#ov-map") and pg.errors == []
    pg.context.close()


def test_a_save_shows_on_another_console_in_2d_and_3d(browser, site):
    other = open_page(browser, site)
    other.wait_for_function("GisLayers.catalog()")
    other.evaluate("""() => { const g = [...GisLayers.maps].find((x) => x.map.getContainer().closest('#ov-map'));
        g.map.jumpTo({ center: %s, zoom: 18 }); g.control.setLayer('gis:buildings', true); g.tilt(true); }""" % [LON, lat_of(103)])
    heights = """() => { const m = [...GisLayers.maps].find((x) => x.map.getContainer().closest('#ov-map'));
        const src = m.map.getSource('gis-buildings'), d = src && src._data; return ((d && (d.geojson || d).features) || []).map((f) => f.properties.ACTUAL_HEIGHT); }"""
    other.wait_for_function(f"({heights})().length === 4")
    site.act("edit", ref="buildings/7100", height_ft=88)
    other.wait_for_function(f"({heights})().includes(88)")
    assert other.errors == []
    other.context.close()


def test_a_finger_on_a_tablet_and_the_keyboard(browser, site):
    pg = open_page(browser, site, width=820, height=1180, has_touch=True)
    enter(pg)
    tap(pg, mid(102), touch=True)
    pg.wait_for_function("document.querySelector('#be-side').innerText.includes('102 Example Ave')")
    press(pg, "Outline")
    box = pg.locator(".be-corner").first.bounding_box()
    assert box["width"] >= 44 and box["height"] >= 44
    pg.wait_for_timeout(300)
    assert pg.locator("#be-root .be-mapbox").bounding_box()["y"] >= -1         # the map is back in view for the tool
    shot(pg, "17-tablet")
    assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    pg.keyboard.press("Escape")                                          # out of the outline
    pg.keyboard.press("Escape")                                          # and off the building
    pg.wait_for_selector("#be-side .empty")
    pg.focus("#be-root canvas")
    pg.keyboard.press("Enter")                                           # the building at the centre (none: between two)
    pg.wait_for_function("BldgEdit.state.work !== null")
    pg.focus("[data-key='tab-history']")
    pg.keyboard.press("Enter")
    pg.wait_for_selector("#be-side .empty")
    assert pg.errors == []
    pg.context.close()


def test_merged_lots_redrawn_as_one_building_and_a_demolished_ones_ground(browser, site):
    out = site.act("merge", sources=[{"ref": "buildings/7100"}, {"ref": "buildings/7102"}])
    pg = open_page(browser, site)
    enter(pg)
    pick(pg, mid(100), "100 Example Ave")
    pg.fill("[data-key='f-notes']", "x")
    assert pg.locator("#be-side [data-alone]").evaluate_all("(els) => els.map((e) => e.disabled)") == [True] * 3
    pg.fill("[data-key='f-notes']", "")
    press(pg, "Outline")
    press(pg, "Redraw")
    for dlat, dlon in ((-0.00004, -1), (-0.00004, 1), (0.00022, 1), (0.00022, -1)):
        tap(pg, mid(100, dlon * 0.00009, dlat))
    press(pg, "Close outline")
    press(pg, "Done")
    press(pg, "Review")
    pg.wait_for_selector("#be-side .be-moves")
    press(pg, "Save")
    saved(pg)
    (b,) = site.ours()
    assert b["id"] == out["buildings"][-1]["id"] and b["geometry"]["type"] == "Polygon"
    press(pg, "Retire")
    pg.wait_for_selector("#be-side .be-moves")
    press(pg, "Save")
    saved(pg)
    press(pg, "Retired")
    pg.wait_for_selector("#be-side .be-row")
    press(pg, "Building")
    pick(pg, mid(101), "Retired")
    press(pg, "Add building")
    for dlon, dlat in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
        tap(pg, mid(101, dlon * 0.00007, dlat * 0.00004))
    press(pg, "Close outline")
    press(pg, "Review")
    pg.wait_for_selector("#be-side .be-moves")
    press(pg, "Save")
    saved(pg)
    assert len(site.ours()) == 1 and pg.errors == []
    pg.context.close()
