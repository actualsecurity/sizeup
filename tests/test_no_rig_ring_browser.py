"""No mark covers another, a drawn rig or the call's pin (#1752), measured on the page in a real browser.

An invented call with live, estimated and stale rigs all at its one point (no road graph: nothing spreads them), on the
console and the wall board, close in and far out. SIZEUP_SHOTS=<dir> keeps a picture of each."""

import itertools
import os
import re
import threading

import pytest

from sizeup.cad.api import CadApi
from sizeup.cad.mapview import POSITION_STALE_S
from sizeup.cad.service import Cad, Settings
from sizeup.web.server import WebServer

from tests.test_rig_routes import at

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
MEASURE = r"""() => {
  const root = window.testRig.map.getContainer(), out = [];
  const box = (e) => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width && s.display !== "none" && s.visibility !== "hidden" ? [r.left, r.top, r.right, r.bottom] : null; };
  const add = (kind, e, who, text) => { const b = box(e); if (b) out.push({ kind, who, text, b }); };
  root.querySelectorAll(".cm-group").forEach((e, i) => add("mark", e, "m" + i, e.textContent.replace(/\s+/g, " ").trim()));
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
        c._feed_position({"unit": name, "lat": pin[1], "lon": pin[0], "speed": 0.0, "source": "test",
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
        pg.add_init_script("""addEventListener("DOMContentLoaded", () => { if (!window.CadMap) return; const u = CadMap.RigMap.prototype.update;
            CadMap.RigMap.prototype.update = function (...a) { const c = this.map.getContainer(); if (c.offsetParent) window.testRig = this; return u.apply(this, a); }; }, { once: true });""")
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
