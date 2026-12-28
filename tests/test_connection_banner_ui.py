"""The connection-lost banner (live.js LiveConn): calm, no grey-out, nothing replayed.

Headless Chromium against a real WebServer and CAD (skipped where Playwright isn't installed). The hub's answers are
faked per request (no answer, 502, Cloudflare's 530 page, the hub's own 503 {updating}). Everything here is made up.
"""
import json
import time
from pathlib import Path

import pytest

from tests.test_reminders_ui import browser  # noqa: F401  (fixture)
from tests.test_settings_no_redraw import Site

STATIC = Path(__file__).resolve().parent.parent / "sizeup" / "web" / "static"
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
        if m == "hang":                               # held: no answer, ever (until the page gives up on it)
            return
        if m == "html503":                            # a plain 503 page: not the hub's {updating}
            return route.fulfill(status=503, content_type="text/html", body="<html>Service Unavailable</html>")
        if m == "500json":                            # the hub's own error: shown as it is
            return route.fulfill(status=500, content_type="application/json", body=json.dumps({"error": "boom"}))
        if m == "updating":
            return route.fulfill(status=503, content_type="application/json", body=json.dumps({"error": "x", "updating": True}))
        if m == "partial" and req.method == "POST" and req.url.endswith("/api/cad/incident"):
            # it landed, then the lease went (#1100): 409 {partial}
            route.fetch()
            return route.fulfill(status=409, content_type="application/json",
                                 body=json.dumps({"error": "Partly saved: reload", "partial": True}))
        if m == "partial":
            return route.continue_()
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
    x.pg.evaluate("window.__up = LiveConn.up; LiveConn.up = () => {}")    # (the page's own polls would cut this short)
    x.pg.evaluate("LiveConn.down(0, false)")
    x.pg.wait_for_timeout(4200)                       # under 5 s (the old pill showed at 1.5 s)
    x.pg.evaluate("LiveConn.up = window.__up; LiveConn.up()")
    x.pg.wait_for_timeout(1500)
    assert x.pg.evaluate("window.__seen") == 0 and x.banner().count() == 0 and x.pg.locator('.reconnect-pill').count() == 0
    assert not x.pg.evaluate("document.documentElement.classList.contains('conn-lost')")
    assert x.pg.locator("[data-conn-off]").count() == 0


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
    x.pg.wait_for_function("(c) => document.querySelector('.conn-banner').title.includes(c)", arg=code, timeout=10000)   # the details: hover only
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
    x = p(init="window.SIZEUP_CONN_HINT_MS = 14000;")  # (the 60 s, shortened)
    x.mode = "net"
    x.banner().wait_for(timeout=40000)
    assert x.banner().locator(".conn-hint").is_hidden() and x.banner().locator(".conn-retry").is_hidden()
    x.banner().locator(".conn-hint").wait_for(state="visible", timeout=15000)
    assert x.banner().locator(".conn-hint").inner_text() == "Check your internet connection"
    btn = x.banner().locator(".conn-retry")
    assert btn.inner_text() == "Retry now" and btn.bounding_box()["height"] >= 44
    x.mode = "ok"
    n0 = x.pg.evaluate("performance.getEntriesByType('resource').length")
    with x.pg.expect_response(lambda r: "/api/cad/state" in r.url, timeout=1000):   # asks at once, not at the next 2 s poll
        btn.click()
    assert x.pg.evaluate("performance.getEntriesByType('resource').length") > n0
    x.banner().wait_for(state="detached", timeout=8000)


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


def test_a_write_that_partly_landed_is_not_sent_again_and_the_state_is_asked_for(p, site):
    """#1100: 409 {partial} (refused after part of it was saved): never sent again by itself, a terse error, and the
    state asked for at once (what is there now)."""
    x = p()
    x.pg.evaluate("() => { window.__refreshed = 0; const r = cad.live.refresh;"
                  " cad.live.refresh = () => { window.__refreshed++; r(); }; }")
    x.mode = "partial"
    x.pg.evaluate("() => { api('POST', '/api/cad/incident', {type: 'ALARM', subtype: 'CO-RESD', address: '78 Made Up Ave', operator: 'JD'})"
                  ".then(() => { window.__res = 'ok'; }, (e) => { window.__res = e.message; }); }")
    x.pg.wait_for_function("window.__res !== undefined", timeout=10000)
    assert x.pg.evaluate("window.__res") == "Partly saved: reload"
    assert x.pg.evaluate("window.__refreshed") == 1
    x.pg.wait_for_timeout(3000)
    assert [w for w in x.writes if w.endswith("/api/cad/incident")] == [site.base + "/api/cad/incident"]   # sent once
    assert count(site) == 1                           # ... and applied once
    assert x.banner().count() == 0                    # not "updating", not "lost"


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


