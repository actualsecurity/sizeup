"""A tab on an old build offers a reload, and reloads itself at a safe moment (#1042: sizeup/web/static/stale-tab.js).

The page carries the build it was served as (<meta name="sizeup-build">), every state push the hub's (SIZEUP_BUILD).
Without a browser: both are rendered. In headless Chromium against a real WebServer and CAD (skipped where Playwright
isn't installed, as on CI): the chip, its click, the automatic reload, what blocks it (sound, a dialog, a field, a write
in flight), what a reload keeps, and the loop guard. Builds here are invented."""
import json
import re
import time
import urllib.request

import pytest

from tests.test_live_player_ui import tone
from tests.test_reminders_ui import browser  # noqa: F401  (fixture)
from tests.test_settings_no_redraw import STATIC, Site

OLD, NEW = "aaaa1111", "bbbb2222"
NOW = "window.SIZEUP_STALE_STABLE_MS = 0; "                       # (the 30 s a build is seen before it counts: not waited for here)
FAST = NOW + "window.SIZEUP_STALE_GRACE_MS = 0; window.SIZEUP_STALE_EVERY_MS = 150; window.SIZEUP_STALE_GAP_MS = 0;"


@pytest.fixture
def site(tmp_path, monkeypatch):
    from sizeup.cad.automode import AutoDispatch
    monkeypatch.setattr(AutoDispatch, "hand_dispatch", lambda self: None)
    monkeypatch.setenv("SIZEUP_BUILD", OLD)
    s = Site(tmp_path, monkeypatch)
    s.setenv = monkeypatch.setenv
    yield s
    s.ws.shutdown()


def get(site, path):
    with urllib.request.urlopen(site.base + path, timeout=10) as r:
        return r.read().decode()


def deploy(site, build=NEW):
    """The hub is now on another build: its state says so; a page loaded from now on is of it."""
    site.setenv("SIZEUP_BUILD", build)


def open_page(browser, site, init="", path="/cad"):
    ctx = browser.new_context(viewport={"width": 1600, "height": 1000})
    pg = ctx.new_page()
    pg.set_default_timeout(15000)
    pg.route(lambda url: not url.startswith(site.base), lambda route: route.abort())
    pg.errors, pg.loads = [], []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.on("request", lambda r: pg.loads.append(r.url) if r.resource_type == "document" else None)
    pg.add_init_script("try { localStorage.setItem('sizeup.cad.operator', 'JD'); } catch (e) {}" + init)
    pg.goto(site.base + path)
    pg.wait_for_function("typeof cad !== 'undefined' && cad.state && window.StaleTab")
    pg.evaluate("window.__marker = 1")
    return pg


def reloaded(pg, timeout=8000):
    pg.wait_for_function("window.__marker === undefined", timeout=timeout)
    pg.wait_for_function("typeof cad !== 'undefined' && cad.state && window.StaleTab")


def not_reloaded(pg, seconds=2.0):
    time.sleep(seconds)
    assert pg.evaluate("window.__marker") == 1


def chip_shown(pg):
    pg.wait_for_function("!document.getElementById('new-ver').hidden")
    return pg.locator("#new-ver").inner_text()


# ---- without a browser ---------------------------------------------------------------------------------------------

def test_the_page_and_the_state_carry_the_build(site):
    assert re.search(r'<meta name="sizeup-build" content="aaaa1111">', get(site, "/cad"))
    assert json.loads(get(site, "/api/cad/state"))["build"] == OLD
    deploy(site)
    assert 'content="bbbb2222"' in get(site, "/cad") and json.loads(get(site, "/api/cad/state"))["build"] == NEW


def test_the_live_player_tells_if_it_is_busy_and_only_that():
    src = (STATIC / "live-player.js").read_text()
    assert re.search(r"busy: \(\) => !!\(st\.cur \|\| st\.over \|\| st\.live\.size \|\| st\.held", src)


# ---- the chip ------------------------------------------------------------------------------------------------------

def test_a_match_shows_no_chip_and_a_mismatch_shows_it(site, browser):
    pg = open_page(browser, site, NOW)
    time.sleep(2.5)                                               # a few pushes
    assert pg.locator("#new-ver").is_hidden()
    deploy(site)
    assert chip_shown(pg) == "New version · Reload"
    assert "tap" in pg.locator("#new-ver").get_attribute("title")          # the reason on hover only
    deploy(site, OLD)                                             # back on the page's own build: the chip goes
    pg.wait_for_function("document.getElementById('new-ver').hidden")
    assert pg.errors == []


