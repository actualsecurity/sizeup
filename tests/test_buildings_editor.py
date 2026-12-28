"""Search's Buildings tab and its editor (#1181, #1448: static/bldg-edit.js, bldg-geom.js): the geometry and words in
node, then the page in a real browser against the hub's own API. Invented buildings on Example Ave (tests/test_preplan.py's).
SIZEUP_SHOTS=<dir> keeps the screenshots."""

import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

from sizeup.cad.api import CadApi
from sizeup.web.server import WebServer

from tests.test_address_history import fake_geocode
from tests.test_alarms import tx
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
        engine = os.environ.get("SIZEUP_BROWSER", "chromium")              # or firefox
        try:
            b = getattr(pw, engine).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {engine} for Playwright: {str(e).splitlines()[0]}")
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
    pg.wait_for_function("typeof cad !== 'undefined' && cad.state && cad.state.incidents")
    if not who and pg.is_visible("#operator"):      # (with people in Settings > Users a picker takes its place, once the state is in)
        pg.fill("#operator", "Lt. Example")
    return pg


def layers(pg):
    pg.click("#ov-map .cm-ctrls button[title='Map layers']")
    pg.wait_for_selector("#ov-map .ml-panel:visible")


def tab(pg):
    pg.click("#search-open")
    pg.click("#sv-tabs [data-tab='site']")
    pg.wait_for_selector("#be-root", state="visible")
    pg.select_option("#be-filter", "ours")                               # Buildings


def enter(pg):
    tab(pg)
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


FILTERS = {"Buildings": "ours", "Not on map": "provisional", "Retired": "retired", "County changed": "decision", "History": "history"}


def press(pg, name):
    """A button of the tab (or its bar), or a list of its filter ("Not on map 1")."""
    kind = next((v for k, v in FILTERS.items() if name == k or name.startswith(f"{k} ") and name[len(k) + 1:].isdigit()), None)
    if kind:
        pg.wait_for_function("([v, t]) => document.querySelector(`#be-filter option[value=${v}]`)?.textContent === t", arg=[kind, name])
        if not pg.is_visible("#be-filter"):                              # a building open: back to the list
            pg.click("#be-side >> text=‹ List")
        pg.select_option("#be-filter", kind)
    else:
        pg.locator("#sv-site").get_by_role("button", name=name, exact=True).click()


def pick(pg, ll, expect, edit=True):
    """A building on the map: its page; edit: on into the editor (already in it: nothing to press)."""
    tap(pg, ll)
    pg.wait_for_function("(t) => document.querySelector('#be-side').innerText.includes(t)"
                         " && !!document.querySelector('#be-side .be-back')", arg=expect)
    if edit:
        open_editor(pg)


def open_editor(pg):
    button = pg.locator("#be-side [data-key='edit']")
    if button.count():
        button.click()
        pg.wait_for_selector("#be-side [data-key='f-name'], #be-side [data-key='Restore']")   # (retired: no fields)


def saved(pg):
    pg.wait_for_selector("#be-side .be-done")
    return pg.inner_text("#be-side .be-done")


VIEWER = {"source": "access", "enforced": True, "email": "val@example.org", "name": "Val", "callsign": "",
          "role": "dispatcher", "may": "dispatcher", "active": True, "admins": []}


def test_the_layers_box_has_no_way_in(browser, site):
    pg = open_page(browser, site)
    layers(pg)
    assert pg.locator("text=Edit buildings").count() == 0 and pg.locator("#ov-map .be-entry").count() == 0
    assert pg.errors == []
    pg.context.close()


def test_anyone_signed_in_looks_and_only_an_admin_edits(browser, site):
    site.act("edit", ref="buildings/7102", name="Sample Hall", height_ft=44, floors=2, notes="Standpipe in the rear")
    pg = open_page(browser, site, who=VIEWER)
    enter(pg)
    pg.wait_for_selector("#be-side .be-row")
    assert "Sample Hall" in side(pg) and "Lt. Example" not in side(pg)          # not who changed it
    offered = pg.eval_on_selector_all("#be-filter option:not([hidden])", "(els) => els.map((e) => e.value)")
    assert offered == ["notes", "preplan", "docs", "ours"] and not pg.is_visible("#be-add")
    pg.fill("#sv-where", "standpipe")                                    # by its notes
    pg.wait_for_function("BldgEdit.state.q === 'standpipe'")             # (searched as typed, a moment later)
    assert pg.inner_text("#sv-count") == "1 building"
    pg.click("#be-side .be-pick >> nth=0")
    pg.wait_for_selector("#be-side .be-facts")
    text = side(pg)
    for want in ("Sample Hall", "102 Example Ave", "44 ft", "Floors", "Standpipe in the rear"):
        assert want in text, (want, text)
    assert pg.locator("#be-side input, #be-side textarea, #be-tools button, .be-corner").count() == 0
    assert pg.locator("#be-side button").all_inner_texts() == ["‹ List"]
    shot(pg, "30-viewer")
    pg.evaluate("(c) => BldgEdit.state.map.jumpTo({ center: c })", mid(101))
    pg.wait_for_timeout(300)
    tap(pg, mid(100))                                                    # a county one on the map
    pg.wait_for_function("document.querySelector('#be-side').innerText.includes('100 Example Ave')")
    assert pg.locator("#be-side input").count() == 0 and not pg.is_visible("#be-bar")
    call_comes_in(site)                                                  # nothing of theirs to put aside
    pg.wait_for_selector("#q-pending li")
    pg.wait_for_timeout(500)
    assert pg.is_visible("#be-root") and not pg.is_visible("#be-bar") and pg.errors == []
    pg.context.close()