# -- what was found in review ----------------------------------------------------------------------------------------

# Every button the console page carries, decided: the ones that ask the server for something are held while the
# connection is down, the local ones (tabs, folds, filters, the live player, forms opening, Cancel / Back) are not.
# A button not named here fails this test: decide it (data-local / data-needs-server in its markup, or the lists).
HELD = {"new-ver", "sv-go", "il-refresh", "pi-reload", "new-create", "d-accept", "d-dismiss", "d-close", "d-reopen", "c-close",
        "d-here-note", "note-add", "note-premise", "edit-save", "a-add", "r-refresh", "r-preview", "r-dispatch",
        "u-recommend", "u-preview", "u-send", "rc-delete", "rc-save", "sv-note-add", "sv-pp-add",
        "be-add", "si-note-add", "sv-doc-add", "sv-photo-add"}
LOCAL = {"overview-open", "dispatch-open", "runcards-open", "lp-on", "sound", "fullscreen", "new-incident", "q-closed-toggle", "q-notice-toggle", "duty-toggle",
         "map", "cameras", "side", "stacked", "ov-swap", "rv-nav", "rn-vedit", "rn-fold", "rn-folds", "rn-edit", "rn-open", "rn-back",
         "rn-ours", "rn-older", "rv-clear", "rv-other-toggle", "calls", "notes", "preplan", "hydrants", "sv-intel", "sv-clear",
         "sv-prev", "sv-next", "24h", "7d", "30d", "all", "il-map-btn", "il-review", "il-clear", "il-prev", "il-next",
         "new-cancel", "f-caddr-same", "d-back", "d-edit", "c-cancel", "d-here-toggle", "d-cmts-only", "d-cmts-all", "d-cmts-new",
         "edit-cancel", "o-open", "o-cancel", "a-hint", "r-add-btn", "r-tickall", "r-joint", "u-open", "u-cancel", "d-events-toggle",
         "rc-add-kind", "rc-add-unit", "rc-add-all", "rc-new", "lp-pp", "lp-skip", "lp-tonow", "lp-live", "lp-ours", "lp-mute", "lp-set",
         "lp-off", "peek-open", "peek-close", "db-close"}


def down(x, mode="hang"):
    x.mode = mode
    x.banner().wait_for(timeout=40000)


def test_every_console_button_is_decided_and_held_or_not_accordingly(p):
    x = p()
    down(x)
    rows = x.pg.evaluate("""() => [...document.querySelectorAll('button, input[type=submit], input[type=button]')]
        .filter((b) => !b.closest('.conn-banner')).map((b) => [b.id || '', b.hasAttribute('data-conn-off'),
          b.hasAttribute('data-help') || b.classList.contains('help') || b.hasAttribute('aria-expanded') && !b.id])""")
    unknown = [r[0] for r in rows if r[0] and r[0] not in HELD | LOCAL]
    assert not unknown, f"decide these buttons (held or local while the connection is down): {unknown}"
    assert [r[0] for r in rows if r[0] in HELD and not r[1]] == []
    assert [r[0] for r in rows if r[0] in LOCAL and r[1]] == []
    anon = x.pg.evaluate("""() => [...document.querySelectorAll('button')].filter((b) => !b.id && !b.closest('.conn-banner'))
        .filter((b) => b.hasAttribute('data-conn-off')).map((b) => b.outerHTML.slice(0, 80))""")
    assert anon == [], anon                           # a button with no id: tabs, folds and help marks, never held
    # a button made later, by script, that asks the server for something, is held; a local one is not
    x.pg.evaluate("""() => { const a = document.createElement('button'); a.id = 'zz-act'; a.textContent = 'Send'; document.body.append(a);
                             const l = document.createElement('button'); l.id = 'zz-loc'; l.setAttribute('aria-expanded', 'false'); document.body.append(l); }""")
    x.pg.wait_for_function("document.getElementById('zz-act').hasAttribute('data-conn-off')", timeout=3000)
    assert not x.pg.evaluate("document.getElementById('zz-loc').hasAttribute('data-conn-off')")
    # held: a click does nothing, and says why; the page's own `disabled` is kept and untouched
    x.pg.evaluate("window.__c = 0; document.getElementById('zz-act').addEventListener('click', () => window.__c++)")
    x.pg.locator("#zz-act").click(force=True)
    assert x.pg.evaluate("window.__c") == 0
    x.pg.locator(".toast", has_text="Waiting for connection").wait_for(timeout=3000)
    x.pg.evaluate("document.getElementById('d-close').disabled = true")                       # the page's own state
    x.pg.evaluate("document.getElementById('d-accept').disabled = false")
    x.mode = "ok"
    x.banner().wait_for(state="detached", timeout=20000)
    assert x.pg.evaluate("document.getElementById('d-close').disabled") is True               # not re-enabled by the lift
    assert not x.pg.evaluate("document.getElementById('d-accept').hasAttribute('data-conn-off')")
    assert x.pg.evaluate("document.getElementById('zz-act').hasAttribute('aria-disabled')") is False


