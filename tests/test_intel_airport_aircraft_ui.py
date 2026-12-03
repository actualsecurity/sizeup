"""More info of an airport intel event in a browser (static/prealert-info.js, aircraft.js Spot): "Aircraft not
identified" with the aircraft near HPN then and a Pick that attaches one; a live event's map with its trail and the
aircraft drawn as the main map draws it, followed as new fixes come in.

In headless Chromium against a real WebServer and CAD (skipped where Playwright isn't installed, as on CI). Invented
aircraft only (hex e0e0e1.., N123SA). SIZEUP_SHOTS=<dir> saves screenshots."""

from __future__ import annotations

import json
import time

import pytest

from sizeup.aircraft import ARP
from sizeup.intel import airport as air
from tests.test_intel_airport import CALL
from tests.test_intel_airport_aircraft import HX1, HX2, NM_LAT, NO_CALLSIGN, FakeLayer, flying, pic
from tests.test_reminders_ui import shot, site  # noqa: F401 - fixtures

# the hub's scene as its config gives it (the test server has no [map]): a home round HPN, glyphs never fetched
SCENE = {"timezone": "America/New_York", "home": {"center": [ARP[1], ARP[0] - 0.03], "zoom": 11.5,
                                                  "bounds": [-73.78, 40.98, -73.63, 41.1]},
         "glyphs": "http://127.0.0.1:9/{fontstack}/{range}.pbf", "firehouses": [], "categories": {}}


def page(browser, site):  # noqa: F811
    pg = browser.new_context(viewport={"width": 1600, "height": 1000}, color_scheme="dark").new_page()
    pg.set_default_timeout(15000)
    pg.route(lambda url: not url.startswith(site.base), lambda route: route.abort())         # nothing off this machine
    pg.route(site.base + "/api/scene", lambda route: route.fulfill(status=200, body=json.dumps(SCENE),
                                                                    content_type="application/json"))
    for path in ("roads", "weather"):
        pg.route(f"**/api/cad/{path}*", lambda route: route.fulfill(status=200, body="{}", content_type="application/json"))
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.goto(site.base + "/cad")
    pg.wait_for_function("typeof cad !== \"undefined\" && cad.state && cad.scene && cad.scene.home")
    return pg


@pytest.fixture(scope="module")
def browser():
    """Chromium with WebGL (SwiftShader), as tests/test_intel_map.py: More info's map is drawn."""
    sync_api = pytest.importorskip("playwright.sync_api", reason="needs Playwright (pip install playwright; playwright install chromium)")
    with sync_api.sync_playwright() as pw:
        try:
            b = pw.chromium.launch(args=["--use-gl=swiftshader", "--enable-unsafe-swiftshader"])
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no Chromium for Playwright: {str(e).splitlines()[0]}")
        yield b
        b.close()


def airport(site, planes, ly):  # noqa: F811
    cad = site.cad
    cad.intel.airport = air.AirportContext(aircraft=lambda: list(planes), clock=cad.clock, layer=lambda: ly)
    cad.settings._commit([("intel", "airport_prealerts", "intel")], "test", [("system", "intel/test", None, "test")])
    cad.intel.reload()


def heard(cad, tid, text, at):
    cad.comms.record({"id": tid, "start": at, "end": at + 3, "source": "HPN Tower", "source_key": "air:HPN Tower",
                      "system": "airband", "group": "Airband", "service": "air", "unit": "", "text": text,
                      "status": "done", "model": "whisper"})
    cad.intel.consider(tid)
    cad.intel.drain()
    [ev] = [e for e in cad.intel.events.open_events() if e.pack == "airport" and tid in e.traffic_ids]
    return ev


def more_info(pg, eid):
    pg.evaluate(f"location.hash = '#prealert/intel/{eid}'")
    pg.wait_for_selector("#pi-aircraft:not([hidden])")


def test_not_identified_lists_the_aircraft_then_and_a_pick_attaches_one(site, browser):  # noqa: F811
    now = time.time()
    planes = [pic(HX1, "N123SA", "arriving", -2.0, pos_at=now), pic(HX2, "N456SA", "departing", 1.0, pos_at=now)]
    ly = FakeLayer()
    flying(ly, HX1, now - 90, now, lat0=ARP[0] - 3 * NM_LAT)
    ly.now[HX1] = {**planes[0], "cs": "N123SA", "tracked": True, "in_radius": True}
    airport(site, planes, ly)
    ev = heard(site.cad, "u1-t0", NO_CALLSIGN, now - 5)
    pg = page(browser, site)
    more_info(pg, ev.id)
    sec = pg.locator("#pi-aircraft")
    assert sec.locator(".pi-unid").inner_text() == "Aircraft not identified"
    rows = sec.locator(".pi-cand")
    assert rows.count() == 2 and rows.nth(0).inner_text().startswith("N456SA")
    shot(pg, "airport-not-identified", ".pi-view")
    rows.nth(1).locator("button").click()                            # N123SA: picked
    pg.wait_for_function("document.querySelector('#pi-aircraft').textContent.includes('picked')")
    assert site.cad.intel.events.get(ev.id).aircraft["hex"] == HX1
    pg.wait_for_selector("#pi-mapbox:not([hidden])")
    pg.wait_for_timeout(800)
    shot(pg, "airport-picked", ".pi-view")
    assert not pg.errors, pg.errors


def test_a_live_events_map_follows_its_aircraft(site, browser):  # noqa: F811
    now = time.time()
    p = pic(HX1, "N123SA", "arriving", -3.0, pos_at=now)
    ly = FakeLayer()
    flying(ly, HX1, now - 120, now, lat0=ARP[0] - 5 * NM_LAT, dlat=0.0008)
    ly.now[HX1] = {**p, "cs": "N123SA", "lat": round(ARP[0] - 3 * NM_LAT, 5), "tracked": True, "in_radius": True}
    airport(site, [p], ly)
    ev = heard(site.cad, "u2-t0", f"tower, {CALL}, mayday mayday, engine failure", now - 5)
    site.cad.intel.air_tick(now)
    pg = page(browser, site)
    more_info(pg, ev.id)
    pg.wait_for_function("document.querySelector('#pi-aircraft').textContent.includes('Live')")
    assert "Then" in pg.locator("#pi-aircraft").inner_text()
    ly.now[HX1] = {**ly.now[HX1], "lat": round(ARP[0] - 2 * NM_LAT, 5)}       # it moves on: the page reads it again
    flying(ly, HX1, now + 5, now + 20, lat0=ARP[0] - 2.5 * NM_LAT)
    pg.wait_for_timeout(2600)
    reads = [u for u in pg.evaluate("performance.getEntriesByType('resource').map((r) => r.name)")
             if "/api/cad/intel/aircraft-trail" in u]
    assert len(reads) >= 2                                            # polled while live
    drawn = pg.evaluate("(() => { const c = document.querySelector('#pi-map canvas'); return !!c && c.width > 0; })()")
    assert drawn                                                      # its map, with the trail and the aircraft
    shot(pg, "airport-live", ".pi-view")
    assert not pg.errors, pg.errors