def test_the_hub_lets_anyone_read_and_only_admins_change(site):
    """The reads ask for no standing; every write and the preview do (sizeup/cad/api.py's table)."""
    from sizeup.cad.api import BUILDING, BUILDINGS
    for path in ("/api/cad/buildings", "/api/cad/buildings/at", "/api/cad/buildings/12", "/api/cad/buildings/history"):
        assert BUILDING.fullmatch(path) and not BUILDINGS.fullmatch(path), path
    for op in ("add", "edit", "retire", "restore", "merge", "split", "decide", "undo", "preview"):
        assert BUILDINGS.fullmatch(f"/api/cad/buildings/{op}"), op
    found = site.cad.own_buildings.at({"where": ["100 Example Ave"]})
    assert found["buildings"] == [] and "100 Example Ave" in found["county"][0]["addresses"][0]
    bid = site.act("edit", ref="buildings/7100", name="Sample Hall")["buildings"][0]["id"]
    found = site.cad.own_buildings.at({"where": ["100  Example Avenue"]})
    assert [b["id"] for b in found["buildings"]] == [bid] and found["county"] == []
    nothing = site.cad.own_buildings.at({"where": ["7 Nowhere Qzx"]})
    assert (nothing["buildings"], nothing["county"]) == ([], [])


def test_an_address_of_none_of_ours_shows_the_countys_building(browser, site):
    site.act("edit", ref="buildings/7102", name="Sample Hall")
    pg = open_page(browser, site)
    enter(pg)
    pg.wait_for_selector("#be-side .be-row")
    shot(pg, "31-list")
    pg.fill("#sv-where", "106 Example Ave")                              # typed: the list's row
    pg.wait_for_function("document.querySelector('#be-side').innerText.includes('County')")
    assert "Sample Hall" not in side(pg) and pg.inner_text("#sv-count") == "1 building"
    pg.wait_for_function("location.hash === '#search?where=106+Example+Ave&tab=site'")
    pg.press("#sv-where", "Enter")                                       # searched: its page
    pg.wait_for_selector("#be-side [data-key='edit']")
    pg.wait_for_selector("#si-more", state="visible")
    pg.wait_for_timeout(500)
    shot(pg, "32-county-at-address")
    open_editor(pg)
    assert not pg.is_visible("#si-more")                                 # the editor in the page's place
    pg.fill("[data-key='f-name']", "Sample Annex")
    press(pg, "‹ List")                                                  # what is unsaved stays
    assert "Unsaved" in side(pg)
    pg.click("#be-side [data-key='open']")
    assert pg.input_value("[data-key='f-name']") == "Sample Annex"
    press(pg, "Review")
    pg.wait_for_selector("#be-side .be-moves")
    press(pg, "Save")
    saved(pg)
    assert sorted(b["name"] for b in site.ours()) == ["Sample Annex", "Sample Hall"]
    press(pg, "‹ List")
    pg.fill("#sv-where", "sample annex")                                 # ours, by name
    pg.wait_for_function("document.querySelector('#sv-count').textContent === '1 building'")
    assert pg.errors == []
    pg.context.close()


def test_the_tabs_own_link_add_and_leaving_it(browser, site):
    pg = open_page(browser, site)
    pg.goto(site.url + "/cad#search?tab=site")
    pg.wait_for_function("BldgEdit.state.ready && BldgEdit.state.box")
    pg.select_option("#be-filter", "ours")
    pg.wait_for_selector("#be-add:visible")
    press(pg, "Add building")
    for dlon, dlat in ((-1, -1), (1, -1), (1, 1)):
        tap(pg, mid(103, dlon * 0.00005, dlat * 0.00002))
    pg.click("#sv-tabs [data-tab='hydrants']")                           # left by hand, unsaved: the bar, on any view
    pg.wait_for_selector("#be-bar:visible")
    assert not pg.is_visible("#be-root") and "tab=site" not in pg.evaluate("location.hash")
    pg.click("#overview-open")
    assert pg.is_visible("#be-bar") and pg.is_visible("#ov-map")
    pg.click("#be-bar >> text=Resume")
    pg.wait_for_selector("#be-root", state="visible")
    assert work(pg, "draw.length") == 3 and not pg.is_visible("#be-bar")
    assert pg.errors == []
    pg.context.close()


def test_outline_review_save_undo(browser, site):
    pg = open_page(browser, site)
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

    press(pg, "‹ List")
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
    assert site.ours("decision") == [] and len(site.ours()) == 1            # the merge settles it
    assert pg.errors == []
    pg.context.close()


def drag_corner(pg, i, to):
    x, y = px(pg, work(pg, f"geom.coordinates[0][{i}]"))
    pg.mouse.move(x, y)
    pg.mouse.down()
    pg.mouse.move(*px(pg, to), steps=6)
    pg.mouse.up()
    pg.wait_for_timeout(100)


