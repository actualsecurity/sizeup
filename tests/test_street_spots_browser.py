"""Rigs on location parked on the street, in a real browser (sizeup/cad/streetspot.py, static/streetpark.js).

An invented call at an invented corner (Sample Street and Example Avenue, on test_rig_routes.py's grid) with a tower
ladder, a rescue and a chief's car on location. The page's own map has no tiles here, so the test draws the invented
streets and the building itself. SIZEUP_SHOTS=<dir> keeps the screenshots (before: without streetpark.js)."""

import os
import threading

import pytest

from sizeup.cad.api import CadApi
from sizeup.cad.routes import Routes
from sizeup.cad.service import Cad, Settings
from sizeup.web.server import WebServer

from tests.test_rig_routes import Ways, at

OP = {"operator": "Lt. Example"}


def test_on_location_rigs_park_on_the_street_and_stay_there_zoomed_out():
    sync_api = pytest.importorskip("playwright.sync_api", reason="needs Playwright")
    w = Ways()
    streets = {"Sample Street": [at(i, 0) for i in range(9)], "Example Avenue": [at(4, j) for j in range(-3, 4)]}
    for name, pts in streets.items():
        w.add(pts, name=name)
    g = w.graph()
    c = Cad(Settings(), log=lambda m: None)
    c.routes = Routes(lambda: g, lambda: c.eta, lambda: [], lambda: c.firehouses, log=lambda m: None,
                      spawn=lambda fn: fn())
    pin = at(3.8, 0.22)
    iid = c.store.create_incident(type="STRU", address="12 Sample St", lat=pin[1], lon=pin[0])
    ids = {u["name"]: u["id"] for u in c.store.units()}
    c.dispatch(iid, {"unit_ids": [ids[n] for n in ("TL2", "R40", "2391")], **OP})
    for name in ("TL2", "R40", "2391"):
        c.unit_status(ids[name], {"status": "OL", **OP})
    scene = {"timezone": "America/New_York", "home": {"center": [pin[1], pin[0]], "zoom": 16.3},
             "glyphs": "https://tiles.openfreemap.org/fonts/{fontstack}/{range}.pbf"}
    ws = WebServer("127.0.0.1", 0, scene, lambda: {"time": 0}, lambda cid: None, cad=CadApi(c))
    threading.Thread(target=ws.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{ws.httpd.server_address[1]}"
    shots = os.environ.get("SIZEUP_SHOTS", "")
    pw = sync_api.sync_playwright().start()
    try:
        browser = pw.chromium.launch()
    except Exception as e:  # noqa: BLE001
        pw.stop()
        ws.shutdown()
        pytest.skip(f"no Chromium for Playwright: {str(e).splitlines()[0]}")
    dx, dy = 0.00012, 0.00008
    ring = [[pin[0] + a * dx, pin[1] + b * dy] for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1), (-1, -1))]
    feats = [{"type": "Feature", "properties": {}, "geometry": {"type": "LineString", "coordinates": p}} for p in streets.values()]
    ground = """([feats, ring]) => { const m = window.testMap;
        m.addSource("t-roads", { type: "geojson", data: { type: "FeatureCollection", features: feats } });
        m.addSource("t-bldg", { type: "geojson", data: { type: "Feature", properties: {}, geometry: { type: "Polygon", coordinates: [ring] } } });
        const under = m.getLayer("cm-lines") ? "cm-lines" : undefined;
        m.addLayer({ id: "t-roads", type: "line", source: "t-roads", paint: { "line-color": "#5b6675",
                     "line-width": ["interpolate", ["exponential", 2], ["zoom"], 14, 3, 18, 40] } }, under);
        m.addLayer({ id: "t-bldg", type: "fill", source: "t-bldg", paint: { "fill-color": "#8b93a0", "fill-opacity": 0.6 } }, under); }"""
    try:
        for label in ("before", "after"):
            pg = browser.new_page(viewport={"width": 1200, "height": 850})
            pg.set_default_timeout(15000)
            pg.route(lambda url: not url.startswith(base), lambda route: route.abort())
            if label == "before":
                pg.route("**/streetpark.js*", lambda route: route.fulfill(body="", content_type="text/javascript"))
            # the maps the page makes, kept so the test can draw its streets on them and move them
            pg.add_init_script("""addEventListener("DOMContentLoaded", () => { const M = window.maplibregl;
                if (!M || !window.CadMap) return; const u = CadMap.RigMap.prototype.update;
                CadMap.RigMap.prototype.update = function (...a) { if (this.map.getContainer().closest("#d-map")) window.testRig = this;
                  return u.apply(this, a); }; }, { once: true });""")
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(base + "/cad")
            pg.fill("#operator", "JD")
            pg.wait_for_function("""() => typeof cad !== "undefined" && cad.state && cad.state.incidents.length""")
            pg.evaluate(f"() => selectIncident({iid})")
            pg.wait_for_function("() => window.testRig && testRig.layer.ready && ['TL2', 'R40', '2391'].every((u) => testRig.layer.chips.has(u))")
            pg.evaluate("() => { window.testMap = testRig.map; }")
            pg.evaluate(ground, [feats, ring])

            def look(zoom):
                pg.evaluate("([c, z]) => testMap.jumpTo({ center: c, zoom: z })", [at(3.7, 0.05), zoom])
                pg.wait_for_timeout(1700)                       # (the glide to a new place)
                return pg.evaluate("""() => [...testRig.layer.chips].filter(([u]) => ['TL2', 'R40', '2391'].includes(u)).map(([unit, r]) => ({ unit,
                    ll: r.marker.getLngLat().toArray(), spot: !!r.m.spot, title: r.el.title,
                    box: r.veh.getBoundingClientRect().toJSON(), lbl: r.lbl.getBoundingClientRect().toJSON() }))""")

            close = look(16.6)
            if shots:
                pg.locator("#d-map").screenshot(path=os.path.join(shots, f"{label}.png"))
            focus = look(16.3)
            if shots:
                pg.locator("#d-map").screenshot(path=os.path.join(shots, f"{label}-z16.png"))
            far = look(14.0)
            if shots:
                pg.locator("#d-map").screenshot(path=os.path.join(shots, f"{label}-zoomed-out.png"))
            again = look(16.6)
            assert errors == []
            pg.close()
            if label == "before":
                assert not any(r["spot"] for r in close)
                continue
            for got in (close, focus, again):
                assert all(r["spot"] for r in got)
                for r in got:
                    assert abs(r["ll"][1] - at(0, 0)[1]) * 110_574 < 2.5              # on Sample Street
                    assert "Parking spot estimated, not a real position" in r["title"]
                for i, a in enumerate(got):
                    for b in got[i + 1:]:
                        p, q = a["box"], b["box"]
                        assert p["right"] <= q["left"] + 0.5 or q["right"] <= p["left"] + 0.5, (a["unit"], b["unit"])
            assert [r["ll"] for r in again] == [r["ll"] for r in close]
            assert all(r["spot"] for r in far)                                    # #1752: never aside on a zoom out
            for r in far:
                assert abs(r["ll"][1] - at(0, 0)[1]) * 110_574 < 2.5
    finally:
        browser.close()
        pw.stop()
        ws.shutdown()
