"""The connection-lost banner (live.js LiveConn): calm, no grey-out, nothing replayed.

Headless Chromium against a real WebServer and CAD (skipped where Playwright isn't installed). The hub's answers are
faked per request (no answer, 502, Cloudflare's 530 page, the hub's own 503 {updating}). Everything here is made up.
"""
import json
import time

import pytest

from tests.test_reminders_ui import browser  # noqa: F401  (fixture)
from tests.test_settings_no_redraw import Site

CF530 = "<html><body><h1>Error 1033</h1><p>Argo Tunnel error</p></body></html>"


@pytest.fixture
def site(tmp_path, monkeypatch):
    from sizeup.cad.automode import AutoDispatch
    monkeypatch.setattr(AutoDispatch, "hand_dispatch", lambda self: None)
    s = Site(tmp_path, monkeypatch)
    yield s
    s.ws.shutdown()


class Page:
    def __init__(self, browser, site, init="", size=(1400, 900)):
        self.ctx = browser.new_context(viewport={"width": size[0], "height": size[1]})
        self.pg = pg = self.ctx.new_page()
        pg.set_default_timeout(15000)
        self._mode = "ok"
        self.writes = []
        pg.route(lambda url: not url.startswith(site.base), lambda route: route.abort())
        pg.route(lambda url: url.startswith(site.base + "/api/"), self.handle)
        # no push stream (an open one outlives a faked outage): the page falls back to its polls, which the faults reach
        pg.add_init_script("try { localStorage.setItem('sizeup.cad.operator', 'JD'); } catch (e) {}"
                           "window.EventSource = class { constructor() { this.readyState = 0; } close() {} };" + init)
        pg.goto(site.base + "/cad")
        pg.wait_for_function("typeof cad !== 'undefined' && cad.state && window.LiveConn")

    @property
    def mode(self):
        return self._mode

    @mode.setter
    def mode(self, m):                                # "net": the network is gone (an open stream dies too)
        self._mode = m
        self.ctx.set_offline(m == "net")

    def handle(self, route):
        req = route.request
        if req.method != "GET":
            self.writes.append(req.url)
        m = self.mode
        if m == "ok":
            return route.continue_()
        if m == "net":
            return route.abort()
        if m == "updating":
            return route.fulfill(status=503, content_type="application/json", body=json.dumps({"error": "x", "updating": True}))
        if m == "502":
            return route.fulfill(status=502, content_type="text/plain", body="Bad gateway")
        return route.fulfill(status=530, content_type="text/html", body=CF530)

    def banner(self):
        return self.pg.locator(".conn-banner")

    def text(self):
        return self.banner().inner_text()


@pytest.fixture
def p(browser, site):
    made = []

    def make(**kw):
        x = Page(browser, site, **kw)
        made.append(x)
        return x
    yield make
    for x in made:
        x.ctx.close()


def test_a_blip_shows_and_disables_nothing(p):
    x = p()
    x.pg.evaluate("window.__seen = 0; new MutationObserver(() => { if (document.querySelector('.conn-banner, .reconnect-pill')) window.__seen++; })"
                  ".observe(document.body, { childList: true, subtree: true })")
    for _ in range(2):                                # the page is polling (every 2 s) by now: line up with a poll
        with x.pg.expect_response(lambda r: "/api/cad/state" in r.url, timeout=20000):
            pass
    x.mode = "net"                                    # the polls at +2 s and +4 s fail; the one at +6 s gets through
    x.pg.wait_for_timeout(4500)
    x.mode = "ok"
    x.pg.wait_for_timeout(3500)                       # (down for about 4 s: under 5 s; the old pill showed at 1.5 s)
    assert x.pg.evaluate("window.__seen") == 0 and x.banner().count() == 0 and x.pg.locator('.reconnect-pill').count() == 0
    assert not x.pg.evaluate("document.documentElement.classList.contains('conn-lost')")
    assert x.pg.locator("[data-conn-off]").count() == 0 and x.pg.locator("button:disabled[title='Waiting for connection']").count() == 0


@pytest.mark.parametrize("mode,code", [("net", "no answer"), ("502", "502"), ("530", "530")])
def test_lost_for_over_5_s_is_a_banner_with_the_last_update_the_tint_and_buttons_off(p, mode, code):
    x = p()
    before = time.time()
    x.mode = mode
    x.banner().wait_for(timeout=40000)
    assert time.time() - before >= 4.5
    t = x.text()
    assert t.startswith("Connection lost — showing info from ") and t.endswith("Reconnecting…"), t
    assert "update" not in t.lower()
    for tech in ("503", "502", "530", "hub", "stream", "SSE", "Cloudflare"):
        assert tech not in t
    assert code in x.banner().get_attribute("title")  # the details: hover only
    assert x.pg.evaluate("document.documentElement.classList.contains('conn-lost')")
    assert float(x.pg.evaluate("getComputedStyle(document.querySelector('#q-active')).opacity")) < 1
    b = x.pg.locator("#new-form button[type=submit]")
    assert b.is_disabled() and b.get_attribute("title") == "Waiting for connection"
    assert x.pg.locator("#new-incident").is_enabled()  # what needs no server stays usable
    assert x.pg.evaluate("document.body.scrollWidth <= innerWidth")
    x.mode = "ok"
    x.banner().wait_for(state="detached")
    assert b.is_enabled() and b.get_attribute("title") != "Waiting for connection"


def test_a_real_update_has_its_own_words(p):
    x = p()
    x.mode = "updating"
    x.banner().wait_for(timeout=40000)
    assert x.text() == "sizeup is updating — back in a few seconds"
    assert "Reconnecting" not in x.text() and "Retry" not in x.text()