@pytest.mark.parametrize("all_the_way", [True, False])
def test_draw_out_settles_the_decision_only_when_it_takes_the_county_in(browser, site, all_the_way):
    site.act("edit", ref="buildings/7100", name="Sample Hall")
    county_redraws(site, square(lat_of(100), LON + 0.00012, 0.000038, 0.00021))     # reaches east, past no address
    assert site.ours("decision")[0]["decision"]["disappear"] == []
    pg = county_changed(browser, site)
    assert pg.locator(".be-hides").count() == 0
    press(pg, "Keep ours")
    pg.wait_for_selector("#be-side .be-refused")
    assert "county ground beyond ours" in pg.inner_text(".be-hides")        # why, with no list
    press(pg, "Draw out")
    pg.wait_for_selector(".be-corner")
    east = 0.000345 if all_the_way else 0.00018
    ring = work(pg, "geom.coordinates[0]")
    for i, (lon, lat) in enumerate(ring[:-1]):
        if lon > LON:
            drag_corner(pg, i, [LON + east, lat + (0.000002 if lat > lat_of(100) else -0.000002)])
    shot(pg, "21-draw-out" if all_the_way else "21-drawn-part-way")
    press(pg, "Done")
    press(pg, "Review")
    pg.wait_for_selector("#be-side .be-moves")
    press(pg, "Save")
    saved(pg)
    if all_the_way:
        assert site.ours("decision") == [] and pg.locator(".be-decision").count() == 0
    else:
        assert len(site.ours("decision")) == 1 and pg.locator(".be-decision").count() == 1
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
    pg.wait_for_selector("#be-side [data-key='edit']")
    open_editor(pg)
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
    if touch and pg.context.browser.browser_type.name == "chromium":       # (a finger drag needs Chromium's protocol)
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
    shot(pg, "33-editing")
    site.cad.store.create_incident(type="STRU", address="106 Example Ave", lat=lat_of(106), lon=LON)
    pg.wait_for_selector("#be-bar:visible")
    assert not pg.is_visible("#be-root") and not pg.is_visible("#search-view") and pg.is_visible("#ov-map")
    assert "unsaved" in pg.inner_text("#be-bar")
    bar, queue = pg.locator("#be-bar").bounding_box(), pg.locator("#q-pending li").first.bounding_box()
    head = pg.locator("#search-open").bounding_box()
    assert bar["x"] >= queue["x"] + queue["width"] and bar["y"] >= head["y"] + head["height"]     # over neither
    shot(pg, "16-new-call-paused")
    pg.click("#be-bar >> text=Resume")
    assert pg.input_value("[data-key='f-name']") == "Sample Hall"
    assert pg.evaluate("location.hash") == "#search?tab=site"
    pg.click("#q-pending li, #q-active li >> nth=0")                     # to the call: the bar with it
    pg.wait_for_selector("#be-root", state="hidden")
    pg.wait_for_selector("#be-bar:visible")
    pg.click("#be-bar >> text=Resume")
    pg.wait_for_selector("#be-root", state="visible")
    pg.reload()                                                          # (on the tab: the draft is just there)
    pg.wait_for_selector("[data-key='f-name']")
    assert pg.input_value("[data-key='f-name']") == "Sample Hall"
    pg.click("#overview-open")
    pg.reload()                                                          # elsewhere: the bar
    pg.wait_for_selector("#be-bar:visible")
    pg.click("#be-bar >> text=Resume")
    assert pg.input_value("[data-key='f-name']") == "Sample Hall"
    pg.click("#overview-open")
    pg.click("#be-bar >> text=Exit")
    pg.get_by_role("button", name="Keep editing").click()
    assert pg.is_visible("#be-bar")
    pg.click("#be-bar >> text=Exit")
    pg.get_by_role("alertdialog").get_by_role("button", name="Discard", exact=True).click()
    pg.wait_for_selector("#be-bar", state="hidden")
    assert pg.evaluate("sessionStorage.getItem('sizeup.bldgEdit')") is None
    assert pg.is_visible("#ov-map") and pg.errors == []
    pg.context.close()


def test_a_draft_saved_before_the_update_is_resumed_in_the_tab(browser, site):
    """What the Layers box's editor kept (the same sessionStorage record)."""
    pg = open_page(browser, site)
    county = site.cad.own_buildings.at({"ref": ["buildings/7100"]})["county"]
    orig = {"name": "", "height_ft": "30", "floors": "", "notes": "", "addresses": "\n".join(county["addresses"])}
    old = {"work": {"type": "county", "info": county, "target": {"ref": county["ref"]}, "orig": orig,
                    "fields": {**orig, "name": "Sample Hall"}, "unlink": [], "geom0": county["geometry"],
                    "geom": county["geometry"], "undo": [], "tool": "", "draw": [], "sources": [], "cut": [],
                    "parts": [], "mode": "line", "assign": [], "choice": {}, "auto": None, "at": mid(100)},
           "conflict": None, "view": {"center": mid(100), "zoom": 18.6}}
    pg.evaluate("(v) => sessionStorage.setItem('sizeup.bldgEdit', v)", json.dumps(old))
    pg.reload()
    pg.wait_for_selector("#be-bar:visible")
    pg.click("#be-bar >> text=Resume")
    pg.wait_for_selector("[data-key='f-name']")
    assert pg.input_value("[data-key='f-name']") == "Sample Hall" and pg.errors == []
    pg.context.close()