def test_the_chip_click_reloads(site, browser):
    pg = open_page(browser, site, NOW)
    deploy(site)
    chip_shown(pg)
    pg.click("#new-ver")
    reloaded(pg)
    assert pg.evaluate("document.querySelector('meta[name=sizeup-build]').content") == NEW
    assert pg.locator("#new-ver").is_hidden()


# ---- the automatic reload --------------------------------------------------------------------------------------------

def test_it_waits_out_the_grace_period(site, browser):
    pg = open_page(browser, site, NOW + "window.SIZEUP_STALE_GRACE_MS = 60000; window.SIZEUP_STALE_EVERY_MS = 150;")
    deploy(site)
    chip_shown(pg)
    not_reloaded(pg, 2.5)


def test_it_reloads_at_a_safe_moment_and_keeps_the_view(site, browser):
    pg = open_page(browser, site, FAST, path="/cad#radio")
    pg.evaluate("localStorage.setItem('sizeup.test.view', 'kept')")
    url = pg.url
    assert url.endswith("/cad#radio")
    deploy(site)
    reloaded(pg)
    assert pg.url == url                                          # URL and hash
    assert pg.evaluate("localStorage.getItem('sizeup.test.view')") == "kept"
    assert pg.evaluate("document.querySelector('meta[name=sizeup-build]').content") == NEW
    assert len([u for u in pg.loads if u.endswith("/cad")]) >= 2
    assert pg.errors == []


def test_it_keeps_the_view_the_incident_and_the_map(site, browser):
    code, inc = site.j("POST", "/api/cad/incident", {"type": "SERVICE", "subtype": "LIFT", "address": "1 Example Street",
                                                      "received_via": "PHONE", "operator": "JD"})
    assert code == 200, inc
    pg = open_page(browser, site, FAST, path=f"/cad#dispatch/{inc['id']}")
    pg.wait_for_function("document.querySelector('#dispatch-open')?.classList.contains('active') || location.hash.includes('dispatch')")
    before = pg.evaluate("({hash: location.hash, ls: Object.entries(localStorage).sort().map(String).join('|')})")
    deploy(site)
    reloaded(pg)
    pg.wait_for_function("typeof cad !== 'undefined' && cad.state")
    after = pg.evaluate("({hash: location.hash, ls: Object.entries(localStorage).sort().map(String).join('|')})")
    assert after["hash"] == before["hash"] and str(inc["id"]) in after["hash"]
    assert after["ls"] == before["ls"]                            # the map position and the folds live here


def test_it_does_not_reload_while_audio_plays(site, browser):
    import base64
    pg = open_page(browser, site, FAST)
    uri = "data:audio/wav;base64," + base64.b64encode(tone(30.0)).decode()
    pg.evaluate("""(u) => { const a = new Audio(u); a.muted = true; a.loop = true; window.__a = a; document.body.append(a); return a.play(); }""", uri)
    pg.wait_for_function("!window.__a.paused")
    deploy(site)
    chip_shown(pg)
    not_reloaded(pg)
    pg.evaluate("window.__a.pause()")
    reloaded(pg)


def test_it_does_not_reload_while_the_connection_is_down(site, browser):
    pg = open_page(browser, site, FAST)
    pg.evaluate("LiveConn.lost = () => true")                     # (the connection is down: LiveConn.lost() is what it asks)
    deploy(site)
    chip_shown(pg)
    not_reloaded(pg, 3.0)                                         # past the grace and several safe-moment checks
    pg.evaluate("LiveConn.lost = () => false")
    reloaded(pg)                                                  # up again: it goes


def test_it_does_not_reload_while_the_live_player_is_busy(site, browser):
    pg = open_page(browser, site, FAST)
    assert pg.evaluate("LivePlayer.busy()") is False              # idle: not busy
    pg.evaluate("window.__realBusy = LivePlayer.busy; LivePlayer.busy = () => true")      # live streaming, held, or waiting
    deploy(site)
    chip_shown(pg)
    not_reloaded(pg)
    pg.evaluate("LivePlayer.busy = window.__realBusy")
    reloaded(pg)


def test_it_does_not_reload_with_a_dialog_open(site, browser):
    pg = open_page(browser, site, FAST)
    pg.evaluate("UI.dialog.open(document.getElementById('peek-overlay'))")
    deploy(site)
    chip_shown(pg)
    not_reloaded(pg)
    pg.evaluate("UI.dialog.close(document.getElementById('peek-overlay'))")
    reloaded(pg)


