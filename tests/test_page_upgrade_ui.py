"""The console on a call an upgrade page grew (#1650): it says "Upgrade: ...", and one tap takes the page apart again;
a page elsewhere asks "Upgrade of #N?". Invented streets and times. Skipped where Playwright isn't installed."""
from __future__ import annotations

import pytest

from sizeup.cad import sources as src
from tests.test_page_nest_ui import MAP, Site, cards, console, county, page

WHERE = "47 SAMPLEFORD AVE"
FIRST = "Port Chester Fire Department, 47 Sampleford Avenue, commercial alarm. Time out 1431."
UP = "Port Chester, upgrade of your last alarm, a full department response, {}, structure fire."


@pytest.fixture
def site(tmp_path, monkeypatch):
    old, unindexed = src.STREETS, src._UNINDEXED
    src.set_streets(MAP)
    s = Site(tmp_path, monkeypatch)
    s.cad.has_clip = lambda cid: s.audio.has(cid)
    yield s
    s.ws.shutdown()
    src.STREETS, src._UNINDEXED = old, unindexed


@pytest.fixture(scope="module")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api", reason="needs Playwright (pip install playwright; playwright install)")
    with sync_api.sync_playwright() as pw:
        try:
            b = pw.chromium.launch(args=["--disable-audio-output"])
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no chromium for Playwright: {str(e).splitlines()[0]}")
        yield b
        b.close()


def test_the_upgraded_call_says_so_and_one_tap_takes_the_page_apart(browser, site):
    county(site, where=WHERE)
    page(site, "pg1", FIRST)
    page(site, "pg2", UP.format("47 Sampleford Avenue"))
    pg = console(browser, site)
    pg.wait_for_selector("#q-queued > li .q-worse, #q-pending > li .q-worse, #q-active > li .q-worse")
    li = pg.locator("li", has=pg.locator(".q-worse")).first
    assert li.locator(".q-worse").inner_text().startswith("Upgrade: full department response")
    li.locator("button", has_text="Separate page").click()
    pg.wait_for_function("document.querySelectorAll('#q-queued > li').length >= 1 && !document.querySelector('.q-worse')")
    assert pg.errors == []


def test_a_page_elsewhere_asks_upgrade_of_the_call(browser, site):
    county(site, where=WHERE)
    page(site, "pg1", FIRST)
    p = page(site, "pg2", UP.format("12 Modelton Street"))
    pg = console(browser, site)
    pg.wait_for_selector("#q-queued .q-merge")
    row = pg.locator(f'#q-queued > li[data-key="{p}"] .q-merge')
    assert "Upgrade of" in row.inner_text() and row.locator("button", has_text="Add to").is_visible()
    assert str(p) in cards(pg) and pg.errors == []
