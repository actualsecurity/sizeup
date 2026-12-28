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
            b = pw.chromium.launch(args=["--use-gl=swiftshader", "--enable-unsafe-swiftshader", "--disable-audio-output"])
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
    planes = [pic(HX1, "N123SA", "arriving", -2.0, pos_at=now), pic(HX2, "N123SB", "departing", 1.0, pos_at=now)]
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
    assert rows.count() == 2 and rows.nth(0).inner_text().startswith("N123SB")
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


def test_an_alerts_row_has_its_aircraft_on_the_intel_page(site, browser):  # noqa: F811
    """An alert level's row (#1463): which one to pick (More info), then its words, its trail on the page's map and on
    More info's, live."""
    now = time.time()
    cad = site.cad
    cad.comms.context_broadcast = True
    planes = [pic(HX1, "N123SA", "arriving", -3.0, pos_at=now, type="SR22"),
              pic(HX2, "N202BB", "arriving", -6.0, pos_at=now, type="SR22")]
    ly = FakeLayer()
    cad.aircraft_layer, cad.airport_watch.aircraft = ly, lambda: list(planes)
    text = "Alert level one at Westchester County Airport, a Cirrus with a gear problem"
    tx = {"id": "a1", "channel": "Fire/EMS 15", "talkgroup": 307, "start": now - 20, "end": now - 16, "text": text}
    cad.comms.record(dict(tx, source="Fire/EMS 15", status="done"))
    cad._airport_radio(tx)
    pid = cad.airport_alerts.state()["open"][0]["id"]
    cad.alert_aircraft.tick(planes, cad.clock())
    pg = page(browser, site)
    pg.evaluate("location.hash = '#intel'")
    row = pg.locator("#il-rows tr, #intel-view tbody tr").filter(has_text="2 aircraft fit: pick one")
    row.first.wait_for()
    assert "Aircraft not identified" in row.first.inner_text()
    pg.evaluate(f"location.hash = '#prealert/airport/{pid}'")
    pg.wait_for_selector("#pi-aircraft:not([hidden])")
    cands = pg.locator("#pi-aircraft .pi-cand")
    assert cands.count() == 2 and cands.first.inner_text().startswith("N123SA")
    flying(ly, HX1, now - 15, now, lat0=ARP[0] - 3 * NM_LAT - 0.0012, dlat=0.0004)
    ly.now[HX1] = {**planes[0], "cs": "N123SA", "tracked": True, "in_radius": True}
    cands.first.locator("button").click()                            # the same pick route as the card's
    pg.wait_for_function("document.querySelector('#pi-aircraft').textContent.includes('picked')")
    cad.alert_aircraft.tick(planes, cad.clock())
    pg.wait_for_function("document.querySelector('#pi-aircraft').textContent.includes('Live')")
    pg.wait_for_selector("#pi-mapbox:not([hidden])")
    pg.wait_for_timeout(800)
    shot(pg, "alert-trail-more-info", ".pi-view")
    pg.evaluate("location.hash = '#intel'")
    row = pg.locator("#intel-view tbody tr").filter(has_text="N123SA")
    row.first.wait_for()
    assert "picked" in row.first.inner_text() and "Aircraft not identified" not in row.first.inner_text()
    pg.wait_for_selector("#il-map canvas")
    pg.wait_for_timeout(1000)
    with pg.expect_response(lambda r: f"aircraft-trail?id=-{pid}" in r.url) as got:
        row.first.locator("td").first.click()
    t = got.value.json()
    assert t["state"] == "live" and t["hex"] == HX1 and len(t["trails"][0]["pts"]) >= 2
    pg.wait_for_timeout(800)
    shot(pg, "alert-trail-intel-page")
    assert not pg.errors, pg.errors