def test_a_hung_connection_with_no_pushes_still_shows_the_banner(p):
    x = p()
    for _ in range(2):
        with x.pg.expect_response(lambda r: "/api/cad/state" in r.url, timeout=20000):
            pass
    t = time.time()
    x.mode = "hang"                                   # every request held, nothing pushed, no error ever comes
    x.banner().wait_for(timeout=9000)
    assert time.time() - t <= 9
    assert x.text().startswith("Connection lost")


def test_a_flapping_link_is_one_banner_and_one_toast(p):
    x = p()
    for _ in range(2):
        with x.pg.expect_response(lambda r: "/api/cad/state" in r.url, timeout=20000):
            pass
    x.pg.evaluate("""() => { window.__gone = 0; window.__toasts = 0;
        new MutationObserver((ms) => { for (const m of ms) { for (const n of m.removedNodes) if (n.classList && n.classList.contains('conn-banner')) window.__gone++;
          for (const n of m.addedNodes) if (n.classList && n.classList.contains('toast') && /Reconnected/.test(n.textContent)) window.__toasts++; } })
          .observe(document.body, { childList: true, subtree: true }); }""")
    for _ in range(4):
        x.mode = "net"
        x.pg.wait_for_timeout(7500)
        x.mode = "ok"
        x.pg.wait_for_timeout(2500)
        assert x.banner().count() == 1               # still the same banner
    assert x.pg.evaluate("[window.__gone, window.__toasts]") == [0, 0]
    x.banner().wait_for(state="detached", timeout=15000)
    x.pg.locator(".toast", has_text="Reconnected").wait_for(timeout=3000)
    assert x.pg.evaluate("[window.__gone, window.__toasts]") == [1, 1]


def test_signing_out_while_the_banner_shows_is_not_a_reconnect(p):
    x = p()
    down(x)
    before = x.pg.evaluate("LiveConn.lastOk()")
    x.pg.evaluate("window.__t = 0; new MutationObserver((ms) => { for (const m of ms) for (const n of m.addedNodes) if (n.classList && n.classList.contains('toast')) window.__t++; }).observe(document.body, { childList: true, subtree: true })")
    x.pg.evaluate("SessionWatch._st.out = true; LiveConn.clear()")   # what session.js does on signed out
    x.pg.wait_for_timeout(1500)
    assert x.banner().count() == 0 and x.pg.evaluate("window.__t") == 0
    assert x.pg.evaluate("LiveConn.lastOk()") == before   # "showing info from" keeps its time
    assert "LiveConn.clear()" in (STATIC / "session.js").read_text()


def test_the_banner_text_is_written_once_for_screen_readers(p):
    x = p()
    down(x)
    x.pg.evaluate("window.__m = 0; new MutationObserver((ms) => { window.__m += ms.length; }).observe(document.querySelector('.conn-banner'), { subtree: true, childList: true, characterData: true, attributes: true })")
    x.pg.wait_for_timeout(3000)                       # six of the 500 ms checks
    assert x.pg.evaluate("window.__m") == 0