def test_the_tab_on_a_phone(browser, site):
    site.act("edit", ref="buildings/7102", name="Sample Hall")
    pg = open_page(browser, site, width=390, height=844, has_touch=True)
    wide_as = pg.evaluate("document.documentElement.scrollWidth")
    enter(pg)
    pg.wait_for_selector("#be-side .be-row")
    assert pg.evaluate("document.documentElement.scrollWidth") <= wide_as
    shot(pg, "34-phone")
    pg.click("#be-side .be-pick >> nth=0")
    pg.wait_for_selector("#be-side [data-key='edit']")
    open_editor(pg)
    pg.fill("[data-key='f-floors']", "2")
    call_comes_in(site)
    paused(pg)
    pg.wait_for_function("window.scrollY === 0")
    shot(pg, "35-phone-paused")
    assert pg.errors == []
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
    wide_as = pg.evaluate("document.documentElement.scrollWidth")        # (Firefox: the header's clock is past 820)
    enter(pg)
    tap(pg, mid(102), touch=True)
    pg.wait_for_function("document.querySelector('#be-side').innerText.includes('102 Example Ave')")
    open_editor(pg)
    press(pg, "Outline")
    box = pg.locator(".be-corner").first.bounding_box()
    assert box["width"] >= 44 and box["height"] >= 44
    pg.wait_for_timeout(300)
    assert pg.locator("#be-root .be-mapbox").bounding_box()["y"] >= -1         # the map is back in view for the tool
    shot(pg, "17-tablet")
    assert pg.evaluate("document.documentElement.scrollWidth") <= wide_as    # the editor adds no sideways scroll
    pg.keyboard.press("Escape")                                          # out of the outline
    pg.keyboard.press("Escape")                                          # and off the building
    pg.wait_for_selector("#be-side .empty")
    pg.focus("#be-root canvas")
    pg.keyboard.press("Enter")                                           # the building at the centre (none: between two)
    pg.wait_for_function("BldgEdit.state.work !== null")
    press(pg, "‹ List")                                                  # the filter is the list's
    pg.focus("#be-filter")
    pg.keyboard.press("h")                                               # History, by its letter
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


# ---- the review's findings ------------------------------------------------------------------------------------------

ASKED = ".dialog[role=alertdialog]"               # (the alarm's overlay is an alertdialog too)


def call_comes_in(site):
    return site.cad.store.create_incident(type="STRU", address="106 Example Ave", lat=lat_of(106), lon=LON)


def paused(pg):
    pg.wait_for_selector("#be-bar:visible")
    assert not pg.is_visible("#be-root")


def held(pg, pattern):
    """Requests to `pattern` wait here until the test lets them go."""
    got = []
    pg.route(pattern, lambda r: got.append(r))
    return got


def wait_held(pg, got, n=1):
    for _ in range(100):
        if len(got) >= n:
            return
        pg.wait_for_timeout(50)
    raise AssertionError(f"{len(got)} requests held, not {n}")


def work(pg, expr):
    return pg.evaluate(f"BldgEdit.state.work.{expr}")


def start_typing(browser, site, **page_args):
    pg = open_page(browser, site, **page_args)
    enter(pg)
    pg.evaluate("document.querySelector('#be-root .be-mapbox').scrollIntoView({ block: 'start' })")     # stacked page
    pg.evaluate("(c) => BldgEdit.state.map.jumpTo({ center: c })", mid(100))              # (a short map shows few lots)
    pg.wait_for_timeout(300)
    pick(pg, mid(100), "100 Example Ave")
    pg.fill("[data-key='f-name']", "Sample Hall")
    return pg


def test_a_call_closes_the_editors_question(browser, site):
    pg = start_typing(browser, site)
    tap(pg, mid(102))                                                   # another building: asked first
    pg.wait_for_selector(ASKED)
    call_comes_in(site)
    pg.wait_for_selector(ASKED, state="detached")
    paused(pg)
    assert work(pg, "fields.name") == "Sample Hall" and pg.is_enabled("#new-incident")
    pg.click("#be-bar >> text=Exit")                                    # asked from the bar too, and closed by an alarm
    pg.wait_for_selector(ASKED)
    site.cad.alarms.on_traffic(tx("FG1-1", text="mayday mayday mayday", rig="E64", radio_id="6401", at=time.time() - 1))
    pg.wait_for_selector(ASKED, state="detached")
    assert pg.errors == []
    pg.context.close()


def test_the_editors_question_answers_with_no_connection(browser, site):
    pg = start_typing(browser, site)
    pg.click("#overview-open")
    pg.evaluate("LiveConn.down(0, false)")
    pg.click("#be-bar >> text=Exit")
    keep = pg.get_by_role("alertdialog").get_by_role("button", name="Keep editing")
    for b in (keep, pg.get_by_role("alertdialog").get_by_role("button", name="Discard")):
        assert b.get_attribute("aria-disabled") is None
    keep.click()
    pg.wait_for_selector(ASKED, state="detached")
    pg.context.close()


