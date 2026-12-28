"""A queued county notice kept for a person after the county closed it says both on its card, "County closed HH:MM" and
"<what> until HH:MM", neither cut off at the console's narrow and wide widths.

In a real WebServer over a real CAD with invented streets and words. Skipped where Playwright isn't installed."""
from __future__ import annotations

import time
from datetime import datetime

import pytest

from sizeup.cad.store import TZ
from tests.test_page_nest_ui import console, site  # noqa: F401 - fixture


@pytest.fixture(scope="module")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api", reason="needs Playwright (pip install playwright; playwright install)")
    with sync_api.sync_playwright() as pw:
        try:
            b = pw.chromium.launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no chromium for Playwright: {str(e).splitlines()[0]}")
        yield b
        b.close()


def county(site, words, closed=False):  # noqa: F811
    now = time.time()
    times = {"dispatched": now - 30, **({"in_service": now} if closed else {})}
    site.cad.sources.on_health({"source": "county", "state": "ok", "at": now, "rank": 1, "label": "County"})
    site.cad.sources.on_event({"event": {"source": "county", "event_id": "N1", "type": "NOTIF",
                                         "location": "47 SAMPLEFORD AVE", "units": [], "times": times, "unit_times": {},
                                         "comments": [[now - 20, words]], "closed": closed, "extra": {}, "aliases": []},
                               "rank": 1, "label": "County", "first_seen": now - 30})


@pytest.mark.parametrize("width", [1024, 1440])
def test_the_queued_card_says_when_the_county_closed_it_and_until_when(browser, site, width):  # noqa: F811
    site.cad.dispatch_mode({"mode": "pcfd", "operator": "Lt. Test"})
    words = f"ALARM OFFLINE UNTIL {datetime.fromtimestamp(time.time() + 3 * 3600, TZ):%H%M}"
    county(site, words)
    county(site, words, closed=True)
    pg = console(browser, site)
    pg.set_viewport_size({"width": width, "height": 900})
    card = pg.locator("#q-queued > li").first
    card.wait_for()
    for text in ("County closed ", "Alarm offline until "):
        part = card.get_by_text(text, exact=False).first
        assert part.is_visible(), text
        assert part.evaluate("""(n) => { const c = n.closest('li').getBoundingClientRect(), r = n.getBoundingClientRect();
            return n.scrollWidth <= n.clientWidth + 1 && r.left >= c.left - 1 && r.right <= c.right + 1; }"""), text
    assert not pg.errors
