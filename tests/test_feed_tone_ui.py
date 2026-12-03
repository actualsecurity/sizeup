"""The console's tone (and optional speech) for a NEW county-feed incident (static/radio.js feedIncidents, live-player.js
duck) and its two controls in the Notify (talk alerts) panel. Headless Chromium against a real WebServer and CAD
(skipped where Playwright isn't installed); invented incidents only. The browser's sound and speech are stubbed: the
tests count the oscillators started and the utterances spoken."""
import time

import pytest

from tests.test_prealert_action_row import browser, site  # noqa: F401  (fixtures)

STUBS = """
window.__osc = 0; window.__said = []; window.__ducks = 0;
class FakeCtx {
  constructor() { this.state = 'running'; this.currentTime = 0; this.destination = {}; }
  resume() { return Promise.resolve(); }
  createGain() { return { gain: { setValueAtTime() {}, linearRampToValueAtTime() {}, exponentialRampToValueAtTime() {} }, connect(x) { return x; } }; }
  createOscillator() { window.__osc++; return { frequency: {}, connect(x) { return x; }, start() {}, stop() {} }; }
}
window.AudioContext = FakeCtx;
window.SpeechSynthesisUtterance = function (t) { this.text = t; };
Object.defineProperty(window, 'speechSynthesis', { value: { speak: (u) => window.__said.push(u.text) } });
"""
NOTES = 4          # the warble's notes: oscillators started per tone


def feed(site, address, n=[0]):
    n[0] += 1
    return site.cad.store.create_incident(address=address, type="ALARM", source="CAD feed",
                                          source_ref=f"feed:county:T{n[0]}", status="queued")


def open_console(browser, site, init=""):
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    ctx.add_init_script(STUBS + init)
    pg = ctx.new_page()
    pg.set_default_timeout(15000)
    pg.route("**/*", lambda route: route.continue_() if route.request.url.startswith(site.base) else route.abort())
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.goto(site.base + "/cad")
    pg.wait_for_function("window.Radio && Radio.feedIncidents && cad.state && cad.state.incidents")
    return pg


def tones(pg):
    return pg.evaluate("window.__osc") // NOTES


def push(pg, n=1):
    """Wait for n more state pushes (the console polls the hub)."""
    t = pg.evaluate("cad.state.time")
    pg.wait_for_function("(t) => cad.state.time > t", arg=t, timeout=15000)


def test_state_marks_a_feed_incident_by_its_source(site):
    iid = feed(site, "12 Example St")
    st = site.j("GET", "/api/cad/state")[1]
    [inc] = [i for i in st["incidents"] if i["id"] == iid]
    assert inc["source"] == "CAD feed" and inc["created_at"] > 0


def test_a_new_feed_incident_sounds_once_not_on_update_nor_reload(site, browser):
    feed(site, "1 Old Rd")                                    # there before the page opened: a reload, no tone
    pg = open_console(browser, site)
    push(pg)
    assert tones(pg) == 0
    iid = feed(site, "12 Example Street")
    pg.wait_for_function(f"window.__osc >= {NOTES}")
    time.sleep(0.5)
    assert tones(pg) == 1
    site.cad.store.update_incident(iid, {"remarks": "update"}, "JD")             # an update
    push(pg); push(pg)
    assert tones(pg) == 1
    pg.reload()                                                # a reload: every existing one is old news
    pg.wait_for_function("cad.state && cad.state.incidents && cad.state.incidents.length >= 2")
    push(pg)
    assert tones(pg) == 0
    assert pg.errors == []


def test_a_non_feed_incident_never_sounds_and_the_tone_can_be_turned_off(site, browser):
    pg = open_console(browser, site)
    push(pg)
    site.cad.store.create_incident(address="3 Test Ave", type="ALARM", source="manual", status="pending")
    push(pg); push(pg)
    assert tones(pg) == 0
    pg.evaluate("(() => { const a = JSON.parse(localStorage.getItem('sizeup.alerts') || '{}'); a.feedTone = false; localStorage.setItem('sizeup.alerts', JSON.stringify(a)); })()")
    pg.reload()
    pg.wait_for_function("window.Radio && cad.state && cad.state.incidents")
    push(pg)
    feed(site, "9 Sample Court")
    push(pg); push(pg)
    assert tones(pg) == 0


def test_the_tone_plays_over_the_live_player_and_ducks_it(site, browser):
    pg = open_console(browser, site)
    push(pg)
    pg.evaluate("() => { window.__d = []; const f = LivePlayer.duck; LivePlayer.duck = (ms) => { window.__d.push(ms); return f(ms); }; }")
    feed(site, "5 Invented Way")
    pg.wait_for_function("window.__d.length === 1")
    assert pg.evaluate("window.__d[0]") > 0 and tones(pg) == 1


def test_speech_is_off_by_default_and_says_type_and_place_once_when_on(site, browser):
    pg = open_console(browser, site)
    push(pg)
    assert pg.evaluate("JSON.parse(localStorage.getItem('sizeup.alerts') || 'null')") is None   # nothing saved: defaults
    feed(site, "12 Example Street")
    pg.wait_for_function(f"window.__osc >= {NOTES}")
    time.sleep(1.3)
    assert pg.evaluate("window.__said") == []                  # off by default
    pg.evaluate("Radio.mountAlerts(document.getElementById('alerts'))")
    pg.click("#alerts button")
    labels = pg.locator(".alerts-panel label.check")
    assert labels.filter(has_text="CAD Times incident: tone").locator("input").is_checked()
    speak = labels.filter(has_text="Speak type and location").locator("input")
    assert not speak.is_checked()
    speak.check()
    saved = pg.evaluate("JSON.parse(localStorage.getItem('sizeup.alerts'))")
    assert saved["feedSpeak"] is True and saved["feedTone"] is True
    feed(site, "14 Example Street")
    pg.wait_for_function("window.__said.length >= 1", timeout=15000)
    time.sleep(1.3)
    said = pg.evaluate("window.__said")
    assert len(said) == 1 and said[0].endswith("14 Example Street"), said
    push(pg); push(pg)
    assert len(pg.evaluate("window.__said")) == 1              # once per incident
    pg.reload()                                                # the settings stay (per browser, like the other alerts)
    pg.wait_for_function("window.Radio && cad.state && cad.state.incidents")
    assert pg.evaluate("JSON.parse(localStorage.getItem('sizeup.alerts')).feedSpeak") is True


def test_the_panel_shows_both_controls_with_their_defaults(site, browser):
    pg = open_console(browser, site)
    pg.click("#alerts button")
    tone = pg.locator(".alerts-panel label.check", has_text="CAD Times incident: tone")
    speak = pg.locator(".alerts-panel label.check", has_text="Speak type and location")
    assert tone.locator("input").is_checked() and not speak.locator("input").is_checked()
    assert tone.get_attribute("title") and speak.get_attribute("title")
    tone.locator("input").uncheck()
    assert pg.evaluate("JSON.parse(localStorage.getItem('sizeup.alerts')).feedTone") is False


def test_a_suspended_audio_context_queues_no_late_tone(site, browser):
    pg = open_console(browser, site, "window.AudioContext = class extends AudioContext { constructor() { super(); this.state = 'suspended'; } resume() { return Promise.resolve(); } };")
    push(pg)
    feed(site, "7 Quiet Lane")
    push(pg); push(pg)
    assert pg.evaluate("window.__osc") == 0