def ell(u=False):
    """An L (or U) shaped county building over number 100: the average of its corners is not on it."""
    y, x = lat_of(100) - 0.00005, LON - 0.0001
    steps = [(0, 0), (10, 0), (10, 10), (8, 10), (8, 2), (2, 2), (2, 10), (0, 10)] if u else \
        [(0, 0), (10, 0), (10, 2), (2, 2), (2, 10), (0, 10)]
    ring = [[round(x + a * 0.00002, 7), round(y + b * 0.00001, 7)] for a, b in steps]
    return {"type": "Polygon", "coordinates": [[*ring, ring[0]]]}


def county_has(site, shape, garage=False):
    county_redraws(site, ell(shape == "U"), height=30)
    if garage:                                                          # in the notch, where the corners' average is
        g = site.cad.gis
        at = [round(LON - 0.0001 + 4 * 0.00002, 7), round(lat_of(100) - 0.00005 + 4 * 0.00001, 7)]
        geometry = square(at[1], at[0], 0.000008, 0.000016)
        g.data["buildings"].append({"type": "Feature", "id": 7999, "properties": {"ACTUAL_HEIGHT": 12}, "geometry": geometry})
        g._boxes["buildings"].append([at[0] - 0.000016, at[1] - 0.000008, at[0] + 0.000016, at[1] + 0.000008])
        g._changed("buildings")
        site.cad.own_buildings.settle()


FOOT = [LON - 0.00008, lat_of(100) - 0.000043]                          # a point on the L and on the U


@pytest.mark.parametrize("shape", ["L", "U"])
def test_after_a_conflict_the_same_building_is_read_again(browser, site, shape):
    county_has(site, shape, garage=shape == "L")
    pg = open_page(browser, site)
    enter(pg)
    tap(pg, FOOT)
    pg.wait_for_selector("#be-side [data-key='edit']")
    open_editor(pg)
    pg.fill("[data-key='f-name']", "Sample Hall")
    site.act("edit", ref="buildings/7100", floors=2, operator="Capt. Sample")
    press(pg, "Review")
    pg.wait_for_selector("#be-side .be-conflict")
    (b,) = site.ours()
    assert work(pg, "target.id") == b["id"]
    press(pg, "Put mine back")
    press(pg, "Review")
    pg.wait_for_selector("#be-side .be-moves")
    press(pg, "Save")
    saved(pg)
    (b,) = site.ours()
    assert (b["name"], b["floors"], b["county"]) == ("Sample Hall", 2, ["buildings/7100"])
    assert pg.errors == []
    pg.context.close()


def test_a_conflict_that_cannot_be_read_again_keeps_the_work(browser, site):
    pg = start_typing(browser, site)
    site.act("edit", ref="buildings/7100", floors=2, operator="Capt. Sample")
    reads = re.compile(r".*/api/cad/buildings/(at\?.*|\d+)$")
    pg.route(reads, lambda r: r.abort())
    press(pg, "Review")
    pg.wait_for_selector("#be-side .be-conflict")
    assert pg.input_value("[data-key='f-name']") == "Sample Hall"
    pg.unroute(reads)
    press(pg, "Read again")
    pg.wait_for_selector("#be-side [data-key='Put mine back']")
    press(pg, "Put mine back")
    assert (pg.input_value("[data-key='f-name']"), pg.input_value("[data-key='f-floors']")) == ("Sample Hall", "2")
    assert pg.errors == []
    pg.context.close()


def test_what_is_saved_is_what_was_last_previewed(browser, site):
    pg = open_page(browser, site)
    enter(pg)
    pick(pg, mid(100), "100 Example Ave")
    press(pg, "Merge")
    pick(pg, mid(102), "102 Example Ave")
    press(pg, "Review")
    pg.wait_for_selector("#be-side .be-moves")
    got = held(pg, "**/api/cad/buildings/preview")
    pg.click("[data-key^='ma-102']")
    wait_held(pg, got)
    assert pg.is_disabled("#be-side [data-key='Save']") and pg.is_disabled("#be-side [data-key^='ma-100']")
    got[0].abort()
    pg.wait_for_selector("#be-side .error")
    assert pg.is_checked("[data-key^='ma-102']") and "102 Example Ave" in pg.inner_text("#be-side .be-facts")
    press(pg, "Save")
    saved(pg)
    assert len(site.ours()[0]["addresses"]) == 2
    pg.context.close()


def test_escape_drops_no_drawing_without_asking(browser, site):
    pg = open_page(browser, site)
    enter(pg)
    pick(pg, mid(100), "100 Example Ave")
    press(pg, "Split")
    tap(pg, mid(100, 0.00002, 0.00006))
    tap(pg, mid(100, 0.00002, -0.00006))
    press(pg, "Cut")
    pg.fill("[data-key='part-0']", "East")
    pg.keyboard.press("Escape")                                          # out of the field only
    assert work(pg, "parts.length") == 2 and pg.locator(ASKED).count() == 0
    pg.focus("#operator")
    pg.keyboard.press("Escape")                                          # a field that is not the editor's
    pg.focus("#overview-open")
    pg.keyboard.press("Escape")                                          # nor a button outside it
    assert work(pg, "parts.length") == 2 and pg.locator(ASKED).count() == 0
    pg.focus("#be-root canvas")
    pg.keyboard.press("Escape")
    pg.get_by_role("alertdialog").get_by_role("button", name="Keep editing").click()
    assert work(pg, "parts.length") == 2
    press(pg, "Cancel")                                                  # the button asks too
    pg.get_by_role("alertdialog").get_by_role("button", name="Discard", exact=True).click()
    pg.wait_for_function("BldgEdit.state.work.parts.length === 0")
    assert pg.errors == []
    pg.context.close()