def test_after_a_minute_it_says_check_the_internet_and_retry_now_asks_again(p):
    x = p(init="window.SIZEUP_CONN_HINT_MS = 7000;")   # (the 60 s, shortened)
    x.mode = "net"
    x.banner().wait_for(timeout=40000)
    assert x.banner().locator(".conn-hint").is_hidden() and x.banner().locator(".conn-retry").is_hidden()
    x.banner().locator(".conn-hint").wait_for(state="visible", timeout=8000)
    assert x.banner().locator(".conn-hint").inner_text() == "Check your internet connection"
    btn = x.banner().locator(".conn-retry")
    assert btn.inner_text() == "Retry now" and btn.bounding_box()["height"] >= 44
    x.mode = "ok"
    n0 = x.pg.evaluate("performance.getEntriesByType('resource').length")
    btn.click()                                       # asks at once, not at the next 2 s poll
    x.banner().wait_for(state="detached", timeout=1500)
    assert x.pg.evaluate("performance.getEntriesByType('resource').length") > n0


def test_reconnect_shows_a_toast_that_goes_and_the_data_catches_up(p, site):
    x = p()
    x.mode = "net"
    x.banner().wait_for(timeout=40000)
    site.cad.create({"type": "ALARM", "subtype": "CO-RESD", "address": "12 Sample St", "operator": "JD"})
    x.mode = "ok"
    x.pg.locator(".toast", has_text="Reconnected").wait_for(timeout=6000)
    assert x.banner().count() == 0
    x.pg.locator(".toast", has_text="Reconnected").wait_for(state="detached", timeout=6000)
    x.pg.locator("#q-pending, #q-active", has_text="12 Sample St").first.wait_for(timeout=6000)


def test_typed_text_survives_a_drop_and_is_not_sent_by_itself(p):
    x = p()
    x.pg.click("#new-incident")
    x.pg.fill("#f-address", "77 Made Up Ave")
    x.pg.fill("#f-remarks", "caller says smoke")
    x.mode = "net"
    x.banner().wait_for(timeout=40000)
    assert x.pg.input_value("#f-address") == "77 Made Up Ave" and x.pg.input_value("#f-remarks") == "caller says smoke"
    assert x.pg.locator("#new-form button[type=submit]").is_disabled()
    x.mode = "ok"
    x.banner().wait_for(state="detached", timeout=8000)
    x.pg.wait_for_timeout(2500)
    assert x.pg.input_value("#f-address") == "77 Made Up Ave" and x.pg.input_value("#f-remarks") == "caller says smoke"
    assert x.pg.locator("#new-form button[type=submit]").is_enabled()   # pressed again by the person
    assert x.writes == []                                               # nothing replayed


def count(site):
    return site.cad.store.db.execute("SELECT COUNT(*) FROM incidents WHERE address LIKE '78 Made Up%'").fetchone()[0]


def test_a_write_the_hub_refused_as_updating_is_sent_again_and_applied_once(p, site):
    x = p()
    x.pg.click("#new-incident")
    x.pg.fill("#f-address", "77 Made Up Ave")
    x.mode = "updating"                               # refused before anything was done
    x.pg.evaluate("() => { api('POST', '/api/cad/incident', {type: 'ALARM', subtype: 'CO-RESD', address: '78 Made Up Ave', operator: 'JD'})"
                  ".then(() => { window.__res = 'ok'; }, (e) => { window.__res = e.message; }); }")
    x.pg.wait_for_timeout(2500)
    assert x.pg.evaluate("window.__res") is None        # still trying
    n = len(x.writes)
    assert n >= 1 and count(site) == 0                # refused: nothing applied yet
    x.mode = "ok"
    x.pg.wait_for_function("window.__res !== undefined", timeout=15000)
    assert x.pg.evaluate("window.__res") == "ok"        # sent again, by itself, and it went through
    assert x.pg.input_value("#f-address") == "77 Made Up Ave"
    assert count(site) == 1                           # applied once
    assert len(x.writes) == n + 1                     # exactly one more send, the one that succeeded


def test_a_write_with_no_answer_is_not_sent_again_and_its_button_comes_back(p):
    x = p()
    x.pg.click("#new-incident")
    x.pg.fill("#f-address", "77 Made Up Ave")
    x.mode = "net"
    x.pg.evaluate("() => { api('POST', '/api/cad/incident', {address: 'x'}).then(() => { window.__res = 'ok'; }, () => { window.__res = 'err'; }); }")
    x.pg.wait_for_function("window.__res !== undefined", timeout=5000)
    assert x.pg.evaluate("window.__res") == "err"
    x.mode = "ok"
    x.pg.wait_for_timeout(3000)
    assert len(x.writes) == 1                         # sent once (it never got an answer), never again
    assert x.pg.locator("#new-create").is_enabled() and x.pg.locator("#new-create[aria-busy]").count() == 0
    assert x.pg.input_value("#f-address") == "77 Made Up Ave"


def test_the_banner_fits_a_phone(p):
    x = p(size=(390, 800), init="window.SIZEUP_CONN_HINT_MS = 7000;")
    x.mode = "net"
    x.banner().locator(".conn-hint").wait_for(state="visible", timeout=40000)
    box = x.banner().bounding_box()
    vw = x.pg.evaluate("innerWidth")
    assert box["x"] >= 0 and box["x"] + box["width"] <= vw
    assert box["height"] <= 150                                         # a few short lines at most
    assert x.banner().locator(".conn-retry").bounding_box()["height"] >= 44
    assert x.pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
