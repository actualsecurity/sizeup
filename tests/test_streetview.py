"""Street view on the CAD maps (static/streetview.js; the key: sizeup/config.py [streetview], GET /api/cad/streetview).

Everything here is invented: the key is a made-up string of the right shape, and the points are on the invented
Example Ave grid (tests/test_preplan.py: lat 41.0 + n * 0.00009, lon -73.66)."""
import json
import re
import shutil
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from sizeup import config as config_mod
from sizeup.cad.api import CadApi
from sizeup.cad.service import Cad
from sizeup.cloud.access import Identity
from tests.test_access import jwks, keys  # noqa: F401 (fixtures)
from tests.test_cad import make_cad

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "sizeup" / "web" / "static"
NODE = shutil.which("node") or shutil.which("node", path="/opt/homebrew/bin:/usr/local/bin")
KEY = "AIzaFAKEfakeFAKEfake-FAKEfake_FAKEfake01"          # made up: a browser key's shape, never a real one


def get(api, path="/api/cad/streetview", email=None):
    code, raw, ctype, *h = api.get(path, "", Identity(email=email) if email else None)
    return code, json.loads(raw), (h[0] if h else {})


# -- the key: config / SSM, never the repo or a log ----------------------------------------------------------------------

def test_the_key_comes_from_env_or_the_config_and_none_means_off(tmp_path, monkeypatch):
    monkeypatch.delenv("SIZEUP_GOOGLE_MAPS_KEY", raising=False)
    p = tmp_path / "c.toml"
    p.write_text("")
    assert config_mod.load(p).streetview_google_key == ""
    p.write_text(f'[streetview]\ngoogle_key = "{KEY}"\n')
    assert config_mod.load(p).streetview_google_key == KEY
    monkeypatch.setenv("SIZEUP_GOOGLE_MAPS_KEY", "none")                   # SSM's placeholder before a key exists
    assert config_mod.load(p).streetview_google_key == ""
    p.write_text("")
    monkeypatch.setenv("SIZEUP_GOOGLE_MAPS_KEY", KEY)
    c = config_mod.load(p)
    assert c.streetview_google_key == KEY
    assert Cad.from_config(c).s.streetview_key == KEY
    assert KEY not in repr(c) and KEY not in repr(Cad.from_config(c).s)    # a dumped config never shows it


def test_a_malformed_key_is_off_not_a_crash_and_never_repeated(tmp_path, monkeypatch):
    """A hand-edited SSM value must not stop the hub: street view is off, one line says so, never the value."""
    p = tmp_path / "c.toml"
    p.write_text("")
    bad = "AIza secret with spaces 1234567890"
    monkeypatch.setenv("SIZEUP_GOOGLE_MAPS_KEY", bad)
    c = config_mod.load(p)
    assert c.streetview_google_key == "" and c.streetview_key_bad is True
    monkeypatch.setenv("SIZEUP_GOOGLE_MAPS_KEY", KEY)
    assert config_mod.load(p).streetview_key_bad is False
    p.write_text('[streetview]\nbogus = 1\n')                              # an unknown key in the file: as every section
    monkeypatch.delenv("SIZEUP_GOOGLE_MAPS_KEY")
    with pytest.raises(config_mod.ConfigError):
        config_mod.load(p)


def test_the_hub_starts_with_a_malformed_key_and_logs_one_line(tmp_path, monkeypatch, capsys):
    from dataclasses import replace
    from tests.test_cloud import HubRun, hub_cfg
    p = tmp_path / "c.toml"
    p.write_text("")
    bad = "AIza secret with spaces 1234567890"
    monkeypatch.setenv("SIZEUP_GOOGLE_MAPS_KEY", bad)
    loaded = config_mod.load(p)
    h = HubRun(replace(hub_cfg(tmp_path), streetview_google_key=loaded.streetview_google_key,
                       streetview_key_bad=loaded.streetview_key_bad))
    try:
        code, body = _http(h.url + "/api/cad/streetview")
        assert code == 200 and body == {"provider": ""}
    finally:
        h.close()
    out = capsys.readouterr()
    text = out.out + out.err
    assert text.count("street view off") == 1
    assert "secret" not in text and "1234567890" not in text


def _http(url, headers=None):
    r = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, raw


def test_the_page_gets_the_key_only_when_one_is_set_and_never_cached():
    code, out, h = get(CadApi(make_cad()))
    assert code == 200 and out == {"provider": ""} and h["Cache-Control"] == "no-store"
    code, out, h = get(CadApi(make_cad(streetview_key=KEY)), email="someone@example.org")
    assert code == 200 and out == {"provider": "google", "key": KEY} and h["Cache-Control"] == "no-store"