def test_a_call_being_typed_is_not_thrown_away(browser, site):
    pg = open_page(browser, site)
    pg.click("#new-incident")
    pg.fill("#f-address", "106 Example Ave")
    enter(pg)                                                            # to a building and back
    pick(pg, mid(100), "100 Example Ave")
    pg.fill("[data-key='f-name']", "Sample Hall")
    call_comes_in(site)
    paused(pg)
    assert pg.is_visible("#f-address") and pg.input_value("#f-address") == "106 Example Ave"
    assert pg.errors == []
    pg.context.close()


def test_a_call_brings_the_queue_into_view_on_a_small_screen(browser, site):
    pg = start_typing(browser, site, width=1024, height=768)
    pg.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    assert pg.evaluate("window.scrollY") > 0
    call_comes_in(site)
    paused(pg)
    pg.wait_for_selector("#q-pending li")
    pg.wait_for_timeout(300)
    box = pg.locator("#q-pending li").first.bounding_box()
    assert 0 <= box["y"] < 768 - 40
    shot(pg, "19-small-screen-paused")
    pg.context.close()


def test_paused_on_a_tablet(browser, site):
    pg = start_typing(browser, site, width=820, height=1180, has_touch=True)
    call_comes_in(site)
    paused(pg)
    pg.wait_for_selector("#q-pending li")
    shot(pg, "20-tablet-paused")
    pg.context.close()


def lose_the_answer(pg):
    """The hub takes the add; its answer never arrives."""
    def lose(r):
        r.fetch()
        r.abort()
    pg.route("**/api/cad/buildings/add", lose)


@pytest.mark.parametrize("outlined", [False, True])
def test_an_add_whose_answer_was_lost(browser, site, outlined):
    pg = open_page(browser, site)
    enter(pg)
    pick(pg, mid(101), "No building here")
    press(pg, "Add building")
    if outlined:
        for dlon, dlat in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
            tap(pg, mid(101, dlon * 0.00007, dlat * 0.00004))
        press(pg, "Close outline")
    pg.fill("[data-key='f-name']", "Sample Shed")
    press(pg, "Review")
    pg.wait_for_selector("#be-side .be-moves")
    lose_the_answer(pg)
    press(pg, "Save")
    pg.wait_for_selector("#be-side .error")
    pg.unroute("**/api/cad/buildings/add")
    press(pg, "Back")
    pg.fill("[data-key='f-name']", "Example Shed")
    press(pg, "Review")
    pg.wait_for_function("document.querySelector('#be-side .be-done')?.innerText.includes('Already saved')")
    assert pg.input_value("[data-key='f-name']") == "Example Shed"       # offered as an edit
    press(pg, "Review")
    pg.wait_for_selector("#be-side .be-moves")
    press(pg, "Save")
    saved(pg)
    assert [b["name"] for b in site.ours("all")] == ["Example Shed"]
    assert pg.errors == []
    pg.context.close()


def test_an_add_saved_again_after_a_lost_answer(browser, site):
    pg = open_page(browser, site)
    enter(pg)
    pick(pg, mid(101), "No building here")
    press(pg, "Add building")
    pg.fill("[data-key='f-name']", "Sample Shed")
    press(pg, "Review")
    pg.wait_for_selector("#be-side .be-moves")
    lose_the_answer(pg)
    press(pg, "Save")
    pg.wait_for_selector("#be-side .error")
    pg.unroute("**/api/cad/buildings/add")
    press(pg, "Save")
    assert "Already saved" in saved(pg) and len(site.ours("all")) == 1
    pg.context.close()


def test_the_preview_lists_everything_save_writes(browser, site):
    site.act("edit", ref="buildings/7100", floors=2, notes="Old note", addresses=["100 Example Ave", "108 Example Ave"])
    pg = open_page(browser, site)
    enter(pg)
    pick(pg, mid(100), "100 Example Ave")
    pg.fill("[data-key='f-notes']", "Sample note")
    pg.fill("[data-key='f-floors']", "")
    pg.fill("[data-key='f-addresses']", "100 Example Ave, Port Chester")
    pg.check("[data-key^='un-108']")
    press(pg, "Outline")
    tap(pg, mid(100, dlat=0.000038))
    press(pg, "Done")
    press(pg, "Review")
    pg.wait_for_selector("#be-side .be-moves")
    text = side(pg)
    for want in ("Sample note", "Floors", "cleared", "Unlink", "108 Example Ave", "Outline", "redrawn"):
        assert want in text, (want, text)
    shot(pg, "04-preview-all")
    pg.context.close()


