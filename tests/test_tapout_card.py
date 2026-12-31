"""Settings > Platform > Stations > Tapout in a browser (sizeup/web/static/tapout.js): an admin adds the ring detector's
key, sees it once, reads what the device said, rotates and revokes; a dispatcher never sees it. Playwright + Chromium;
skipped without them. Every id and name is made up. SIZEUP_SHOTS=<dir> also saves screenshots there (the PR's)."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest

from sizeup.cad.api import CadApi
from sizeup.cloud.hubstore import MonitorDb
from sizeup.cloud.tapout import TapoutKeys, parse_event
from sizeup.prealert import PreAlerts
from sizeup.web.server import WebServer
from tests.test_cad import make_cad
from tests.test_roles import CASEY, JORDAN, people
from tests.test_stations_card import Access, browser_page

SHOTS = os.environ.get("SIZEUP_SHOTS", "")


@pytest.fixture
def site(tmp_path):
    cad = make_cad(tmp_path)
    people(cad)
    reg = cad.tapout = TapoutKeys(MonitorDb(tmp_path / "hub.sqlite"), log=lambda m: None)
    pa = cad.prealert = PreAlerts(cad, log=lambda m: None)
    pa.hub_key, reg.on_revoke = reg.active_id, pa.hub_forget
    cad.cloud = lambda: {"role": "hub", "state": "ok", "word": "", "detail": "connected"}
    ws = WebServer("127.0.0.1", 0, {"timezone": "America/New_York"}, lambda: {"time": 0}, lambda cid: None,
                   cad=CadApi(cad), access=Access(), role="hub")
    threading.Thread(target=ws.serve_forever, daemon=True).start()
    yield type("Site", (), {"base": f"http://127.0.0.1:{ws.httpd.server_address[1]}", "reg": reg, "pa": pa})()
    ws.shutdown()


def shot(pg, name):
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        pg.locator("#s-station-tapout").screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def say(site, **kw):
    return site.pa.hub_event("tapout-hq", parse_event(json.dumps({"v": 1, "ago_s": 0, **kw}).encode()))


def test_an_admin_adds_the_key_sees_the_device_then_rotates_and_revokes(site):
    pw, browser, pg = browser_page(site, CASEY)
    try:
        pg.goto(site.base + "/cad#settings/platform/stations/tapout")
        card = pg.locator("#s-station-tapout .card")
        card.wait_for()
        assert card.get_by_text("Not set up").is_visible()
        shot(pg, "tapout-none")
        card.locator("label", has_text="Id").locator("input").fill("tapout-hq")
        card.locator("label", has_text="Name").locator("input").fill("Front desk")
        card.get_by_role("button", name="Add key").click()
        tok = card.locator(".notice.ok p.mono")
        tok.wait_for()
        token = tok.inner_text()
        assert token.startswith("tp1.tapout-hq.") and site.reg.resolve(token) == "tapout-hq"
        card.get_by_role("button", name="Done").click()
        assert token not in pg.content()
        status = {"armed": True, "line": "idle", "version": "1.2.3", "rssi": -61, "ntfy": "ok"}
        say(site, id="a-1", type="heartbeat", status=status)
        say(site, id="a-2", type="ring", status=status)
        site.pa.ring({"id": "n1", "topic": "example", "title": "STATION PHONE RINGING",
                      "message": "Incoming call on the station line."})
        card.get_by_text("1.2.3").wait_for(timeout=20000)
        card.get_by_text("Came first").wait_for()
        shot(pg, "tapout-device")
        card.get_by_role("button", name="Rotate").click()
        pg.get_by_role("button", name="Rotate").last.click()
        card.locator(".notice.ok p.mono").wait_for()
        card.get_by_role("button", name="Done").click()
        card.get_by_role("button", name="Revoke").click()
        pg.get_by_role("button", name="Revoke").last.click()
        card.get_by_text("Not set up").wait_for()
        shot(pg, "tapout-revoked")
        assert site.reg.active_id() is None and not pg.errors
    finally:
        browser.close()
        pw.stop()


def test_a_dispatcher_never_sees_it(site):
    pw, browser, pg = browser_page(site, JORDAN)
    try:
        pg.goto(site.base + "/cad#settings/platform/stations/tapout")
        pg.wait_for_timeout(1500)
        assert not pg.locator("#s-station-tapout .card").is_visible() and not pg.errors
    finally:
        browser.close()
        pw.stop()