def test_it_does_not_reload_while_typing_in_a_field(site, browser):
    pg = open_page(browser, site, FAST)
    pg.focus("#operator")
    pg.keyboard.type("K")
    deploy(site)
    chip_shown(pg)
    not_reloaded(pg)
    pg.evaluate("document.activeElement.blur()")
    reloaded(pg)


def test_it_does_not_reload_while_a_write_is_in_flight(site, browser):
    pg = open_page(browser, site, FAST)
    held = []

    def hold(route):
        held.append(route)
    pg.route(site.base + "/api/cad/test-write", hold)
    pg.evaluate("() => { fetch('/api/cad/test-write', {method: 'POST', body: '{}'}).catch(() => {}); }")
    for _ in range(100):                                          # (the handler runs while the page's events are pumped)
        if held:
            break
        pg.wait_for_timeout(50)
    assert held
    deploy(site)
    chip_shown(pg)
    not_reloaded(pg)
    held[0].fulfill(status=200, body="{}", content_type="application/json")
    reloaded(pg)


# ---- the loop guard ----------------------------------------------------------------------------------------------------

def test_one_automatic_reload_per_build(site, browser):
    """The reloaded page still says the old build (a cached page, an image that didn't change): no second automatic
    reload for that build; the chip stays. Another build is one more."""
    pg = open_page(browser, site, FAST)
    stale = {"on": True}

    def page(route):
        r = route.fetch()
        body = r.text()
        if stale["on"]:
            body = body.replace(f'content="{NEW}"', f'content="{OLD}"')
        route.fulfill(response=r, body=body)
    pg.route(site.base + "/cad", page)
    deploy(site)
    reloaded(pg)                                                  # the one
    pg.evaluate("window.__marker = 1")
    chip_shown(pg)                                                # still the old build's page: the chip
    n = len(pg.loads)
    time.sleep(3)
    assert pg.evaluate("window.__marker") == 1 and len(pg.loads) == n
    stale["on"] = False
    deploy(site, "cccc3333")                                      # a newer build: one more
    reloaded(pg)
    assert pg.evaluate("document.querySelector('meta[name=sizeup-build]').content") == "cccc3333"
    assert pg.locator("#new-ver").is_hidden()


def test_no_automatic_reload_right_after_another(site, browser):
    pg = open_page(browser, site, FAST.replace("GAP_MS = 0", "GAP_MS = 600000"))
    pg.evaluate("sessionStorage.setItem('sizeup.stale-tab.reload', JSON.stringify({build: 'older', at: Date.now()}))")
    deploy(site)
    chip_shown(pg)
    not_reloaded(pg)


# ---- a rolling deploy: not a new build until it is steady --------------------------------------------------------

def test_an_old_task_pushing_during_a_handover_is_no_news(site, browser):
    """A tab already on the new build gets a few pushes from the old task: no chip, no reload back."""
    deploy(site)                                                  # the page is of NEW
    pg = open_page(browser, site, "window.SIZEUP_STALE_STABLE_MS = 4000;" + FAST.split("; ", 1)[1])
    assert pg.evaluate("StaleTab.mine") == NEW
    deploy(site, OLD)                                             # the old task answers a while ...
    time.sleep(2.0)
    assert pg.locator("#new-ver").is_hidden()
    deploy(site, NEW)                                             # ... then the new one again: what built up is gone
    time.sleep(3.5)
    deploy(site, OLD)
    time.sleep(2.0)
    assert pg.locator("#new-ver").is_hidden()
    not_reloaded(pg, 1.0)


def test_a_build_seen_steadily_gets_the_chip_and_then_the_reload(site, browser):
    pg = open_page(browser, site, "window.SIZEUP_STALE_STABLE_MS = 2500;" + FAST.split("; ", 1)[1])
    deploy(site)
    time.sleep(1.2)
    assert pg.locator("#new-ver").is_hidden()                     # not yet steady
    chip_shown(pg)
    reloaded(pg)


def test_a_build_this_tab_left_is_never_offered_again(site, browser):
    pg = open_page(browser, site, FAST)
    deploy(site)
    reloaded(pg)                                                  # OLD -> NEW
    pg.evaluate("window.__marker = 1")
    deploy(site, OLD)                                             # an old task pushes, steadily
    time.sleep(2.5)
    assert pg.locator("#new-ver").is_hidden()
    not_reloaded(pg, 0.5)


# ---- unsaved edits ---------------------------------------------------------------------------------------------------