def test_undo_after_typing_and_the_focus(browser, site):
    pg = start_typing(browser, site)
    press(pg, "Review")
    pg.wait_for_selector("#be-side .be-moves")
    pg.wait_for_function("document.activeElement?.dataset.key === 'Save'")
    pg.keyboard.press("Enter")
    saved(pg)
    pg.wait_for_function("document.activeElement?.dataset.key === 'done'")
    pg.fill("[data-key='f-floors']", "2")
    press(pg, "Undo")
    pg.wait_for_function("document.querySelector('#be-side .be-done')?.innerText.includes('Undone')")
    assert site.ours() == [] and pg.errors == []
    pg.context.close()


def test_history_asks_before_it_undoes(browser, site):
    site.act("edit", ref="buildings/7100", name="Sample Hall")
    pg = open_page(browser, site)
    enter(pg)
    press(pg, "History")
    pg.click("#be-side [data-key^='undo-']")
    assert "Sample Hall" in pg.get_by_role("alertdialog").inner_text()
    pg.get_by_role("alertdialog").get_by_role("button", name="Keep").click()
    assert len(site.ours()) == 1
    pg.click("#be-side [data-key^='undo-']")
    pg.get_by_role("alertdialog").get_by_role("button", name="Undo", exact=True).click()
    pg.wait_for_function("document.querySelector('#be-side .be-done')?.innerText.includes('Undone')")
    assert site.ours() == []
    pg.context.close()


def test_nothing_is_dropped_or_changed_while_review_is_on_its_way(browser, site):
    pg = start_typing(browser, site)
    got = held(pg, "**/api/cad/buildings/preview")
    press(pg, "Review")
    wait_held(pg, got)
    assert pg.is_disabled("#be-side [data-key='Discard']") and pg.is_disabled("#be-side [data-key='Outline']")
    assert pg.is_disabled("[data-key='f-name']")
    pg.focus("#be-root canvas")
    pg.keyboard.press("Escape")
    assert pg.locator(ASKED).count() == 0
    got[0].continue_()
    pg.wait_for_selector("#be-side .be-moves")
    assert "Sample Hall" in side(pg)
    pg.context.close()


def test_a_late_answer_to_an_earlier_click_is_left(browser, site):
    pg = open_page(browser, site)
    enter(pg)
    got = []
    pg.route("**/api/cad/buildings/at?*", lambda r: got.append(r) if not got else r.continue_())
    tap(pg, mid(100))
    wait_held(pg, got)
    pick(pg, mid(102), "102 Example Ave")
    got[0].continue_()
    pg.wait_for_timeout(700)
    assert "102 Example Ave" in side(pg) and "100 Example Ave" not in side(pg)
    pg.context.close()


def test_a_corner_drag_ends_when_the_editor_pauses(browser, site):
    pg = open_page(browser, site)
    enter(pg)
    pick(pg, mid(100), "100 Example Ave")
    press(pg, "Outline")
    pg.wait_for_selector(".be-corner")
    x, y = px(pg, work(pg, "geom.coordinates[0][0]"))
    pg.mouse.move(x, y)
    pg.mouse.down()
    pg.mouse.move(x - 20, y, steps=4)
    call_comes_in(site)
    paused(pg)
    before = work(pg, "geom.coordinates[0]")
    pg.mouse.move(x - 80, y - 60, steps=4)
    pg.mouse.up()
    assert work(pg, "geom.coordinates[0]") == before
    assert pg.evaluate("!BldgEdit.state.pressed && BldgEdit.state.map.dragPan.isEnabled()")
    assert pg.errors == []
    pg.context.close()


def test_arrow_keys_move_a_corner(browser, site):
    pg = open_page(browser, site)
    enter(pg)
    pick(pg, mid(100), "100 Example Ave")
    press(pg, "Outline")
    pg.wait_for_selector(".be-corner")
    centre = pg.evaluate("BldgEdit.state.map.getCenter().toArray()")
    before = work(pg, "geom.coordinates[0]")
    pg.focus(".be-corner[aria-label='Corner 2']")
    pg.keyboard.press("ArrowRight")
    pg.keyboard.press("Shift+ArrowUp")
    after = work(pg, "geom.coordinates[0]")
    assert after[1][0] > before[1][0] and after[1][1] > before[1][1] and after[0] == before[0]
    assert pg.evaluate("document.activeElement.getAttribute('aria-label')") == "Corner 2"
    assert pg.evaluate("BldgEdit.state.map.getCenter().toArray()") == centre
    pg.context.close()