def test_a_plain_503_page_is_lost_not_updating_and_a_write_is_not_sent_again(p):
    x = p()
    x.mode = "html503"
    x.banner().wait_for(timeout=40000)
    assert x.text().startswith("Connection lost") and "updating" not in x.text()
    x.pg.evaluate("() => { api('POST', '/api/cad/incident', {address: 'x'}).then(() => { window.__res = 'ok'; }, (e) => { window.__res = e.message; }); }")
    x.pg.wait_for_function("window.__res !== undefined", timeout=5000)
    assert x.pg.evaluate("window.__res") == "Connection lost. Try again when it is back."
    n = len(x.writes)
    x.pg.wait_for_timeout(3000)
    assert len(x.writes) == n == 1


def test_a_502_on_a_write_is_not_sent_again(p):
    x = p()
    x.mode = "502"
    x.pg.evaluate("() => { api('POST', '/api/cad/incident', {address: 'x'}).then(() => { window.__res = 'ok'; }, (e) => { window.__res = e.message; }); }")
    x.pg.wait_for_function("window.__res !== undefined", timeout=5000)
    assert x.pg.evaluate("window.__res") == "Connection lost. Try again when it is back."
    x.pg.wait_for_timeout(3000)
    assert len(x.writes) == 1


def test_a_hub_error_with_its_own_message_is_shown_as_it_is(p):
    x = p()
    x.mode = "500json"
    x.pg.evaluate("() => { api('POST', '/api/cad/incident', {address: 'x'}).then(() => { window.__res = 'ok'; }, (e) => { window.__res = e.message; }); }")
    x.pg.wait_for_function("window.__res !== undefined", timeout=5000)
    assert x.pg.evaluate("window.__res") == "boom"    # not "lost", not retried
    x.pg.wait_for_timeout(2500)
    assert len(x.writes) == 1


def test_no_answer_on_an_acknowledge_says_it_in_plain_words(p):
    x = p()
    x.mode = "net"
    x.pg.evaluate("() => { api('POST', '/api/cad/incident', {address: 'x'}).then(() => { window.__res = 'ok'; }, (e) => { window.__res = e.message; }); }")
    x.pg.wait_for_function("window.__res !== undefined", timeout=5000)
    msg = x.pg.evaluate("window.__res")
    assert msg == "Connection lost. Try again when it is back." and "fetch" not in msg.lower() and "load failed" not in msg.lower()


def test_a_notice_of_a_deploy_makes_the_bar_say_updating(p):
    x = p()
    down(x)
    assert x.text().startswith("Connection lost")
    x.pg.evaluate("LiveConn.updating(true)")          # what #1091's notice calls
    assert x.text() == "sizeup is updating \u2014 back in a few seconds"
    x.pg.evaluate("LiveConn.updating(false)")
    assert x.text().startswith("Connection lost")


def test_the_unit_board_and_the_detail_are_tinted_the_map_is_not(p):
    x = p()
    down(x)
    op = lambda sel: float(x.pg.evaluate("(s) => getComputedStyle(document.querySelector(s)).opacity", sel))
    assert op("#units") < 1 and op("#q-active") < 1
    assert op("#ov-map") == 1                         # the map stays as it is


def test_enter_and_requestsubmit_in_a_form_send_nothing_while_down(p):
    x = p()
    x.pg.click("#new-incident")
    x.pg.fill("#f-address", "77 Made Up Ave")
    down(x)
    x.pg.focus("#f-address")
    x.pg.keyboard.press("Enter")                      # a field's own Enter
    x.pg.keyboard.press("Control+Enter")              # the form's shortcut (requestSubmit())
    x.pg.evaluate("document.getElementById('new-form').requestSubmit()")
    x.pg.wait_for_timeout(800)
    assert len(x.writes) == 0
    assert x.pg.input_value("#f-address") == "77 Made Up Ave"
    x.pg.evaluate("window.__sub = 0; document.getElementById('new-form').addEventListener('submit', () => { window.__sub++; })")
    x.pg.evaluate("document.getElementById('new-form').requestSubmit()")
    assert x.pg.evaluate("window.__sub") == 0         # stopped before anything else sees it


