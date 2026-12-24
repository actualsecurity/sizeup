"""All clear on a mayday heard in the words, on the screens: the banner, the strip after Acknowledge (kept through a
reload and a restarted CAD) and the Radio row's menu (static/alarm.js, cad.js).

Headless Chromium and Firefox against a real WebServer and CAD (skipped where Playwright or that browser isn't
installed). Invented transmissions only. SIZEUP_SHOTS=<dir> saves screenshots."""
import json
import os
import time
from pathlib import Path

import pytest

from tests.test_alarms import tx
from tests.test_settings_no_redraw import Site

SHOTS = os.environ.get("SIZEUP_SHOTS", "")
VIEWER = {"source": "access", "email": "val@example.org", "name": "Val", "callsign": "", "role": "viewer",
          "may": "viewer", "enforced": True, "active": True, "admins": []}


@pytest.fixture(scope="module", params=["chromium", "firefox"])
def engine(request):
    sync_api = pytest.importorskip("playwright.sync_api", reason="needs Playwright (pip install playwright; playwright install chromium)")
    with sync_api.sync_playwright() as pw:
        try:
            b = getattr(pw, request.param).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {request.param} for Playwright: {str(e).splitlines()[0]}")
        yield b
        b.close()


@pytest.fixture
def site(tmp_path, monkeypatch):
    from sizeup.cad.automode import AutoDispatch
    monkeypatch.setattr(AutoDispatch, "hand_dispatch", lambda self: None)
    s = Site(tmp_path, monkeypatch)
    yield s
    s.ws.shutdown()


def shot(pg, name):
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        pg.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def say(site, tid="FG1-1", text="mayday mayday mayday", ago=5, **kw):
    kw.setdefault("rig", "E64")
    kw.setdefault("radio_id", "6401")
    t = tx(tid, text=text, at=time.time() - ago, **kw)
    site.cad.record_traffic(t)
    return site.cad.alarms.on_traffic(t)["id"]


def console(engine, site, path="/cad", who=None, width=1600):
    ctx = engine.new_context(viewport={"width": width, "height": 1000}, color_scheme="dark")
    pg = ctx.new_page()
    pg.set_default_timeout(15000)
    pg.route(lambda url: not url.startswith(site.base), lambda route: route.abort())
    if who:
        pg.route(site.base + "/api/cad/whoami", lambda route: route.fulfill(status=200, body=json.dumps(who),
                                                                            content_type="application/json"))
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.add_init_script("try { localStorage.setItem('sizeup.cad.operator', 'JD'); } catch (e) {}")
    pg.goto(site.base + path)
    ready(pg)
    return pg


def ready(pg):
    pg.wait_for_function("typeof cad !== 'undefined' && cad.state && cad.state.alarms && window.Alarm")


def held_rows(pg):
    return pg.locator(".alarm-notices:not([hidden]) .alarm-held")


def cleared(pg, site, aid):
    deadline = time.time() + 15
    while not site.cad.alarms.get(aid)["clear_at"] and time.time() < deadline:
        pg.wait_for_timeout(50)            # (never time.sleep: it holds the page's requests in Playwright's route)
    assert site.cad.alarms.get(aid)["clear_at"]


def test_the_banner_has_all_clear_for_a_heard_mayday(engine, site):
    aid = say(site)
    pg = console(engine, site)
    card = pg.locator(".alarm-card")
    card.wait_for()
    shot(pg, "banner")
    card.get_by_role("button", name="All clear").click()
    cleared(pg, site, aid)
    pg.wait_for_function("document.querySelector('.alarm-overlay').hidden && document.querySelector('.alarm-notices').hidden")
    assert pg.errors == []


def test_acknowledged_it_stays_on_the_strip_through_a_reload_until_all_clear_by_keyboard(engine, site):
    aid = say(site)
    pg = console(engine, site)
    pg.locator(".alarm-card").get_by_role("button", name="Acknowledge").click()
    held_rows(pg).wait_for()
    assert "MAYDAY" in held_rows(pg).inner_text() and "E64" in held_rows(pg).inner_text()
    pg.reload()
    ready(pg)
    held_rows(pg).wait_for()
    shot(pg, "strip")
    held_rows(pg).get_by_role("button", name="All clear").focus()
    pg.keyboard.press("Enter")
    cleared(pg, site, aid)
    pg.wait_for_function("document.querySelector('.alarm-notices').hidden")
    pg.reload()
    ready(pg)
    pg.wait_for_timeout(500)
    assert held_rows(pg).count() == 0 and pg.errors == []


def test_a_restarted_cad_still_shows_it(engine, site, tmp_path):
    from tests.test_cad import make_cad
    aid = say(site)
    site.cad.alarm_ack(aid, {"operator": "JD"})
    again = make_cad(tmp_path)                                     # the same database, a new process's memory
    assert [a["id"] for a in again.state()["alarms"]["held"]] == [aid]