@pytest.mark.parametrize("what", ["mayday", "button", "repage", "reopen"])
def test_an_alarm_a_repage_and_a_reopen_pause_it(browser, site, what):
    call = call_comes_in(site)
    iid = call if isinstance(call, int) else call["id"]
    if what == "reopen":
        site.cad.close(iid, {"disposition": "COMPLETE", "operator": "JD"})
    pg = start_typing(browser, site)
    pg.wait_for_timeout(1500)                                            # what was there before is no news
    assert pg.is_visible("#be-root")
    if what == "mayday":
        a = site.cad.alarms.on_traffic(tx("FG1-1", text="mayday mayday mayday", rig="E64", radio_id="6401", at=time.time() - 1))
        assert a["level"] == "alarm"
    elif what == "button":
        a = site.cad.alarms.on_traffic(tx("p-1", source="WCPD Ch 1", talkgroup=383, rig="E64", unit="E64 P1",
                                          radio_id="6401", emergency=True, at=time.time() - 1))
        assert a["level"] == "alarm"
    elif what == "repage":
        site.cad.comms.record(tx("pg-9", text="Engine company respond, 106 Example Avenue", source="60 Control",
                                 at=time.time() - 1))
        assert site.cad.comms.link_pages(iid, ["pg-9"]) == 1
    else:
        site.cad.reopen(iid, {"operator": "JD"})
    paused(pg)
    assert work(pg, "fields.name") == "Sample Hall" and pg.errors == []
    pg.context.close()


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_a_point_inside_any_outline():
    shapes = [ell(), ell(True), BOX]
    out = geom(f"""console.log(JSON.stringify({json.dumps(shapes)}.map((g) => G.inside(G.polysOf(g), G.within(g)))))""")
    assert out == [True, True, True]


def test_a_notice_takes_no_screen(browser, site):
    pg = start_typing(browser, site)
    site.cad.store.create_incident(type="NOTIF", address="106 Example Ave", lat=lat_of(106), lon=LON, emergency=False)
    pg.wait_for_function("cad.state.incidents.some((i) => i.notice)")
    pg.wait_for_timeout(500)
    assert pg.is_visible("#be-root") and not pg.is_visible("#be-bar")
    pg.context.close()


def test_a_later_call_leaves_a_paused_console_where_it_is(browser, site):
    pg = start_typing(browser, site, width=1024, height=768)
    call_comes_in(site)
    paused(pg)
    pg.wait_for_function("window.scrollY === 0")
    pg.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    assert pg.evaluate("window.scrollY") > 100
    call_comes_in(site)
    pg.wait_for_function("document.querySelectorAll('#q-pending li').length === 2")
    pg.wait_for_timeout(500)
    assert pg.evaluate("window.scrollY") > 100 and pg.errors == []
    pg.context.close()


def test_the_county_decision_waits_for_typed_fields(browser, site):
    site.act("edit", ref="buildings/7100", name="Sample Hall")
    county_redraws(site, square(lat_of(100), LON, 0.000038, 0.00005))
    pg = county_changed(browser, site)
    both = pg.locator("#be-side .be-decision").get_by_role("button", name=re.compile("Keep ours|Take county"))
    off = "(els) => els.map((e) => e.disabled)"
    assert both.evaluate_all(off) == [False, False]
    pg.fill("[data-key='f-floors']", "3")
    assert both.evaluate_all(off) == [True, True]
    pg.fill("[data-key='f-floors']", "")
    assert both.evaluate_all(off) == [False, False]
    pg.context.close()


@pytest.mark.parametrize("retire", [False, True])
def test_enter_again_and_again_undoes_and_destroys_nothing(browser, site, retire):
    site.act("edit", ref="buildings/7100", name="Sample Hall")
    pg = open_page(browser, site)
    enter(pg)
    pick(pg, mid(100), "Sample Hall")
    if retire:
        pg.focus("#be-side [data-key='Retire']")
    else:
        pg.fill("[data-key='f-floors']", "2")
        pg.focus("#be-review")
    pg.keyboard.press("Enter")
    pg.wait_for_selector("#be-side .be-moves")
    if retire:
        pg.wait_for_function("document.activeElement?.dataset.key === 'Back'")     # not the button that retires
        pg.keyboard.press("Enter")
        pg.wait_for_timeout(500)
        assert [b["name"] for b in site.ours()] == ["Sample Hall"]
    else:
        pg.wait_for_function("document.activeElement?.dataset.key === 'Save'")
        pg.keyboard.press("Enter")
        saved(pg)
        pg.keyboard.press("Enter")
        pg.wait_for_timeout(700)
        (b,) = site.ours()
        assert b["floors"] == 2 and "Saved" in pg.inner_text("#be-side .be-done")
    assert pg.errors == []
    pg.context.close()


@pytest.mark.parametrize("mine", [False, True])
def test_a_merge_saved_again_after_a_lost_answer(browser, site, mine):
    if mine:                                                             # one of ours and a county one
        site.act("edit", ref="buildings/7100", name="Sample Hall")
    pg = open_page(browser, site)
    enter(pg)
    pick(pg, mid(100), "Sample Hall" if mine else "100 Example Ave")
    press(pg, "Merge")
    pick(pg, mid(102), "102 Example Ave")
    press(pg, "Review")
    pg.wait_for_selector("#be-side .be-moves")

    def lose(r):
        r.fetch()
        r.abort()
    pg.route("**/api/cad/buildings/merge", lose)
    press(pg, "Save")
    pg.wait_for_selector("#be-side .error")
    pg.unroute("**/api/cad/buildings/merge")
    press(pg, "Save")
    pg.wait_for_function("document.querySelector('#be-side .be-done')?.innerText.includes('Already merged')")
    assert work(pg, "tool") == "" and work(pg, "sources.length") == 0
    assert pg.locator("#be-side [data-key='Put mine back'], #be-side .be-list").count() == 0
    (b,) = site.ours()
    assert work(pg, "target.id") == b["id"] and pg.errors == []
    pg.context.close()
