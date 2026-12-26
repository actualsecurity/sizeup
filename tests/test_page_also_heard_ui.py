"""The card's "Also heard" in a real browser (Chromium and Firefox, 390 px): tapping a reading the map has sets its
address and point; one it lacks sets the address text only, never a pin. Invented addresses."""

from __future__ import annotations

import os

import pytest

from tests.test_cloud import HubRun, hub_cfg

FIRST = "1 Example Street, Port Chester"
ON_MAP = {"label": "412 Sample Road, Port Chester", "lat": 41.001, "lon": -73.66, "town": "Port Chester",
          "confidence": 0.9, "why": "the other reading"}
OFF_MAP = {"label": "450 Sample Road", "lat": None, "lon": None, "town": "", "why": "the other reading"}


@pytest.fixture(scope="module", params=["chromium", "firefox"])
def browser(request):
    sync_api = pytest.importorskip("playwright.sync_api", reason="needs Playwright")
    with sync_api.sync_playwright() as pw:
        try:
            b = getattr(pw, request.param).launch()          # (audio-free: conftest)
        except Exception as e:  # noqa: BLE001
            if os.environ.get("SIZEUP_NEED_FIREFOX"):
                raise
            pytest.skip(f"no {request.param} for Playwright: {str(e).splitlines()[0]}")
        yield b
        b.close()


@pytest.fixture
def hub(tmp_path):
    h = HubRun(hub_cfg(tmp_path))
    yield h
    h.close()


def card(hub):
    cad = hub.app.cad
    iid = cad.create({"type": "ALARM", "subtype": "COMM", "address": FIRST, "lat": 41.002, "lon": -73.661,
                      "geo_label": FIRST, "operator": "t"})["id"]
    for alt in (ON_MAP, OFF_MAP):
        assert cad.page_other_address(cad.store.incident(iid), dict(alt))
    return iid


def open_card(browser, hub, iid):
    page = browser.new_page(viewport={"width": 390, "height": 844})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(hub.url + "/")
    page.get_by_text("1 Example").first.click()
    page.wait_for_selector("#d-geo-alts .geo-alt")
    return page, errors


def stored(hub, iid, page, address):
    page.wait_for_selector("#d-geo-alts", state="hidden")
    got = hub.app.cad.store.incident(iid)
    assert got["address"].startswith(address), got["address"]
    return got


def test_a_reading_the_map_has_sets_its_address_and_point(browser, hub):
    iid = card(hub)
    page, errors = open_card(browser, hub, iid)
    assert page.locator("#d-geo-alts .geo-alt").count() == 2
    assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0
    page.locator("#d-geo-alts .geo-alt", has_text="412 Sample").click()
    got = stored(hub, iid, page, "412 Sample R")
    assert (got["lat"], got["lon"]) == (41.001, -73.66) and not errors
    page.close()


def test_a_reading_not_on_the_map_sets_the_text_and_no_pin(browser, hub):
    iid = card(hub)
    page, errors = open_card(browser, hub, iid)
    off = page.locator("#d-geo-alts .geo-alt", has_text="450 Sample")
    assert "Not on the map" in off.get_attribute("title")
    off.click()
    got = stored(hub, iid, page, "450 Sample R")
    assert got["lat"] is None and got["lon"] is None and not got["geo_label"] and not errors
    assert "pin" not in hub.app.cad.sources.manual(iid)       # (a feed's point may still place it)
    page.close()