def test_cancel_close_and_x_are_local_and_so_are_the_map_controls(p):
    x = p()
    down(x)
    x.pg.evaluate("""() => {
        const add = (h) => { const d = document.createElement('div'); d.innerHTML = h; document.body.append(d); };
        add('<button id="t-cancel">Cancel</button><button id="t-x" aria-label="\u2715">\u2715</button>');
        add('<div role="dialog"><button id="t-close">Close</button></div>');
        add('<div class="maplibregl-ctrl maplibregl-ctrl-group"><button id="t-zoom" class="maplibregl-ctrl-zoom-in" type="button"></button></div>');
        add('<button id="t-send">Send</button><form><button id="t-closesub" type="submit">Close</button></form>');
    }""")
    x.pg.wait_for_timeout(800)
    held = lambda i: x.pg.evaluate("(i) => document.getElementById(i).hasAttribute('data-conn-off')", i)
    assert [i for i in ("t-cancel", "t-x", "t-close", "t-zoom") if held(i)] == []
    assert held("t-send") and held("t-closesub")      # a submit "Close" (close the call) is a server action


def test_a_button_removed_while_held_and_added_again_is_not_left_held(p):
    x = p()
    x.pg.evaluate("() => { const b = document.createElement('button'); b.id = 'zz-gone'; b.textContent = 'Send'; b.title = 'mine'; document.body.append(b); }")
    down(x)
    x.pg.wait_for_function("document.getElementById('zz-gone').hasAttribute('data-conn-off')", timeout=3000)
    x.pg.evaluate("window.__b = document.getElementById('zz-gone'); window.__b.remove()")
    x.mode = "ok"
    x.banner().wait_for(state="detached", timeout=20000)
    x.pg.evaluate("document.body.append(window.__b)")
    assert not x.pg.evaluate("window.__b.hasAttribute('data-conn-off') || window.__b.hasAttribute('aria-disabled')")
    assert x.pg.evaluate("window.__b.title") == "mine"


def test_waking_after_a_sleep_with_a_healthy_link_shows_nothing(p):
    x = p()
    for _ in range(2):
        with x.pg.expect_response(lambda r: "/api/cad/state" in r.url, timeout=20000):
            pass
    x.pg.evaluate("""() => { window.__seen = 0; window.__toast = 0;
        new MutationObserver((ms) => { for (const m of ms) for (const n of m.addedNodes) {
          if (n.classList && n.classList.contains('conn-banner')) window.__seen++;
          if (n.classList && n.classList.contains('toast')) window.__toast++; } }).observe(document.body, { childList: true, subtree: true }); }""")
    # asleep for 20 s with a healthy link: the clock jumps (as it does on waking; timers do not run while frozen)
    x.pg.evaluate("() => { const real = Date.now.bind(Date); window.__skew = 0; Date.now = () => real() + window.__skew; window.__skew += 20000; }")
    x.pg.wait_for_timeout(8000)
    assert x.pg.evaluate("[window.__seen, window.__toast]") == [0, 0]
    assert x.banner().count() == 0


def test_the_map_panel_buttons_that_only_act_on_the_page_are_local(p):
    import re
    # each is created with data-local right beside it (they never call the server: they stop following, close a panel, recentre)
    for name, pat in (("mapfollow.js", r'"Stop following"'), ("newcall-map.js", r'el\("button", "mini quiet", "Close"\)'),
                      ("cadmap.js", r'h\("button", "mini", text\)'), ("cadmap.js", r'h\("button", "cm-btn sm"\)')):
        src = (STATIC / name).read_text()
        i = re.search(pat, src).start()
        assert 'data-local' in src[i - 300:i + 400], (name, pat)
    ml = (STATIC / "maplayers.js").read_text()
    assert len(re.findall(r'aria-label", "Close"\);\s*\n\s*x\.setAttribute\("data-local"', ml)) == 3
    x = p()
    down(x)
    # whatever of them this page has drawn now is not held
    held = x.pg.evaluate("""() => [...document.querySelectorAll('.cm-btn, .ml-head button, .ac-follow button, .cm-pop button')]
        .filter((b) => b.hasAttribute('data-conn-off')).map((b) => b.className)""")
    assert held == []