def test_a_landed_probable_ones_trail_is_there_and_says_not_confirmed(site, browser):  # noqa: F811
    now = time.time()
    cad = site.cad
    cad.comms.context_broadcast = True
    planes = [pic(HX1, "N123SA", "arriving", -3.0, pos_at=now, type="SR22")]
    ly = FakeLayer()
    cad.aircraft_layer, cad.airport_watch.aircraft = ly, lambda: list(planes)
    text = "Alert level one at Westchester County Airport, a Cirrus with a gear problem"
    tx = {"id": "a1", "channel": "Fire/EMS 15", "talkgroup": 307, "start": now - 20, "end": now - 16, "text": text}
    cad.comms.record(dict(tx, source="Fire/EMS 15", status="done"))
    cad._airport_radio(tx)
    pid = cad.airport_alerts.state()["open"][0]["id"]
    flying(ly, HX1, now - 15, now, lat0=ARP[0] - 3 * NM_LAT - 0.006, dlat=0.002)
    ly.now[HX1] = {**planes[0], "cs": "N123SA", "tracked": True, "in_radius": True}
    cad.alert_aircraft.tick(planes, cad.clock())
    planes[0] = pic(HX1, "N123SA", "ground", -0.3, pos_at=now, type="SR22", alt="ground", gs=15)
    ly.now[HX1] = {**planes[0], "cs": "N123SA", "tracked": True, "in_radius": True}
    cad.alert_aircraft.tick(planes, cad.clock())
    pg = page(browser, site)
    pg.evaluate("location.hash = '#intel'")
    row = pg.locator("#intel-view tbody tr").filter(has_text="Probable aircraft N123SA (SR22) · landed · not confirmed")
    row.first.wait_for()
    pg.wait_for_selector("#il-map canvas")
    pg.wait_for_timeout(1000)
    with pg.expect_response(lambda r: f"aircraft-trail?id=-{pid}" in r.url) as got:
        row.first.locator("td").first.click()
    t = got.value.json()
    assert t["note"] == "Not confirmed" and t["live"] is None and len(t["trails"][0]["pts"]) >= 2
    pg.evaluate(f"location.hash = '#prealert/airport/{pid}'")
    pg.wait_for_function("document.querySelector('#pi-aircraft').textContent.includes('Not confirmed')")
    sec = pg.locator("#pi-aircraft")
    assert "landed · not confirmed" in sec.inner_text() and sec.locator(".pi-cand button").count() == 1
    pg.wait_for_selector("#pi-mapbox:not([hidden])")
    pg.wait_for_timeout(800)
    shot(pg, "alert-trail-not-confirmed", ".pi-view")
    assert not pg.errors, pg.errors


# the features of the last trail drawn on More info's map
WATCH = """(() => {
  const get = maplibregl.Map.prototype.getSource;
  maplibregl.Map.prototype.getSource = function (id) {
    const s = get.call(this, id);
    if (id === "pi-trail" && s && !s.watched) {
      const set = s.setData.bind(s);
      s.watched = true;
      s.setData = (d) => { window.trailDrawn = d.features.length; return set(d); };
    }
    return s;
  };
})()"""


def followed_alert(site):  # noqa: F811
    """An alert level with its aircraft heard by tail, flying; -> (cad, its id, the planes, the layer)."""
    now = time.time()
    cad = site.cad
    cad.comms.context_broadcast = True
    planes = [pic(HX1, "N123SA", "arriving", -3.0, pos_at=now, type="SR22")]
    ly = FakeLayer()
    cad.aircraft_layer, cad.airport_watch.aircraft = ly, lambda: list(planes)
    text = "Alert level one at Westchester County Airport, November one two three sierra alpha"
    tx = {"id": "a1", "channel": "Fire/EMS 15", "talkgroup": 307, "start": now - 20, "end": now - 16, "text": text}
    cad.comms.record(dict(tx, source="Fire/EMS 15", status="done"))
    cad._airport_radio(tx)
    pid = cad.airport_alerts.state()["open"][0]["id"]
    flying(ly, HX1, now - 15, now, lat0=ARP[0] - 3 * NM_LAT - 0.006, dlat=0.002)
    ly.now[HX1] = {**planes[0], "cs": "N123SA", "tracked": True, "in_radius": True}
    cad.alert_aircraft.tick(planes, cad.clock())
    return cad, pid, planes, ly