def test_the_key_is_never_logged(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SIZEUP_GOOGLE_MAPS_KEY", KEY)
    p = tmp_path / "c.toml"
    p.write_text("")
    cfg = config_mod.load(p)
    logged = []
    c = Cad.from_config(cfg, log=logged.append)
    api = CadApi(c)
    lines = []
    from sizeup.web.server import WebServer
    ws = WebServer("127.0.0.1", 0, {}, dict, lambda cid: None, cad=api, access_log=lines.append)
    threading.Thread(target=ws.serve_forever, daemon=True).start()
    try:
        body = urllib.request.urlopen(f"http://127.0.0.1:{ws.httpd.server_address[1]}/api/cad/streetview", timeout=5).read()
    finally:
        ws.shutdown()
    assert json.loads(body)["key"] == KEY                                  # it reaches the page ...
    c.state()
    out = capsys.readouterr()
    text = "\n".join(map(str, logged + lines)) + out.out + out.err
    assert lines and "/api/cad/streetview" in text                         # ... the access log has the path ...
    assert KEY not in text and KEY[:12] not in text                        # ... and never the key


def test_the_taskdef_reads_it_from_ssm_and_no_key_is_committed():
    td = json.loads((ROOT / "deploy" / "aws" / "taskdef.json").read_text())
    hub = next(c for c in td["containerDefinitions"] if c["name"] == "hub")
    sec = {s["name"]: s["valueFrom"] for s in hub["secrets"]}
    assert sec["SIZEUP_GOOGLE_MAPS_KEY"].endswith(":parameter/sizeup-hub/google-maps-key")
    assert "SIZEUP_GOOGLE_MAPS_KEY" not in json.dumps(hub.get("environment", []))
    pat = re.compile(r"AIza[0-9A-Za-z_-]{35}")
    for f in [*STATIC.glob("*.js"), *STATIC.glob("*.html"), ROOT / "config.example.toml", ROOT / "deploy" / "hub" / "config.hub.toml"]:
        assert not pat.search(f.read_text()), f


# -- the page: wiring, privacy, the public repo ----------------------------------------------------------------------------

def test_the_page_loads_the_script_after_the_maps_and_cadmap_js_is_untouched():
    html = (STATIC / "cad.html").read_text()
    for before in ("maplayers.js", "cadmap.js", "cad.js", "map-style.js", "ui.js", "icons.js"):
        assert html.index(f'src="/static/{before}"') < html.index('src="/static/streetview.js"'), before
    for f in ("cadmap.js", "maplayers.js", "map-style.js", "cad.js", "preplan.js"):        # its own module; others' files alone
        assert "streetview" not in (STATIC / f).read_text().lower(), f
    assert 'id="i-streetview"' in (STATIC / "icons.svg").read_text()


def test_the_script_wires_the_menu_the_long_press_the_button_and_the_viewer():
    src = (STATIC / "streetview.js").read_text()
    assert "MapLayers.addGroup({ attach })" in src                        # every console map, present and future
    # right-click: the browser's own contextmenu on the map, not MapLibre's map.on("contextmenu"), which waits for the
    # button to come up and drops the right-click when the map moved meanwhile (a refit, a follower's pan, a zoom easing)
    assert 'map.getCanvasContainer().addEventListener("contextmenu"' in src
    assert 'map.on("contextmenu"' not in src
    assert '"touchstart"' in src and "LONG_MS" in src and '"touchmove"' in src   # long press (iOS sends no contextmenu)
    assert "this.control.focused" in src                                  # the call's map: at the call
    assert "new this.lib.StreetViewPanorama(" in src and src.count("new this.lib.StreetViewPanorama(") == 1
    assert "if (this.pano) {" in src and "|| this.pano) return" in src    # one panorama per page, reused (billed per one)
    for ev in ('"pano_changed"', '"position_changed"', '"pov_changed"'):
        assert f"this.pano.addListener({ev}" in src, ev                   # the map marker follows each move and turn
    assert "rotationAlignment: \"map\"" in src and "setRotation(" in src
    assert "clickToGo: true" in src and "linksControl: true" in src
    assert "imageDate" in src and "dateLabel(" in src
    assert "typeof BOARD !== \"undefined\" && BOARD" in src                # not on the wall board


def test_nothing_goes_to_google_until_the_viewer_opens_and_then_only_coordinates():
    src = (STATIC / "streetview.js").read_text()
    # the SDK is fetched in one place, sdk(), called only from the viewer's open()
    assert src.count("maps.googleapis.com") == 1 and src.count("sdk()") == 2 and src.count("sdk().then") == 1
    assert re.search(r"open\(at, opts = \{\}\) \{[\s\S]*?sdk\(\)\.then", src)
    assert 's.referrerPolicy = "strict-origin"' in src
    # the only things handed to Google: lat/lng and panorama ids (never a call's number, address, type or notes)
    for field in ("inc.id", "inc.address", "inc.number", "inc.type", "inc.notes", "inc.caller", ".address", ".run_number"):
        assert field not in src, field
    assert "this.control.focused" in src and "{ lat: +inc.lat, lon: +inc.lon }" in src
    # no hand-off to another site: the viewer is in the app
    for ext in ("google.com/maps", "maps.apple.com", "window.open(", "target=\"_blank\""):
        assert ext not in src, ext
    # the key never in the console
    for line in src.splitlines():
        assert not re.search(r"console\.\w+\(", line), line


# -- the helpers in node -----------------------------------------------------------------------------------------------------

NODE_HARNESS = r"""
global.window = global;
global.document = { addEventListener() {}, createElement() { return {}; } };
global.addEventListener = () => {};
require(process.argv[2]);
const S = window.StreetView;
const out = {};
const P = { lat: 41.009, lon: -73.66 };                     // invented: 100 Example Ave
out.north = S.bearing({ lat: 41.0, lon: -73.66 }, { lat: 41.001, lon: -73.66 });
out.east = S.bearing({ lat: 41.0, lon: -73.66 }, { lat: 41.0, lon: -73.659 });
out.south = S.bearing({ lat: 41.001, lon: -73.66 }, { lat: 41.0, lon: -73.66 });
out.west = S.bearing({ lat: 41.0, lon: -73.659 }, { lat: 41.0, lon: -73.66 });
out.ne = S.bearing({ lat: 41.0, lon: -73.66 }, { lat: 41.0005, lon: -73.66 + 0.0005 / Math.cos(41.0 * Math.PI / 180) });
// a footprint whose centre is 15 m east of the address point (the point on its west edge, the front)
const sq = { type: "Polygon", coordinates: [[[-73.66 - 0.00001, 41.00897], [-73.66 + 0.00035, 41.00897],
  [-73.66 + 0.00035, 41.00903], [-73.66 - 0.00001, 41.00903], [-73.66 - 0.00001, 41.00897]]] };
const far = { type: "Polygon", coordinates: [[[-73.70, 41.1], [-73.69, 41.1], [-73.69, 41.11], [-73.70, 41.1]]] };
out.face = S.facePoint(P, [far, sq]);
out.faceNone = S.facePoint(P, [far]);
out.faceEmpty = S.facePoint(P, []);
out.faceMulti = S.facePoint(P, [{ type: "MultiPolygon", coordinates: [sq.coordinates] }]);
// the pano across the street (west), so it faces east at the building's centre, not the address point's edge
const pano = { lat: 41.009, lon: -73.6603 };
out.headPoint = S.bearing(pano, P);
out.headBuilding = S.bearing(pano, out.face);
out.centroid = S.centroid([[0, 0], [2, 0], [2, 2], [0, 2], [0, 0]]);
out.inRing = [S.inRing([1, 1], [[0, 0], [2, 0], [2, 2], [0, 2]]), S.inRing([3, 1], [[0, 0], [2, 0], [2, 2], [0, 2]])];
out.dates = ["2024-06", "2019-12", "2024-6", "", null, "2024-13", "junk"].map(S.dateLabel);
out.modes = [S.mode({ provider: "google", key: "k" }, false), S.mode({ provider: "google", key: "k" }, true),
             S.mode({ provider: "" }, true), S.mode({ provider: "" }, false), S.mode(null, true)];
out.items = ["on", "notice", "off"].map(S.menuItems);
out.url = S.scriptUrl("AIza-k_1", "__cb");
out.radius = S.RADIUS_M;
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_the_helpers_in_node(tmp_path):
    h = tmp_path / "h.js"
    h.write_text(NODE_HARNESS)
    out = json.loads(subprocess.run([NODE, str(h), str(STATIC / "streetview.js")], capture_output=True, text=True, check=True,
                                    timeout=30).stdout)
    assert out["north"] == 0 and out["east"] == pytest.approx(90, abs=0.1)
    assert out["south"] == 180 and out["west"] == pytest.approx(270, abs=0.1)
    assert out["ne"] == pytest.approx(45, abs=0.2)
    # facing the building: the footprint the call's point is in, by its centroid; none under the point: the point
    assert out["face"]["lon"] == pytest.approx(-73.66 + 0.00017, abs=1e-6) and out["face"]["lat"] == pytest.approx(41.009, abs=1e-6)
    assert out["faceNone"] == {"lat": 41.009, "lon": -73.66} and out["faceEmpty"] == {"lat": 41.009, "lon": -73.66}
    assert out["faceMulti"] == out["face"]
    assert out["headPoint"] == pytest.approx(90, abs=0.2) and out["headBuilding"] == pytest.approx(90, abs=0.5)
    assert out["centroid"] == [1, 1] and out["inRing"] == [True, False]
    assert out["dates"] == ["Imagery Jun 2024", "Imagery Dec 2019", "Imagery Jun 2024", "", "", "", ""]
    # a key: on for everyone; none: a notice for an admin, nothing for anyone else
    assert out["modes"] == ["on", "on", "notice", "off", "off"]
    on, notice, off = out["items"]
    assert [i["label"] for i in on] == ["Street view here"] and not on[0].get("disabled")
    assert notice[0]["disabled"] is True and notice[0]["hint"] == "key not set"
    assert off == []
    assert out["url"] == "https://maps.googleapis.com/maps/api/js?key=AIza-k_1&v=weekly&loading=async&callback=__cb"
    assert out["radius"] == 50


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_the_offset_heading_faces_the_building_not_the_address_point(tmp_path):
    """A corner lot: the pano is on the side street, south of the address point; the footprint runs east of it. Facing
    the address point would look north up the side street; the centroid turns it towards the building."""
    h = tmp_path / "h.js"
    h.write_text(r"""
global.window = global;
global.document = { addEventListener() {}, createElement() { return {}; } };
global.addEventListener = () => {};
require(process.argv[2]);
const S = window.StreetView;
const P = { lat: 41.009, lon: -73.66 };
const sq = { type: "Polygon", coordinates: [[[-73.66 - 0.00001, 41.00899], [-73.66 + 0.0003, 41.00899],
  [-73.66 + 0.0003, 41.00915], [-73.66 - 0.00001, 41.00915], [-73.66 - 0.00001, 41.00899]]] };
const pano = { lat: 41.0089, lon: -73.66 };
console.log(JSON.stringify([S.bearing(pano, P), S.bearing(pano, S.facePoint(P, [sq]))]));
""")
    to_point, to_building = json.loads(subprocess.run([NODE, str(h), str(STATIC / "streetview.js")], capture_output=True,
                                                      text=True, check=True, timeout=30).stdout)
    assert to_point == 0
    assert 20 < to_building < 70                                              # north-east, into the building


# -- the map's gestures in node, on a small fake DOM: pick mode, the long press, Esc ------------------------------------------

GESTURES = r"""
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
class El {
  constructor(tag, cls = "") { this.tag = tag; this.className = cls; this.children = []; this.attrs = {}; this.style = {};
    this.parentNode = null; this.hidden = false; this.ls = {}; this.id = "";
    this.classList = { add() {}, remove() {}, toggle() {}, contains: () => false }; }
  set textContent(t) { this._t = t; } get textContent() { return this._t || ""; }
  append(...c) { for (const x of c) if (x && typeof x === "object") { x.parentNode = this; this.children.push(x); } }
  remove() { if (this.parentNode) { this.parentNode.children = this.parentNode.children.filter((c) => c !== this); this.parentNode = null; } }
  setAttribute(k, v) { this.attrs[k] = String(v); } getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  addEventListener(t, f) { (this.ls[t] = this.ls[t] || []).push(f); }
  contains(n) { for (let x = n; x; x = x.parentNode) if (x === this) return true; return false; }
  matches(sel) { const [tag, cls] = sel.includes(".") ? sel.split(".") : [sel, ""];
    return (!tag || this.tag === tag) && (!cls || (" " + this.className + " ").includes(" " + cls + " ")); }
  closest(sel) { for (let x = this; x; x = x.parentNode) if (x.matches && x.matches(sel)) return x; return null; }
  querySelector(sel) { for (const c of this.children) { if (c.matches(sel)) return c; const d = c.querySelector(sel); if (d) return d; } return null; }
  querySelectorAll(sel) { const out = []; for (const c of this.children) { if (c.matches(sel)) out.push(c); out.push(...c.querySelectorAll(sel)); } return out; }
  getClientRects() { for (let x = this; x; x = x.parentNode) if (x.hidden) return []; return this.parentNode ? [{}] : []; }
  get dataset() { return this._ds || (this._ds = {}); }
  focus() {} getBoundingClientRect() { return { left: 0, top: 0, width: 800, height: 600 }; }
  get offsetWidth() { return 100; } get offsetHeight() { return 40; }
}
const winLs = {};
global.window = global;
global.addEventListener = (t, f, cap) => { (winLs[t] = winLs[t] || []).push(f); };
const docLs = {};
global.document = { body: new El("body"), head: new El("head"), documentElement: { clientWidth: 1000 },
  createElement: (t) => new El(t), addEventListener: (t, f) => { (docLs[t] = docLs[t] || []).push(f); },
  querySelector: (sel) => document.body.querySelector(sel), querySelectorAll: (sel) => document.body.querySelectorAll(sel) };
const toasts = [];
global.UI = { toast: (t) => toasts.push(t), dialog: { isOpen: () => false, open() {}, close() {} } };
global.innerHeight = 800;
const OFF = process.argv[3] === "off";             // no key, not an admin: nothing to offer
global.fetch = async () => ({ ok: true, json: async () => (OFF ? { provider: "" } : { provider: "google", key: "k" }) });
let VIEW = "overview";
global.cad = { who: { enforced: false }, sel: 7, hooks: [] };
global.canDo = () => !OFF;
global.viewTab = () => VIEW;
const groups = [];
global.MapLayers = { addGroup(g) { groups.push(g); } };

function fakeMap(hostId) {
  const host = new El("div", "cm-host"); host.id = hostId || "";
  const container = new El("div", "cm-canvas"), cc = new El("div", "maplibregl-canvas-container");
  const canvas = new El("canvas", "maplibregl-canvas"); canvas.style.cursor = "grab";
  const marker = new El("div", "maplibregl-marker"), chip = new El("span", "cm-rig");
  marker.append(chip); cc.append(canvas, marker); container.append(cc); host.append(container);
  const ctrls = new El("div", "cm-ctrls"), layers = new El("button", "cm-btn sm"); ctrls.append(layers); host.append(ctrls);
  const ml = {};
  const map = { on(t, f) { (ml[t] = ml[t] || []).push(f); }, getCanvas: () => canvas, getCanvasContainer: () => cc,
    getContainer: () => container, unproject: ([x, y]) => ({ lat: 41 + y * 1e-5, lng: -73.66 + x * 1e-5 }),
    project: () => [0, 0], getStyle: () => ({ layers: [] }), queryRenderedFeatures: () => [] };
  const control = { map, host, btn: layers, focused: null };
  for (const g of groups) g.attach(control);
  return { map, ml, canvas, cc, marker, chip, ctrls, control, others: 0, btn: ctrls.children[1] };
}
// a click as the browser delivers it: the window's capturing listeners first, then the target's (the map's own)
function click(m, target, x = 50, y = 60) {
  const ev = { type: "click", target, clientX: x, clientY: y, stopped: false, dp: false,
    stopPropagation() { this.stopped = true; }, preventDefault() { this.dp = true; } };
  for (const f of winLs.click || []) { f(ev); if (ev.stopped) return ev; }
  m.others++;                                   // newcall-map clicked(), a pre-plan placement, a firehouse's rig list ...
  return ev;
}
function down(x, y) { for (const f of docLs.pointerdown || []) f({ clientX: x, clientY: y, target: document.body }); }
// a key as the browser delivers it: the window's capturing listeners, then the console's (ui.js UI.keys, document
// bubble -> cad.js escapeView: in new-call mode, #new-cancel, the call being typed discarded)
const page = { newCall: true, discarded: false };
function key(k, prevented = false) {
  const ev = { key: k, defaultPrevented: prevented, stopped: false, preventDefault() { this.defaultPrevented = true; this.dp = true; },
               stopImmediatePropagation() { this.stopped = true; }, stopPropagation() { this.stopped = true; } };
  for (const f of winLs.keydown || []) { f(ev); if (ev.stopped) return ev; }
  if (k === "Escape" && page.newCall) page.discarded = true;
  return ev;
}
const touch = (el, t, x = 50, y = 60) => { for (const f of el.ls[t] || []) f({ target: el === undefined ? null : el._t || el,
  touches: t === "touchend" ? [] : [{ clientX: x, clientY: y }] }); };
function touchOn(m, target, t) { for (const f of m.cc.ls[t] || []) f({ target, touches: t === "touchend" ? [] : [{ clientX: 50, clientY: 60 }] }); }
const menus = () => document.body.children.filter((c) => c.matches(".stv-menu"));
// a right-click as the browser sends it: contextmenu on the map's canvas container (a trackpad's two-finger click, Ctrl-click,
// Android's long press); MapLibre's own map event is never used (it is dropped when the map moves during the press)
function rightClick(m, x, y, target) {
  const ev = { type: "contextmenu", target: target || m.canvas, clientX: x, clientY: y, button: 2, dp: false, preventDefault() { this.dp = true; } };
  for (const f of m.cc.ls.contextmenu || []) f(ev);
  return ev;
}

(async () => {
  require(process.argv[2]);
  const S = window.StreetView, out = {};
  const m = fakeMap();
  await sleep(20);                                  // the key arrives
  if (OFF) {                                         // the browser's own menu, untouched
    const ev = rightClick(m, 200, 100);
    console.log(JSON.stringify({ menus: menus().length, prevented: ev.dp }));
    process.exit(0);
  }
  out.btnShown = !m.btn.hidden;
  // pick mode: the armed click is the pick, nobody else's; the cursor as it was before
  m.btn.ls.click[0]({ stopPropagation() {} });
  out.armed = m.btn.attrs["aria-pressed"]; out.cursorArmed = m.canvas.style.cursor;
  down(50, 60); const ev = click(m, m.canvas, 50, 60);
  out.pick = { swallowed: ev.stopped && ev.dp, others: m.others, at: S.lastAt(), pressed: m.btn.attrs["aria-pressed"],
               cursor: m.canvas.style.cursor };
  // a pan while armed (moved between down and up) is not a pick
  m.btn.ls.click[0]({ stopPropagation() {} });
  down(10, 10); const pan = click(m, m.canvas, 100, 100);
  out.pan = { taken: pan.stopped, pressed: m.btn.attrs["aria-pressed"] };
  // a rig chip (a marker) on the armed map is the pick too, not the rig's click
  down(5, 5); const onChip = click(m, m.chip, 5, 5);
  out.chip = { taken: onChip.stopped, pressed: m.btn.attrs["aria-pressed"] };
  // Esc: one already taken (#464's alignment, a dialog) leaves the pick alone; a free one ends it
  m.btn.ls.click[0]({ stopPropagation() {} });
  key("Escape", true); out.escTaken = m.btn.attrs["aria-pressed"];
  page.discarded = false;
  const e2 = key("Escape"); out.escFree = [m.btn.attrs["aria-pressed"], !!e2.dp, page.discarded];
  const e3 = key("Escape"); out.escUnarmed = page.discarded;           // not armed: the console's Esc as ever
  page.discarded = false;
  // a change of view (cad.js render hooks) or of the hash ends it
  m.btn.ls.click[0]({ stopPropagation() {} });
  VIEW = "radio"; for (const f of cad.hooks) f(); out.viewChange = m.btn.attrs["aria-pressed"]; VIEW = "overview";
  m.btn.ls.click[0]({ stopPropagation() {} });
  for (const f of winLs.hashchange || []) f({}); out.hashChange = m.btn.attrs["aria-pressed"];
  // never while the pre-plan editor places a point
  const form = new El("form", "pp-form card"); document.body.append(form);
  m.btn.ls.click[0]({ stopPropagation() {} }); out.whileEditing = [m.btn.attrs["aria-pressed"], toasts.slice(-1)[0]];
  form.hidden = true;                                                 // a form left hidden on the page is no edit
  m.btn.ls.click[0]({ stopPropagation() {} }); out.hiddenForm = m.btn.attrs["aria-pressed"];
  key("Escape"); form.remove();
  document.body.dataset.ppEditing = "1";                              // the editor's own signal, when it gives one
  m.btn.ls.click[0]({ stopPropagation() {} }); out.signal = m.btn.attrs["aria-pressed"];
  delete document.body.dataset.ppEditing; page.discarded = false;
  // the new call's map: no button without a call, never armed
  const nc = fakeMap("nc-map"); await sleep(5); for (const f of cad.hooks) f();
  out.newCall = { hidden: nc.btn.hidden };
  nc.btn.ls.click[0]({ stopPropagation() {} }); out.newCall.pressed = nc.btn.attrs["aria-pressed"];
  down(50, 60); const ncClick = click(nc, nc.canvas); out.newCall.mapGotIt = !ncClick.stopped && nc.others === 1;
  // the long press: a menu; the lift's click swallowed, the next one not
  touchOn(m, m.canvas, "touchstart"); await sleep(S.LONG_MS + 100);
  out.lpMenus = menus().length;
  const first = menus()[0];
  out.lpAt = [first.style.left, first.style.top];                    // beside the finger (50, 60), not under it
  // the lift lands on the item: no press began on the menu, so it does nothing; a real tap on it does
  const item = first.querySelector(".menu-item");
  const lastBefore = S.lastAt();
  item.ls.click[0]({ detail: 1, stopPropagation() {} });
  out.liftOnItem = menus().length === 1 && S.lastAt() === lastBefore;
  // Android's contextmenu for the same press: no second menu
  rightClick(m, 50, 60);
  out.lpOnce = menus().length === 1 && menus()[0] === first;
  touchOn(m, m.canvas, "touchend");
  const before = m.others; const lift = click(m, m.canvas);
  out.lift = { swallowed: lift.stopped, others: m.others - before };
  const later = click(m, m.canvas); out.nextClick = !later.stopped;
  for (const f of docLs.pointerdown || []) f({ clientX: 61, clientY: 21, target: item });
  item.ls.click[0]({ detail: 1, stopPropagation() {} });
  out.tapOnItem = menus().length === 0 && S.lastAt() !== lastBefore;
  first.remove();
  // a long press on a mark (a rig, a dragged pre-plan point): nothing
  await sleep(900);
  touchOn(m, m.chip, "touchstart"); await sleep(S.LONG_MS + 100);
  out.onMarker = menus().length;
  touchOn(m, m.chip, "touchend");
  // a right-click: a menu at the pointer, the browser's own menu kept away; its item opens the viewer at that point
  await sleep(900);
  const rc = rightClick(m, 200, 100);
  out.rc = { menus: menus().length, prevented: rc.dp, at: menus()[0] && [menus()[0].style.left, menus()[0].style.top],
             mapEvent: !!(m.ml.contextmenu && m.ml.contextmenu.length) };
  const rcItem = menus()[0].querySelector(".menu-item");
  for (const f of docLs.pointerdown || []) f({ clientX: 201, clientY: 101, target: rcItem });
  rcItem.ls.click[0]({ detail: 1, stopPropagation() {} });
  out.rc.opened = menus().length === 0 ? S.lastAt() : null;
  // Esc with the menu open over a dialog (the Large map): the menu closes, the dialog's own Esc never runs
  global.UI.dialog.isOpen = () => true; page.discarded = false;
  rightClick(m, 200, 100);
  const escOver = key("Escape");
  out.escOverDialog = { menus: menus().length, taken: escOver.stopped && !!escOver.dp, consoleEsc: page.discarded };
  const escNoMenu = key("Escape");                                    // no menu: the dialog's, untouched
  out.escOverDialog.thenDialogs = !escNoMenu.stopped;
  global.UI.dialog.isOpen = () => false; page.discarded = false;
  // focus leaving the menu (Tab into the dialog's trap) closes it; a blur to nowhere (Safari's click) does not
  rightClick(m, 200, 100);
  const fm = menus()[0];
  for (const f of fm.ls.focusout || []) f({ relatedTarget: null });
  out.blurNowhere = menus().length;
  for (const f of fm.ls.focusout || []) f({ relatedTarget: fm.querySelector(".menu-item") });
  out.focusInside = menus().length;
  for (const f of fm.ls.focusout || []) f({ relatedTarget: new El("button") });
  out.focusAway = menus().length;
  // a right-click on a mark (a rig, a dragged pre-plan point): no menu, the browser's as ever, like the long press
  const onMark = rightClick(m, 5, 5, m.chip);
  out.rcMarker = { menus: menus().length, prevented: onMark.dp };
  console.log(JSON.stringify(out));
  process.exit(0);
})();
"""


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_pick_mode_long_press_and_esc_on_a_fake_page(tmp_path):
    h = tmp_path / "g.js"
    h.write_text(GESTURES)
    r = subprocess.run([NODE, str(h), str(STATIC / "streetview.js")], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["btnShown"] is True
    assert out["armed"] == "true" and out["cursorArmed"] == "crosshair"
    p = out["pick"]
    assert p["swallowed"] and p["others"] == 0                               # nobody else saw the click
    assert p["at"] == {"lat": pytest.approx(41 + 60e-5), "lon": pytest.approx(-73.66 + 50e-5)}
    assert p["pressed"] == "false" and p["cursor"] == "grab"                 # the cursor it had, not ""
    assert out["pan"] == {"taken": False, "pressed": "true"}
    assert out["chip"] == {"taken": True, "pressed": "false"}
    assert out["escTaken"] == "true"
    assert out["escFree"] == ["false", True, False]                          # disarmed; the new call kept
    assert out["escUnarmed"] is True                                         # not armed: the console's Esc as before
    assert out["viewChange"] == "false" and out["hashChange"] == "false"
    assert out["whileEditing"] == ["false", "Finish the pre-plan edit first"]
    assert out["hiddenForm"] == "true" and out["signal"] == "false"
    assert out["newCall"] == {"hidden": True, "pressed": "false", "mapGotIt": True}
    assert out["lpMenus"] == 1 and out["lpOnce"] is True
    assert out["lpAt"] != ["50px", "60px"] and out["lpAt"][0] == "60px"      # 10 px right of the finger
    assert out["liftOnItem"] is True and out["tapOnItem"] is True
    assert out["lift"] == {"swallowed": True, "others": 0} and out["nextClick"] is True
    assert out["onMarker"] == 0
    rc = out["rc"]
    assert rc["menus"] == 1 and rc["prevented"] is True and rc["at"] == ["200px", "100px"]
    assert rc["mapEvent"] is False                                           # not MapLibre's delayed, droppable event
    assert rc["opened"] == {"lat": pytest.approx(41 + 100e-5), "lon": pytest.approx(-73.66 + 200e-5)}
    assert out["escOverDialog"] == {"menus": 0, "taken": True, "consoleEsc": False, "thenDialogs": True}
    assert out["blurNowhere"] == 1 and out["focusInside"] == 1 and out["focusAway"] == 0
    assert out["rcMarker"] == {"menus": 0, "prevented": False}


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_with_nothing_to_offer_a_right_click_keeps_the_browsers_menu(tmp_path):
    h = tmp_path / "g.js"
    h.write_text(GESTURES)
    r = subprocess.run([NODE, str(h), str(STATIC / "streetview.js"), "off"], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == {"menus": 0, "prevented": False}


def test_googles_logo_and_attribution_are_never_covered():
    """Google's SDK draws its logo and attribution along the panorama's bottom edge: nothing of ours may sit over it."""
    css = (STATIC / "cadmap.css").read_text()
    phone = css[css.index("@media (max-width: 1100px), (pointer: coarse)", css.index(".stv-target")):]
    rule = phone[phone.index(".stv-map {"):phone.index("}", phone.index(".stv-map {"))]
    assert "inset-block: var(--s-3) auto" in rule      # the inset map hangs from the top, not the bottom
    assert "auto var(--s-3)" not in rule
    wide = css[css.index(".stv-body {"):css.index("}", css.index(".stv-body {"))]
    assert "grid-template-columns" in wide             # wide: the map is its own column beside the panorama
    assert "gm-style" not in css                       # and nothing restyles or hides Google's own markup


def test_the_menu_shows_over_the_large_map_dialog():
    """The menu is appended to the page: over every overlay (the Large map is a dialog), never under its scrim."""
    css = (STATIC / "cadmap.css").read_text()
    rule = css[css.index(".stv-menu {"):css.index("}", css.index(".stv-menu {"))]
    assert re.search(r"z-index:\s*calc\(var\(--z-overlay\) \+ 1\)", rule), rule
    tokens = (STATIC / "style.css").read_text()
    z = {k: int(v) for k, v in re.findall(r"--z-(overlay|popover):\s*(\d+)", tokens)}
    assert z["overlay"] > z["popover"]                 # why the plain popover layer is not enough


def test_the_pre_plan_editor_is_still_seen_by_its_form():
    """streetview.js knows the editor is on by its signal when it gives one, else by a pre-plan form showing: preplan.js
    edit() (gone on cancelEdit) and #464's documents (preplan-docs.js: its upload form and the floor plan's alignment)."""
    pp = (STATIC / "preplan.js").read_text()
    assert 'const f = el("form", "pp-form card");' in pp
    assert "if (e.host && e.host.firstChild === e.form) { e.host.replaceChildren(); show(e.host, false); }" in pp
    docs = STATIC / "preplan-docs.js"
    if docs.exists():                                                       # #464, once merged
        assert docs.read_text().count('el("form", "pp-form card")') >= 1
    sv = (STATIC / "streetview.js").read_text()
    assert 'document.querySelectorAll("form.pp-form")' in sv and "f.getClientRects().length" in sv
    assert "Preplan.editing()" in sv and "dataset.ppEditing" in sv
    assert '$("#nc-map")' in (STATIC / "newcall-map.js").read_text()          # the new call's map, by its host


# -- the endpoint behind Cloudflare Access, and on a station ------------------------------------------------------------------

def test_behind_access_a_viewer_gets_the_key_and_nobody_unsigned_does(tmp_path, keys, jwks):
    from tests.test_access import AUD, TEAM, jwt
    from tests.test_cloud import HubRun, hub_cfg
    from tests.test_roles import VAL, people
    h = HubRun(hub_cfg(tmp_path, cloud_access_team=TEAM, cloud_access_aud=AUD, streetview_google_key=KEY))
    try:
        h.server.access.certs_url = jwks.url
        h.server.access.log = lambda m: None
        people(h.app.cad)
        code, body = _http(h.url + "/api/cad/streetview")
        assert code == 401 and KEY not in json.dumps(body if isinstance(body, dict) else {"raw": body.decode()})
        code, body = _http(h.url + "/api/cad/streetview", {"Cf-Access-Jwt-Assertion": jwt(keys[0], email=VAL)})
        assert code == 200 and body == {"provider": "google", "key": KEY}      # a viewer looks at the map too
    finally:
        h.close()


def test_a_station_refuses_it_like_the_rest_of_the_cad(tmp_path):
    from tests.test_station_page import raw, serve, station_app
    app = station_app(tmp_path)
    server, port = serve(app)
    try:
        code, _, body = raw(port, "/api/cad/streetview")
        assert code == 409 and "the CAD is on the hub" in json.loads(body)["error"]
    finally:
        server.shutdown()
        app.stop()


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_a_bearing_stays_in_0_to_359(tmp_path):
    h = tmp_path / "d.js"
    h.write_text(r"""
global.window = global;
global.document = { addEventListener() {}, createElement() { return {}; } };
global.addEventListener = () => {};
require(process.argv[2]);
const S = window.StreetView;
const near = S.bearing({ lat: 41.0, lon: -73.66 }, { lat: 41.001, lon: -73.66 - 1e-9 });   // a hair west of north
console.log(JSON.stringify({ near }));
""")
    out = json.loads(subprocess.run([NODE, str(h), str(STATIC / "streetview.js")], capture_output=True, text=True, check=True,
                                    timeout=30).stdout)
    assert 0 <= out["near"] < 360 and out["near"] in (0, 359.9)


# -- the month's limit: the hub counts panoramas opened, and says no past [streetview] monthly_limit ----------------------

def open_one(api, email=None):
    code, raw, _ = api.post("/api/cad/streetview/open", b"{}", Identity(email=email) if email else None)
    return code, json.loads(raw)


def test_the_limit_comes_from_the_config_and_defaults_to_4500(tmp_path, monkeypatch):
    monkeypatch.delenv("SIZEUP_GOOGLE_MAPS_KEY", raising=False)
    p = tmp_path / "c.toml"
    p.write_text("")
    assert config_mod.load(p).streetview_monthly_limit == 4500
    p.write_text("[streetview]\nmonthly_limit = 0\n")
    assert config_mod.load(p).streetview_monthly_limit == 0
    assert Cad.from_config(config_mod.load(p)).s.streetview_limit == 0
    for bad in ("-1", "1000001", '"many"', "true", "12.5"):
        p.write_text(f"[streetview]\nmonthly_limit = {bad}\n")
        with pytest.raises(config_mod.ConfigError, match="monthly_limit"):
            config_mod.load(p)


def test_opens_are_counted_and_refused_at_the_limit():
    api = CadApi(make_cad(streetview_key=KEY, streetview_limit=3))
    assert [open_one(api)[1]["ok"] for _ in range(3)] == [True, True, True]
    code, out = open_one(api)
    assert code == 200 and out == {"ok": False, "why": "limit", "used": 3, "limit": 3}
    assert open_one(api)[1]["used"] == 3                      # a refusal counts nothing


def test_no_limit_counts_but_never_refuses():
    api = CadApi(make_cad(streetview_key=KEY, streetview_limit=0))
    assert all(open_one(api)[1]["ok"] for _ in range(50))
    assert open_one(api)[1]["used"] == 51


def test_the_count_starts_over_each_month_pacific_time():
    now = [1_785_000_000.0]                                    # mid July 2026
    api = CadApi(make_cad(clock=lambda: now[0], streetview_key=KEY, streetview_limit=2))
    open_one(api), open_one(api)
    assert open_one(api)[1]["ok"] is False
    now[0] += 40 * 86400                                       # into the next month
    assert open_one(api)[1] == {"ok": True, "used": 1, "limit": 2}


def test_the_month_turns_at_midnight_pacific_not_utc():
    from datetime import datetime, timezone
    at = lambda s: datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp()   # noqa: E731
    now = [at("2026-08-01T05:00:00")]                          # 22:00 on Jul 31 in Pacific: still July
    cad = make_cad(clock=lambda: now[0], streetview_key=KEY, streetview_limit=1)
    api = CadApi(cad)
    assert open_one(api)[1]["ok"] is True and open_one(api)[1]["ok"] is False
    now[0] = at("2026-08-01T08:00:00")                         # 01:00 Aug 1 in Pacific: a new month
    assert open_one(api)[1]["ok"] is True


def test_no_key_means_nothing_is_counted():
    api = CadApi(make_cad())
    code, out = open_one(api)
    assert code == 200 and out["ok"] is False and out["why"] == "off" and out["used"] == 0


def test_a_store_that_cannot_write_is_a_no_and_says_so_without_the_key():
    logged = []
    cad = make_cad(streetview_key=KEY, streetview_limit=10)
    cad.log = logged.append
    cad.store.counter_take = lambda *a: (_ for _ in ()).throw(RuntimeError("disk full " + KEY))
    code, out = CadApi(cad).post("/api/cad/streetview/open", b"{}")[:2]
    assert code == 200 and json.loads(out)["ok"] is False and json.loads(out)["why"] == "unavailable"
    assert logged and all(KEY not in m for m in logged)


def test_a_fenced_hub_counts_nothing_and_refuses(tmp_path):
    from sizeup.fence import FencedWrite
    cad = make_cad(tmp_path, streetview_key=KEY, streetview_limit=10)
    api = CadApi(cad)
    assert open_one(api)[1]["ok"] is True
    cad.store.may_write = lambda: False                         # the hub lost its lock
    out = open_one(api)[1]
    assert out["ok"] is False and out["why"] == "unavailable"
    cad.store.may_write = lambda: True
    assert open_one(api)[1]["used"] == 2                        # still the one that was counted, plus this
    assert FencedWrite                                          # (the exception class a fenced write raises)


def test_two_requests_never_take_the_last_one():
    api = CadApi(make_cad(streetview_key=KEY, streetview_limit=20))
    got, lock = [], threading.Lock()

    def go():
        ok = open_one(api)[1]["ok"]
        with lock:
            got.append(ok)
    ts = [threading.Thread(target=go) for _ in range(60)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert got.count(True) == 20 and got.count(False) == 40


def test_any_signed_in_viewer_may_open_one_but_nobody_unsigned_behind_access(tmp_path, keys, jwks):
    from tests.test_access import AUD, TEAM, jwt
    from tests.test_cloud import HubRun, hub_cfg
    from tests.test_roles import VAL, people
    h = HubRun(hub_cfg(tmp_path, cloud_access_team=TEAM, cloud_access_aud=AUD, streetview_google_key=KEY))
    try:
        h.server.access.certs_url = jwks.url
        h.server.access.log = lambda m: None
        people(h.app.cad)
        req = urllib.request.Request(h.url + "/api/cad/streetview/open", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json", "Origin": h.url})
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        assert e.value.code == 401
        req.add_header("Cf-Access-Jwt-Assertion", jwt(keys[0], email=VAL))
        with urllib.request.urlopen(req) as r:                  # a viewer may look at street view too
            assert r.status == 200 and json.loads(r.read())["ok"] is True
    finally:
        h.close()


def test_the_page_asks_before_the_first_panorama_and_never_for_a_move():
    js = (STATIC / "streetview.js").read_text()
    assert js.count("/api/cad/streetview/open") >= 1
    show = js[js.index("    show(pano, heading) {"):js.index("    panoMoved() {")]
    assert show.index("takeLease()") < show.index("new this.lib.StreetViewPanorama(")    # asked, then made
    assert "takeLease()" not in js[js.index("    panoMoved() {"):]                       # never on a move or a jump
    assert "Street view: monthly limit reached" in js
    assert "if (!l.ok)" in show                                                           # a no makes no panorama
