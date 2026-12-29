"""Possible incoming and phone cards on the page (#1624): a card opens its pre-alert's own page by click or keyboard,
the page stays when the card goes, and the pre-alert is still on the Intel page after it. In headless Chromium against
a real WebServer and CAD (skipped where Playwright isn't installed, as on CI): invented names and words.
SIZEUP_SHOTS=<dir> saves screenshots."""

from __future__ import annotations

import time
import uuid

import pytest

from sizeup.incoming import IncomingPages
from sizeup.prealert import PreAlerts
from tests.test_incident_sources import traffic
from tests.test_reminders_ui import shot, site  # noqa: F401 - fixtures
from tests.test_roles import JORDAN, people, post


@pytest.fixture(scope="module")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api", reason="needs Playwright (pip install playwright; playwright install chromium)")
    with sync_api.sync_playwright() as pw:
        try:
            b = pw.chromium.launch(args=["--disable-audio-output"])
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no Chromium for Playwright: {str(e).splitlines()[0]}")
        yield b
        b.close()


def page(browser, site, path="/cad"):  # noqa: F811
    pg = browser.new_context(viewport={"width": 1600, "height": 1000}, color_scheme="dark").new_page()
    pg.set_default_timeout(15000)
    pg.route(lambda url: not url.startswith(site.base), lambda route: route.abort())         # nothing off this machine
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.goto(site.base + path)
    pg.wait_for_function("typeof cad !== \"undefined\" && cad.state && cad.state.prealert")
    return pg


def alerts(site):  # noqa: F811
    """A phone ring that someone then pressed the incoming page on, and a possible incoming."""
    cad = site.cad
    cad.has_clip = lambda cid: True                            # the clip is kept: the row has its player
    ids = people(cad)
    pa = cad.prealert = PreAlerts(cad, log=lambda m: None)
    pa.page = IncomingPages(pa)
    post(cad, "users", action="edit", id=ids["Jordan"], can_page=True)
    pa.ring({"id": "m1", "topic": "example", "time": time.time() - 20, "title": "STATION PHONE RINGING",
             "message": "Incoming call on the station line."})
    pa.page.raise_page(JORDAN, str(uuid.uuid4()), 0.0, False, "ALARM", "smoke at the sample yard")
    n = traffic(cad, "a-t0", "Port Chester, 60 Control", time.time() - 10, turn=0)
    cad.store.rev += 1
    return pa.state()["open"][0]["id"], n["id"]


def test_a_card_opens_its_page_and_the_intel_page_keeps_it(site, browser):  # noqa: F811
    ring, radio = alerts(site)
    pg = page(browser, site)
    card = pg.locator("#q-prealert li.pa").first
    inc = pg.locator("#q-incoming li.pa").first
    card.wait_for()
    inc.wait_for()
    assert card.locator("button.pa-dismiss").count() == 1                    # the buttons it had
    shot(pg, "cards", "#q-prealert")
    shot(pg, "console")

    card.locator(".pa-age").click()                                          # anywhere on the card
    pg.wait_for_function(f"location.hash === '#prealert/phone/{ring}'")
    pg.wait_for_selector("#pi-outcome:not([hidden])")
    assert "Jordan" in pg.locator("#pi-why").inner_text() and "smoke at the sample yard" in pg.locator("#pi-why").inner_text()
    assert "Open" in pg.locator("#pi-outcome").inner_text()
    shot(pg, "page-phone")

    pg.goto(site.base + "/cad#overview")
    pg.goto(site.base + "/cad")
    link = pg.locator("#q-incoming li.pa a.pa-open")
    link.focus()                                                              # by the keyboard
    pg.keyboard.press("Enter")
    pg.wait_for_function(f"location.hash === '#prealert/radio/{radio}'")
    pg.wait_for_selector("#pi-trigger:not([hidden])")
    assert "60 Control" in pg.locator("#pi-trigger").inner_text()
    shot(pg, "page-radio")

    site.cad.prealert.dismiss(ring, {"operator": "JD"})                      # the card goes; an open page stays
    with site.cad.store.tx() as db:
        db.execute("UPDATE incoming SET status = 'expired'")
    pg.goto(site.base + "/cad")
    pg.wait_for_function("!document.querySelector('#q-prealert li.pa') && !document.querySelector('#q-incoming li.pa')")
    pg.goto(site.base + "/cad#intel")
    pg.wait_for_selector("#il-rows tr.il-row")
    rows = pg.locator("#il-rows tr.il-row")
    assert rows.count() == 2
    text = pg.locator("#il-rows").inner_text()
    assert "Possible incoming" in text and "Incoming call: " in text and "Dismissed by JD" in text
    shot(pg, "intel-rows")
    rows.filter(has_text="Incoming call").click()
    pg.wait_for_function(f"location.hash === '#prealert/phone/{ring}'")
    pg.wait_for_function("document.querySelector('#pi-outcome').textContent.includes('Dismissed by JD')")
    shot(pg, "page-phone-dismissed")
    assert not pg.errors, pg.errors


