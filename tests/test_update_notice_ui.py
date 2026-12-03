"""The "update coming" banner on the console (sizeup/web/static/update-notice.js, sizeup/updatenotice.py), in headless
Chromium against a real WebServer and CAD (skipped where Playwright isn't installed, as on CI): announced, updating,
"Updated" and the new build's safe reload (stale-tab.js, #1042); a deploy called off; nothing without a handover; a phone.
Builds and task names here are invented."""
import time

import pytest

from sizeup.updatenotice import Notice
from tests.test_stale_tab_ui import FAST, NEW, OLD, chip_shown, deploy, reloaded
from tests.test_settings_no_redraw import Site

SOON = "sizeup will update in about a minute — it only takes a few seconds; nothing you're doing will be lost"
NOW = "sizeup is updating — back in a few seconds"
QUICK = "window.SIZEUP_UPDATE_QUIET_MS = 1500; window.SIZEUP_UPDATE_DONE_MS = 3000; "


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


@pytest.fixture
def site(tmp_path, monkeypatch):
    from sizeup.cad.automode import AutoDispatch
    monkeypatch.setattr(AutoDispatch, "hand_dispatch", lambda self: None)
    monkeypatch.setenv("SIZEUP_BUILD", OLD)
    s = Site(tmp_path, monkeypatch)
    s.setenv = monkeypatch.setenv
    yield s
    s.ws.shutdown()


def standby(site, role="standby", holder="task/new"):
    site.cad.update_notice.beacon({"holder": holder, "role": role, "at": time.time()}, "task/me")


def open_page(browser, site, init="", width=1600, height=1000):
    ctx = browser.new_context(viewport={"width": width, "height": height})
    pg = ctx.new_page()
    pg.set_default_timeout(15000)
    pg.route(lambda url: not url.startswith(site.base), lambda route: route.abort())
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.add_init_script("try { localStorage.setItem('sizeup.cad.operator', 'JD'); } catch (e) {}" + QUICK + init)
    pg.goto(site.base + "/cad")
    pg.wait_for_function("typeof cad !== 'undefined' && cad.state && window.UpdateNotice")
    pg.evaluate("window.__marker = 1")
    return pg


def banner(pg, phase):
    pg.wait_for_function(f"(() => {{ const b = document.getElementById('update-banner');"
                         f" return {'b.hidden' if not phase else f'!b.hidden && b.dataset.phase === {phase!r}'}; }})()")
    return pg.locator("#update-banner").inner_text()


def test_announced_then_updating_then_updated_then_the_safe_reload(site, browser):
    pg = open_page(browser, site, FAST)
    standby(site)                                           # the new task starts beside this one
    assert banner(pg, "soon") == SOON
    site.cad.update_notice.draining()                       # SIGTERM: the drain's last push
    assert banner(pg, "now") == NOW
    deploy(site)                                            # the new task serves: its state, its build, no notice
    site.cad.update_notice = Notice()
    assert banner(pg, "updated") == "Updated"
    chip_shown(pg)                                          # then the new build's chip, and the reload when it's safe
    reloaded(pg)
    assert pg.evaluate("document.querySelector('meta[name=sizeup-build]').content") == NEW
    assert pg.locator("#update-banner").is_hidden()
    assert pg.errors == []


def test_announced_then_the_pushes_stop_is_updating_and_their_return_updated(site, browser):
    pg = open_page(browser, site)
    standby(site)
    banner(pg, "soon")
    gone = lambda route: route.fulfill(status=503, headers={"Retry-After": "2"}, body='{"updating":true}')  # noqa: E731
    pg.route("**/api/cad/stream*", gone)                    # the old task drained without a last push reaching us,
    pg.route("**/api/cad/state*", gone)                     # and the new one isn't answering yet
    site.ws.cad_broadcaster.stop()                          # (the open stream ends)
    assert banner(pg, "now") == NOW
    site.cad.update_notice = Notice()                      # the next task serves: nothing coming, a new boot
    b = site.ws.cad_broadcaster
    b.boot, b.stopped = "0new0boot", False
    b.start()
    pg.unroute("**/api/cad/state*")
    pg.unroute("**/api/cad/stream*")
    assert banner(pg, "updated") == "Updated"
    banner(pg, "")                                          # for a few seconds only
    assert pg.errors == []


def test_a_deploy_called_off_clears_the_banner_without_updated(site, browser):
    pg = open_page(browser, site, "window.SIZEUP_UPDATE_DONE_MS = 600000;")   # an "Updated" would stay up: seen below
    pg.evaluate("window.__phases = []; setInterval(() => window.__phases.push(UpdateNotice.phase), 50)")
    standby(site)
    assert banner(pg, "soon") == SOON
    standby(site, role="gone")                              # the standby stopped: no handover
    banner(pg, "")
    assert "updated" not in pg.evaluate("window.__phases")
    time.sleep(2.5)                                         # and it stays off: never "Updated"
    assert pg.locator("#update-banner").is_hidden()
    assert pg.evaluate("UpdateNotice.phase") == ""
    assert pg.evaluate("window.__marker") == 1              # no reload either
    assert pg.errors == []


def test_no_banner_without_a_real_handover_coming(site, browser):
    pg = open_page(browser, site)
    standby(site, holder="task/me")                         # this task's own beacon (it took over): not news
    time.sleep(2.5)
    assert pg.locator("#update-banner").is_hidden()
    assert pg.evaluate("UpdateNotice.phase") == ""
    site.cad.update_notice.planned()                        # a memwatch planned handover is one
    assert banner(pg, "soon") == SOON


def test_it_fits_a_phone(site, browser):
    pg = open_page(browser, site, width=390, height=844)
    standby(site)
    banner(pg, "soon")
    box = pg.locator("#update-banner").bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= 390 and box["y"] < 844 / 2
    assert pg.evaluate("(() => { const b = document.getElementById('update-banner');"
                       " return b.scrollWidth <= b.clientWidth && document.documentElement.scrollWidth <= 390; })()")
    assert pg.evaluate("getComputedStyle(document.getElementById('update-banner')).whiteSpace") != "nowrap"
    site.cad.update_notice.draining()
    assert banner(pg, "now") == NOW
    assert pg.locator("#update-banner").bounding_box()["width"] <= 390
