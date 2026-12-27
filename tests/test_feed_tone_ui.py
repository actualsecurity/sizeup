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
  constructor() { this.state = 'running'; this.destination = {}; this._t0 = performance.now(); }
  get currentTime() { return (performance.now() - this._t0) / 1000; }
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
    return site.cad.store.create_incident(address=address, address_alert=address, type="ALARM", source="CAD feed",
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


def push(pg):
    """Wait for the next state push (the console polls the hub)."""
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


# -- an idle console never keeps the audio engine running (the admin's Mac, 2026-12-03: coreaudiod at ~216 % CPU) --------
# a context with the browser's states: suspended until a gesture resumes it (window.__resumeMs later), suspend() at once
SM_CTX = """
window.__ctxs = []; window.__oscStates = []; window.__resumeMs = 10; window.__reject = false;
window.__suspendMs = 0; window.__suspends = 0; window.__states = [];
window.AudioContext = class {
  constructor() { this.state = 'suspended'; this._t = 0; this._at = performance.now(); this.destination = {};
                  this.tone = String(new Error().stack).includes('radio.js');
                  if (this.tone) window.__ctxs.push(this); }   // (the tone's own)
  get currentTime() { if (this.state === 'running') this._t += (performance.now() - this._at) / 1000; this._at = performance.now(); return this._t; }
  _set(s) { this.currentTime; this.state = s; if (this.tone) window.__states.push([s, performance.now()]); }
  resume() {
    if (window.__reject && this.tone) return Promise.reject(new Error('not allowed'));
    if (this._pend) { clearTimeout(this._pend); this._pend = 0; const ok = this._pendOk; this._pendOk = null; ok(); return Promise.resolve(); }
    if (this.state === 'running') return Promise.resolve();
    const ms = window.__resumeMs;
    return new Promise((ok) => setTimeout(() => { this._set('running'); ok(); }, ms));
  }
  // WebKit: the state stays "running" until suspend() settles (window.__suspendMs); a resume meanwhile undoes it
  suspend() {
    if (this.tone) window.__suspends++;
    const ms = this.tone ? window.__suspendMs : 0;
    if (!ms) { this._set('suspended'); return Promise.resolve(); }
    return new Promise((ok) => { this._pendOk = ok; this._pend = setTimeout(() => { this._pend = 0; this._pendOk = null; this._set('suspended'); ok(); }, ms); });
  }
  createGain() { return { gain: { setValueAtTime() {}, linearRampToValueAtTime() {}, exponentialRampToValueAtTime() {} }, connect(x) { return x; } }; }
  createOscillator() { if (!window.__ctxs.includes(this)) return { frequency: {}, connect(x) { return x; }, start() {}, stop() {} };
                       window.__osc++; window.__oscStates.push(this.state); window.__oscAt = performance.now();
                       return { frequency: {}, connect(x) { return x; }, start() {}, stop() {} }; }
};
"""


def idle_console(browser, site, speak=False):
    on = "try { localStorage.setItem('sizeup.alerts', JSON.stringify({ feedTone: true, feedSpeak: true })); } catch (e) {}"
    pg = open_console(browser, site, SM_CTX + (on if speak else ""))
    push(pg)
    pg.mouse.click(5, 5)                                       # the gesture that lets it run
    # (it runs only FEED_IDLE_MS, 1.5 s: a slow poll could miss the moment, so its history says it ran)
    pg.wait_for_function("window.__ctxs.length === 1 && window.__states.some(([s]) => s === 'running')")
    pg.wait_for_function("window.__ctxs[0].state === 'suspended'", timeout=5000)       # idle: suspended again
    return pg


def test_an_idle_tone_context_is_suspended_and_a_new_incident_resumes_it_then_plays(site, browser):
    """Unlocked by a gesture, then idle: the tone's context is suspended. A new feed incident resumes it and plays the
    warble on a running clock (all its notes), the speech after it; then it is suspended again."""
    pg = idle_console(browser, site)
    feed(site, "3 Resume Way")
    pg.wait_for_function(f"window.__osc >= {NOTES}")
    assert pg.evaluate("window.__oscStates") == ["running"] * NOTES
    pg.wait_for_function("window.__ctxs[0].state === 'suspended'", timeout=5000)
    assert tones(pg) == 1 and pg.evaluate("window.__ctxs.length") == 1
    assert pg.errors == []


def test_a_tone_whose_resume_is_slow_plays_late_once_then_the_speech(site, browser):
    """The suspended context takes 1.2 s to run again: the tone is an audible notification (late beats never), so it
    plays once it runs, once, on a running clock, and the speech after it."""
    pg = idle_console(browser, site, speak=True)
    pg.evaluate("() => { window.__resumeMs = 1200; }")
    feed(site, "4 Slow Resume Rd")
    pg.wait_for_function(f"window.__osc >= {NOTES}", timeout=15000)
    assert pg.evaluate("window.__oscStates") == ["running"] * NOTES
    pg.wait_for_function("window.__said.length > 0", timeout=5000)
    said = pg.evaluate("window.__said")
    assert len(said) == 1 and "4 Slow Resume Rd" in said[0], said
    pg.wait_for_timeout(2000)
    assert tones(pg) == 1
    assert pg.errors == []


def test_a_tone_whose_resume_is_refused_is_scheduled_as_before(site, browser):
    """The resume is refused: the tone is scheduled anyway, on the context's clock (it sounds once the context runs),
    and the speech follows."""
    pg = idle_console(browser, site, speak=True)
    pg.evaluate("() => { window.__ctxs[0].resume = () => Promise.reject(new Error('not allowed')); }")
    feed(site, "5 Refused Rd")
    pg.wait_for_function(f"window.__osc >= {NOTES}", timeout=15000)
    assert pg.evaluate("window.__oscStates") == ["suspended"] * NOTES
    pg.wait_for_function("window.__said.length > 0", timeout=5000)
    assert tones(pg) == 1
    assert pg.errors == []


def test_a_tone_while_a_suspend_is_still_in_flight_plays_at_once_never_frozen(site, browser):
    """WebKit says "running" until suspend() settles: a tone in that window still asks for a resume (which undoes the
    suspend), so it plays at once on a running clock and the context is never suspended under it."""
    pg = idle_console(browser, site)
    pg.evaluate("() => { window.__suspendMs = 6000; }")
    pg.mouse.click(5, 5)                                       # a gesture wakes it; idle 1.5 s on: a suspend asked
    pg.wait_for_function("window.__ctxs[0].state === 'running'")
    pg.wait_for_function("window.__suspends >= 2", timeout=8000)                  # idle again: a suspend in flight
    assert pg.evaluate("window.__ctxs[0].state") == "running"
    feed(site, "6 In Flight Rd")
    pg.wait_for_function(f"window.__osc >= {NOTES}", timeout=15000)
    assert pg.evaluate("window.__oscStates") == ["running"] * NOTES
    at = pg.evaluate("window.__oscAt")
    pg.wait_for_timeout(6500)               # the suspend in flight never lands (undone); the tone's own idle one is 7.5 s on
    assert not [s for s, t in pg.evaluate("window.__states") if s == "suspended" and t > at], pg.evaluate("window.__states")
    assert pg.errors == []


def test_two_incidents_during_one_resume_are_both_announced(site, browser):
    """Two new incidents in two state pushes while the context takes 4 s to resume: one tone (never two waiting), and
    each batch's speech once it sounds."""
    pg = idle_console(browser, site, speak=True)
    pg.evaluate("() => { window.__resumeMs = 4000; }")
    feed(site, "7 First Batch Rd")
    pg.wait_for_function("cad.state.incidents.some((i) => i.address === '7 First Batch Rd')", timeout=10000)
    feed(site, "8 Second Batch Rd")
    pg.wait_for_function("cad.state.incidents.some((i) => i.address === '8 Second Batch Rd')", timeout=10000)
    assert pg.evaluate("window.__osc") == 0                    # still resuming
    pg.wait_for_function("window.__said.length >= 2", timeout=10000)
    said = pg.evaluate("window.__said")
    assert any("7 First Batch Rd" in x for x in said) and any("8 Second Batch Rd" in x for x in said), said
    assert tones(pg) == 1
    assert pg.errors == []


def test_a_refused_resume_never_stacks_tones(site, browser):
    """Refused resumes: the first tone waits on the frozen clock; the next incidents add no warble to it (they would
    all play together later), and their speech still follows."""
    pg = idle_console(browser, site, speak=True)
    pg.evaluate("() => { window.__reject = true; }")
    feed(site, "9 Refused One Rd")
    pg.wait_for_function(f"window.__osc >= {NOTES}", timeout=15000)
    feed(site, "10 Refused Two Rd")
    pg.wait_for_function("window.__said.length >= 2", timeout=15000)
    pg.wait_for_timeout(500)
    assert pg.evaluate("window.__osc") == NOTES
    assert pg.errors == []


# -- the spoken words lead with the type: "Notification, Water, 12 Example St" (the commas are the pauses) -------------
SPEAK_ON = "try { localStorage.setItem('sizeup.alerts', JSON.stringify({ feedTone: true, feedSpeak: true })); } catch (e) {}"


def test_speech_says_type_then_subtype_then_address_from_the_hub(site, browser):
    """A new feed incident through the hub: its type's name, its subtype's name, its address, comma-separated (each a
    pause; speechSynthesis never reads a comma aloud), a missing part left out. The address is spoken as it is (its
    abbreviations as before). Never its caller, phone or remarks, though the incident has them."""
    pg = open_console(browser, site, SPEAK_ON)
    push(pg)
    site.cad.store.create_incident(address="12 Example St Apt 3B", address_alert="12 Example St Apt 3B", type="NOTIF",
                                   subtype="WATER", source="CAD feed",
                                   source_ref="feed:county:S1", status="queued", caller_name="Zelda Quimby",
                                   phone="555-0142", remarks="gate code 7731 at 14:30")
    pg.wait_for_function("window.__said.length >= 1", timeout=15000)
    site.cad.store.create_incident(address="14 Example St", address_alert="14 Example St", type="ALARM",
                                   source="CAD feed",
                                   source_ref="feed:county:S2", status="queued")                   # no subtype
    pg.wait_for_function("window.__said.length >= 2", timeout=15000)
    site.cad.store.create_incident(address="", type="NOTIF", subtype="WATER", source="CAD feed",
                                   source_ref="feed:county:S3", status="queued")                   # no address
    pg.wait_for_function("window.__said.length >= 3", timeout=15000)
    time.sleep(1.0)
    assert pg.evaluate("window.__said") == ["Notification, Water, 12 Example St Apt 3B", "Alarm, 14 Example St",
                                            "Notification, Water"]
    assert pg.errors == []


def test_speech_says_a_subtype_that_is_the_type_once_and_nothing_but_type_and_address(site, browser):
    """Radio.feedIncidents directly, with an event carrying everything a feed could: only type, subtype and address
    are spoken. A subtype named as its type (case and spaces aside) is said once."""
    pg = open_console(browser, site, SPEAK_ON)
    push(pg)
    pg.evaluate("""() => { const f = nameOf;
        window.nameOf = (l, c) => (l === 'event_subtypes' && c === 'COMM' ? '  aLaRm ' : f(l, c)); }""")
    now = pg.evaluate("cad.state.time")
    extra = {"caller": "Zelda Quimby", "caller_name": "Zelda Quimby", "phone": "555-0142",
             "remarks": "gate code 7731", "comments": [[now, "Caller Zelda Quimby 555-0142"]],
             "units": ["ENGINE-ZZ9", "LADDER-QQ4"], "times": {"dispatched": "14:30"}, "dispatched_at": now,
             "number": "ZQ-9917", "cross_street": "Cross at Fake St"}
    incs = [dict(extra, id=9001, source="CAD feed", created_at=now, type="ALARM", subtype="COMM",
                 address="12 Example St, Testville", address_alert="12 Example St, Testville"),
            dict(extra, id=9002, source="CAD feed", created_at=now, type="", subtype="", address="")]
    pg.evaluate("([incs, now]) => Radio.feedIncidents(incs, now)", [incs, now])
    pg.wait_for_function("window.__said.length >= 1", timeout=5000)
    time.sleep(0.5)
    said = pg.evaluate("window.__said")
    assert said == ["Alarm, 12 Example St, Testville"], said           # the empty one says nothing
    for sec in ("Zelda", "555-0142", "7731", "ENGINE-ZZ9", "LADDER-QQ4", "14:30", "ZQ-9917", "Cross at"):
        assert all(sec not in s for s in said), sec
    assert pg.errors == []


# -- the voice says address_alert (what parsed: sources.alert_location), never the location as shown ------------------
def test_speech_never_says_free_text_but_the_console_still_shows_it(site, browser, monkeypatch):
    """Incidents stored as the feed path stores them (address shown as given, address_alert from alert_location): a
    free-text location is spoken as the type alone, a street followed by free text as the street alone, never its
    words; an "@" place nobody listed and a unit's word are never said; a street and an empty location as before.
    The console still shows the location as given."""
    pg = open_console(browser, site, SPEAK_ON)
    push(pg)
    free = "CALLER REPORTS SMOKE BEHIND THE BARN"
    cases = [(free, "Notification, Water"), ("12 EXAMPLE ST : CALLER SAYS SMOKE", "Notification, Water, 12 Example St"),
             ("@SAMPLE SCHOOL", "Notification, Water"), ("12 EXAMPLE ST APT SMOKE", "Notification, Water, 12 Example St"),
             ("12 EXAMPLE ST", "Notification, Water, 12 Example St"), ("", "Notification, Water")]
    from sizeup.cad import sources
    from sizeup.cad.sources import alert_location
    monkeypatch.setattr(sources, "STREETS", {})                 # (invented streets: no street lists, as tests' own)
    monkeypatch.setattr(sources, "_UNINDEXED", frozenset())
    for i, (loc, _) in enumerate(cases):
        site.cad.store.create_incident(address=loc.title(), address_alert=alert_location(loc), type="NOTIF",
                                       subtype="WATER", source="CAD feed", source_ref=f"feed:county:U{i}",
                                       status="queued")
        pg.wait_for_function(f"window.__said.length >= {i + 1}", timeout=15000)
    time.sleep(1.0)
    said = pg.evaluate("window.__said")
    assert said == [w for _, w in cases], said
    assert all(x not in w.lower() for w in said for x in ("caller", "smoke", "barn", "says"))
    pg.wait_for_function("(t) => document.body.innerText.includes(t)", arg=free.title(), timeout=15000)
    assert pg.errors == []


def test_a_call_turned_worse_shows_its_banner_with_the_tone_off(site, browser):
    iid = feed(site, "12 Example Street")
    pg = open_console(browser, site, "localStorage.setItem('sizeup.alerts', JSON.stringify({ feedTone: false }));")
    push(pg)
    site.cad.store.update_incident(iid, {"type": "STRU", "subtype": ""}, "County feed", by="county", log=False)
    pg.wait_for_selector(".toast.alert")
    assert "Now: Structure fire" in pg.inner_text(".toasts")
    assert tones(pg) == 0 and pg.errors == []