def test_the_wall_boards_cards_open_the_console_in_a_tab_of_their_own(site, browser):  # noqa: F811
    ring, radio = alerts(site)
    pg = page(browser, site, "/monitor")
    for sel, path in (("#b-prealert", f"phone/{ring}"), ("#b-incoming", f"radio/{radio}")):
        a = pg.locator(f"{sel} li.pa a.pa-open")
        a.wait_for()
        assert a.get_attribute("href") == f"/cad#prealert/{path}" and a.get_attribute("target") == "_blank"
    assert pg.locator("#b-prealert button").count() == 0
    assert not pg.errors, pg.errors


def test_the_title_follows_the_press_on_the_card_the_row_and_the_page(site, browser):  # noqa: F811
    cad = site.cad
    ids = people(cad)
    pa = cad.prealert = PreAlerts(cad, log=lambda m: None)
    pa.page = IncomingPages(pa)
    post(cad, "users", action="edit", id=ids["Jordan"], can_page=True)
    pg = page(browser, site)
    pg.evaluate("() => { window.said = []; const was = Radio.prealert; Radio.prealert = (t, s) => { said.push(t); was(t, s); }; }")
    title = pg.locator("#q-prealert li.pa .pa-t")

    def shows(text):
        cad.store.rev += 1
        pg.wait_for_function("(t) => (document.querySelector('#q-prealert li.pa .pa-t') || {}).textContent === t", arg=text)

    pa.ring({"id": "m1", "topic": "example", "time": time.time(), "title": "STATION PHONE RINGING", "message": ""})
    shows("Phone ringing")
    key = str(uuid.uuid4())
    pa.page.raise_page(JORDAN, key, 0.0, False, "ALARM")
    alarm = f"Incoming call: {cad.lists.name('event_types', 'ALARM')}"
    shows(alarm)
    assert "Phone ringing + incoming page · Jordan" in pg.locator("#q-prealert li.pa .pa-src").inner_text()
    assert alarm in pg.locator("#prealert").inner_text()                     # the header's badge
    shot(pg, "card-incoming-call", "#q-prealert")
    pa.page.describe(JORDAN, key, "STRU", "")
    other = f"Incoming call: {cad.lists.name('event_types', 'STRU')}"
    shows(other)
    ring = pa.state()["open"][0]["id"]
    title.click()
    pg.wait_for_function("(t) => document.querySelector('#pi-title').textContent === t", arg=other)
    pa.page.cancel(JORDAN, key)
    shows("Phone ringing")
    pg.locator("#pi-reload").click()
    pg.wait_for_function("document.querySelector('#pi-title').textContent === 'Phone ringing'")
    assert pg.evaluate("location.hash") == f"#prealert/phone/{ring}"
    assert pg.evaluate("said") == ["Phone ringing", alarm]                   # once more for the press, never after
    assert not pg.errors, pg.errors
