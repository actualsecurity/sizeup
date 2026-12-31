"""The console's silent "possible mayday, not confirmed" line (#1664, static/alarm.js): who, both texts, Play and
Dismiss, where alarms show; no alarm. Headless Chromium against a real WebServer and CAD (skipped without Playwright).
Invented transmissions only."""
import datetime
import time

import pytest

from sizeup.tz import TZ
from tests.test_alarms import tx
from tests.test_reminders_ui import page, site  # noqa: F401  (fixtures)


@pytest.fixture
def browser():
    sync_api = pytest.importorskip("playwright.sync_api", reason="needs Playwright")
    with sync_api.sync_playwright() as pw:
        try:
            b = pw.chromium.launch(args=["--disable-audio-output"])
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no Chromium for Playwright: {str(e).splitlines()[0]}")
        yield b
        b.close()


def test_a_cleared_mayday_is_a_silent_line_with_play_and_dismiss(site, browser):  # noqa: F811
    alarms = site.cad.alarms
    said_at = datetime.datetime.now(TZ).strftime("%H%M")               # the app's time zone, not the machine's
    alarms.ask_second = lambda tid, info: True
    site.cad.has_clip = lambda tid: True
    alarms.on_traffic(dict(tx("FG1-7", text=f"Mayday, {said_at}.", unit="Sample P1", rig="E64", at=time.time() - 3),
                           model="first (GPU g)"))
    alarms.second("FG1-7", said_at, "second (GPU g)")
    pg = page(browser, site)
    row = pg.locator(".alarm-possible")
    row.wait_for()
    said = row.inner_text()
    for part in ("Possible mayday, not confirmed", "Sample P1", "“Mayday, ", "” · 2nd: “", "Play", "Dismiss"):
        assert part in said, (part, said)
    assert not pg.locator(".alarm-overlay").is_visible()
    row.get_by_role("button", name="Dismiss").click()
    row.wait_for(state="detached")
    assert alarms.possible(time.time()) == [] and not pg.errors