@pytest.mark.parametrize("path,width", [("/cad", 1600), ("/cad", 390), ("/monitor", 1600)])
def test_the_held_strip_covers_nothing(engine, site, path, width):
    aid = say(site)
    site.cad.alarm_ack(aid, {"operator": "JD"})
    pg = console(engine, site, path, width=width)
    held_rows(pg).wait_for()
    gap = """() => document.querySelector('body > main').getBoundingClientRect().top
                   - document.querySelector('.alarm-notices').getBoundingClientRect().bottom"""
    pg.wait_for_function(f"({gap})() >= -0.5")
    assert pg.evaluate("""() => document.querySelector('.alarm-notices').getBoundingClientRect().top
                         - document.querySelector('body > header').getBoundingClientRect().bottom""") >= -0.5
    shot(pg, f"strip-{path.strip('/')}-{width}")
    site.cad.alarm_clear(aid, {"operator": "JD"})
    pg.wait_for_function("document.querySelector('.alarm-notices').hidden && "
                         "getComputedStyle(document.querySelector('body > header')).marginBottom === '0px'")


def test_the_radio_rows_menu_gives_the_all_clear(engine, site):
    aid = say(site)
    site.cad.alarm_ack(aid, {"operator": "JD"})
    pg = console(engine, site, "/cad#radio")
    pg.locator('button[aria-label^="Actions:"]').first.click()
    item = pg.get_by_role("menuitem", name="All clear")
    item.wait_for()
    shot(pg, "row-menu")
    item.click()
    cleared(pg, site, aid)
    pg.wait_for_function("document.querySelector('.alarm-notices').hidden")
    assert pg.errors == []


def test_a_viewer_sees_the_row_without_all_clear(engine, site):
    aid = say(site)
    site.cad.alarm_ack(aid, {"operator": "JD"})
    pg = console(engine, site, who=VIEWER)
    held_rows(pg).wait_for()
    assert held_rows(pg).get_by_role("button").count() == 0 and pg.errors == []


def test_an_old_button_maydays_row_never_swallows_a_later_emergencys_window(engine, site):
    kw = dict(source="Fire/EMS 15", talkgroup=307, emergency=True)
    old = say(site, "307-1", ago=25 * 60, **kw)
    site.cad.alarm_ack(old, {"operator": "JD"})
    new = say(site, "307-2", text="", ago=20, rig="L31", radio_id="3101", **kw)
    site.cad.alarm_ack(new, {"operator": "JD"})
    pg = console(engine, site)
    win = pg.locator(".alarm-window-row")
    win.wait_for()
    assert win.count() == 1 and held_rows(pg).count() == 1
    assert "Recording until" not in held_rows(pg).inner_text()
    held_rows(pg).get_by_role("button", name="All clear").click()
    cleared(pg, site, old)
    pg.wait_for_function("!document.querySelector('.alarm-held')")
    assert win.count() == 1 and site.cad.alarms.windows.state() and pg.errors == []


def test_squawks_keep_no_all_clear(engine, site):
    site.cad.alarms.on_aircraft({"hex": "a00000", "code": "7700", "meaning": "squawk 7700 (emergency)",
                                 "callsign": "N000ZZ", "at": time.time()})
    pg = console(engine, site)
    card = pg.locator(".alarm-card")
    card.wait_for()
    assert card.get_by_role("button", name="All clear").count() == 0


@pytest.mark.parametrize("acked", [False, True])
def test_a_second_tap_in_the_same_place_never_clears_another_mayday(engine, site, acked):
    ids = [say(site, "FG1-1", ago=30), say(site, "FG1-2", ago=5, rig="L31", radio_id="3101")]
    if acked:
        for i in ids:
            site.cad.alarm_ack(i, {"operator": "JD"})
    pg = console(engine, site)
    button = pg.locator(".alarm-held" if acked else ".alarm-card").first.get_by_role("button", name="All clear")
    button.wait_for()
    pg.wait_for_function("!document.querySelector('.alarm-allclear[aria-disabled]')")
    box = button.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    pg.mouse.click(x, y)
    cleared(pg, site, ids[1])                                          # the newest is on top
    for _ in range(4):
        pg.wait_for_timeout(100)
        pg.mouse.click(x, y)
    pg.wait_for_timeout(500)
    assert site.cad.alarms.get(ids[0])["clear_at"] is None and pg.errors == []


def test_with_many_waiting_the_newest_is_in_view_and_the_count_shown(engine, site):
    for i in range(12):
        site.cad.alarm_ack(say(site, f"FG1-{i}", ago=200 - i, rig=f"E{60 + i}"), {"operator": "JD"})
    pg = console(engine, site, width=390)
    held_rows(pg).first.wait_for()
    assert pg.inner_text(".alarm-held-count") == "12 not cleared"
    assert "E71" in held_rows(pg).first.inner_text()
    top, box = pg.locator(".alarm-held-list").bounding_box(), held_rows(pg).first.bounding_box()
    assert box["y"] >= top["y"] - 1 and box["y"] + box["height"] <= top["y"] + top["height"] + 1