def test_it_does_not_reload_with_a_registered_edit_open(site, browser):
    pg = open_page(browser, site, FAST)
    pg.evaluate("window.__edit = true; StaleTab.editing('test', () => window.__edit)")
    deploy(site)
    chip_shown(pg)
    not_reloaded(pg)
    pg.evaluate("window.__edit = false")
    reloaded(pg)


def test_the_modules_with_edit_modes_report_them():
    assert 'StaleTab.editing("response-config", () => !!cad.rcEditing)' in (STATIC / "cad.js").read_text()
    assert 'StaleTab.editing("intel-notes", () => st.editing !== null)' in (STATIC / "intel-notes.js").read_text()
    reg = {"radio-nav.js": "st.edit || st.vedit", "radios-panel.js": "p.editing || p.rangeEdit",
           "preplan.js": "!!st.edit", "radio-controls.js": "ag.edit"}
    for f, expr in reg.items():
        assert re.search(r"StaleTab\.editing\([^\n]*" + re.escape(expr), (STATIC / f).read_text()), f
    assert 'StaleTab.editing("radio-notes"' in (STATIC / "radio-controls.js").read_text()


def test_it_does_not_reload_with_the_new_call_form_open(site, browser):
    pg = open_page(browser, site, FAST)
    pg.click("#new-incident")
    pg.wait_for_function("!document.getElementById('new-form').hidden")
    pg.evaluate("document.activeElement.blur()")                  # (not the focus that holds it: the form)
    deploy(site)
    chip_shown(pg)
    not_reloaded(pg)
    pg.click("#new-cancel")
    pg.wait_for_function("document.getElementById('new-form')?.hidden !== false")      # (closed, or the page already reloaded)
    reloaded(pg)


def test_it_does_not_reload_with_a_note_typed(site, browser):
    pg = open_page(browser, site, FAST)
    assert pg.evaluate("!!document.querySelector('#note-form textarea, #note-form input[type=text]')")
    pg.evaluate("document.querySelector('#note-form textarea, #note-form input[type=text]').value = 'half a note'")
    deploy(site)
    chip_shown(pg)
    not_reloaded(pg)
    pg.evaluate("document.querySelector('#note-form textarea, #note-form input[type=text]').value = ''")
    reloaded(pg)


# ---- a write that never settles --------------------------------------------------------------------------------------

def test_a_write_that_never_settles_stops_blocking(site, browser):
    pg = open_page(browser, site, FAST + "window.SIZEUP_STALE_WRITE_MS = 2000;")
    held = []
    pg.route(site.base + "/api/cad/test-write", lambda route: held.append(route))
    pg.evaluate("() => { fetch('/api/cad/test-write', {method: 'POST', body: '{}'}).catch(() => {}); }")
    for _ in range(100):
        if held:
            break
        pg.wait_for_timeout(50)
    assert held
    deploy(site)
    chip_shown(pg)
    time.sleep(0.8)
    assert pg.evaluate("window.__marker") == 1                    # in flight: blocked
    reloaded(pg, 10000)                                           # 2 s on: it no longer counts, never answered


@pytest.mark.parametrize("age_s, shown", [(60, False), (7200, True)])
def test_a_left_build_is_offered_again_after_an_hour(site, browser, age_s, shown):
    """A deliberate rollback: the build this tab left long ago is news again; one left a minute ago is not. (One hub
    per case: a page opened right after the build was put back found the hub's last push still the other one.)"""
    pg = open_page(browser, site, NOW)
    pg.evaluate("([b, at]) => sessionStorage.setItem('sizeup.stale-tab.reload', JSON.stringify({left: [{b, at}]}))",
                [NEW, int((time.time() - age_s) * 1000)])
    deploy(site)
    # the push that carries NEW is handled once cad.state says so (onState sets it, then calls StaleTab.seen, in one
    # task): wait for that, not a sleep against the push cadence, which slows under load
    pg.wait_for_function(f"cad.state && cad.state.build === {NEW!r}")
    if shown:
        chip_shown(pg)
    assert pg.locator("#new-ver").is_visible() is shown


def test_the_run_card_editor_blocks_it(site, browser):
    pg = open_page(browser, site, FAST)
    pg.evaluate("cad.rcEditing = 'STRU'")                         # a run card open in the editor
    assert pg.evaluate("StaleTab.safe()") is False
    pg.evaluate("cad.rcEditing = null")
    assert pg.evaluate("StaleTab.safe()") is True