def live_more_info(pg, pid):
    pg.evaluate(f"location.hash = '#prealert/airport/{pid}'")
    pg.wait_for_function("document.querySelector('#pi-aircraft').textContent.includes('Live')")
    pg.wait_for_selector("#pi-mapbox:not([hidden])")


def test_back_on_the_page_it_reads_again_and_nothing_says_live_before(site, browser):  # noqa: F811
    cad, pid, _planes, _ly = followed_alert(site)
    pg = page(browser, site)
    live_more_info(pg, pid)
    pg.evaluate("location.hash = '#intel'")
    pg.wait_for_selector("#prealert-view", state="hidden")
    held = []
    pg.route("**/api/cad/prealerts/**", lambda route: held.append(route))             # the answer not in yet
    pg.evaluate(f"location.hash = '#prealert/airport/{pid}'")
    pg.wait_for_selector("#prealert-view:not([hidden])")
    pg.wait_for_timeout(500)
    assert "Live" not in pg.locator("#prealert-view").inner_text()
    assert not pg.locator("#pi-mapbox").is_visible()
    pg.unroute("**/api/cad/prealerts/**")
    with pg.expect_response(lambda r: "aircraft-trail" in r.url):                      # its trail is read again
        for r in held:
            r.continue_()
    pg.wait_for_function("document.querySelector('#pi-aircraft').textContent.includes('Live')")
    with pg.expect_response(lambda r: "aircraft-trail" in r.url):                      # ... and followed on
        pass
    assert not pg.errors, pg.errors


def test_a_rejected_aircrafts_frozen_trail_leaves_the_map(site, browser):  # noqa: F811
    cad, pid, planes, ly = followed_alert(site)
    ly.now[HX1] = {**ly.now[HX1], "alt": "ground", "gs": 10}
    planes[0] = {**planes[0], "alt": "ground", "gs": 10, "phase": "ground", "dist": 0.3}
    cad.alert_aircraft.tick(planes, cad.clock())
    assert cad.airport_alerts.trail(pid)["state"] == "landed"
    pg = page(browser, site)
    pg.evaluate(WATCH)
    pg.evaluate(f"location.hash = '#prealert/airport/{pid}'")
    pg.wait_for_function("window.trailDrawn === 1")
    cad.alert_aircraft.pick(pid, {"hex": HX1, "reject": True})
    pg.locator("#prealert-view").get_by_role("button", name="Refresh").click()       # the open page reads it again
    pg.wait_for_function("window.trailDrawn === 0")
    pg.reload()
    pg.wait_for_selector("#pi-aircraft:not([hidden])")
    pg.evaluate(WATCH)
    pg.wait_for_timeout(1000)
    assert "N123SA · SR22" not in pg.locator("#pi-aircraft").inner_text()
    assert pg.evaluate("window.trailDrawn || 0") == 0
    assert not pg.errors, pg.errors


def test_the_same_aircraft_again_is_followed_on_the_open_page(site, browser):  # noqa: F811
    cad, pid, planes, _ly = followed_alert(site)
    pg = page(browser, site)
    live_more_info(pg, pid)
    cad.airport_alerts.set_data(pid, {"aircraft": [], "candidates": []})
    cad.alert_aircraft.tick(planes, cad.clock())
    assert cad.airport_alerts.trail(pid)["state"] == "ended"
    refresh = pg.locator("#prealert-view").get_by_role("button", name="Refresh")
    refresh.click()
    pg.wait_for_function("!document.querySelector('#pi-aircraft').textContent.includes('Live')")
    cad.alert_aircraft.pick(pid, {"hex": HX1})                        # before the next picture
    refresh.click()
    pg.wait_for_function("document.querySelector('#pi-aircraft').textContent.includes('Live')")
    for _ in range(2):                                                # it keeps reading
        with pg.expect_response(lambda r: "aircraft-trail" in r.url, timeout=8000):
            pass
    assert not pg.errors, pg.errors
