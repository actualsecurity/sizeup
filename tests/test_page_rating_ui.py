"""#1707 on the console: a page's own card says which open call it may be, with the Merge that "Merge into #N" does; a
call the page joined carries the page's line. Invented streets and times. Skipped where Playwright isn't installed."""
from __future__ import annotations

import pytest

from sizeup.cad import automode
from sizeup.cad import sources as src
from tests.test_page_nest_ui import MAP, Site, console, county, page

WHERE = "47 SAMPLEFORD AVE"
SAME = "Port Chester Fire Department, 47 Sampleford Avenue, commercial alarm. Time out 1431."
ELSEWHERE = "Port Chester Fire Department, 312 Sampleford Avenue, commercial alarm. Time out 1431."


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(automode, "DEFAULT", "pcfd")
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


def test_a_pages_own_card_says_which_call_and_merges(browser, site):
    county(site, where=WHERE)
    p = page(site, "pg1", ELSEWHERE)
    ref = next(i for i in site.cad.state()["incidents"] if i["id"] == p)["rating"][0]["ref"]
    pg = console(browser, site)
    row = pg.locator(f"#q-queued li[data-key='{p}'] .q-rate")
    row.wait_for()
    assert row.inner_text().replace("\n", " ").startswith(f"{ref} · possible · same street, same kind of call, dispatched")
    assert "fixed rules" in row.locator("span").first.get_attribute("title")
    pg.click(f"#q-queued li[data-key='{p}'] .qh")
    pg.wait_for_function("!document.querySelector('#d-rating').hidden")
    assert f"{ref} · possible" in pg.inner_text("#d-rating")
    row.locator("button", has_text="Merge").click()
    pg.wait_for_function(f"!document.querySelector(\"#q-queued li[data-key='{p}']\")")
    pg.wait_for_function("[...document.querySelectorAll('.q-rate')].some((x) => x.textContent.startsWith('Page '))")
    assert pg.errors == []


def test_a_call_the_page_joined_carries_its_line(browser, site):
    county(site, where=WHERE)
    page(site, "pg1", SAME)
    pg = console(browser, site)
    row = pg.locator("#q-queued .q-rate, #q-pending .q-rate, #q-active .q-rate")
    row.first.wait_for()
    text = row.first.inner_text()
    assert text.startswith("Page ") and " · very likely · same address, same kind of call, dispatched" in text, text
    assert pg.errors == []
