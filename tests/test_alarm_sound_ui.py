"""The emergency alarm's siren (static/alarm.js) and its AudioContext: suspended while no alarm is open (a running
AudioContext keeps the OS's audio engine busy however silent: the admin's Mac's coreaudiod at ~216 % CPU with consoles
open), never while one is, and an alarm from a suspended context sounds as soon as, and exactly as, from a running one.

Headless Chromium against a real WebServer and CAD (skipped without Playwright). The browser's audio is a stand-in with
the real states (suspended until resumed; resume() takes window.__resumeMs, or never resolves): the test records each
oscillator the siren starts (its type, frequency, start offset and gain steps) and when, and the context's state then.
Invented transmissions only."""
import time

import pytest

from tests.test_alarms import tx
from tests.test_reminders_ui import browser, page, site  # noqa: F401  (fixtures)

CTX = """
window.__ctxs = []; window.__notes = []; window.__resumeMs = 10; window.__hang = false;
window.AudioContext = class {
  constructor() {
    this.state = 'suspended'; this._t = 0; this._at = performance.now(); this.destination = {}; this._ls = [];
    this.siren = String(new Error().stack).includes('alarm.js');
    if (this.siren) window.__ctxs.push(this);
  }
  get currentTime() { if (this.state === 'running') { this._t += (performance.now() - this._at) / 1000; } this._at = performance.now(); return this._t; }
  addEventListener(ev, f) { if (ev === 'statechange') this._ls.push(f); }
  _set(s) { this.currentTime; this.state = s; this._ls.forEach((f) => f()); }
  resume() {
    if (window.__hang && this.siren) return new Promise(() => {});
    const ms = window.__resumeMs;
    return new Promise((ok) => setTimeout(() => { this._set('running'); ok(); }, ms));
  }
  suspend() { this._set('suspended'); return Promise.resolve(); }
  createGain() {
    const steps = [];
    return { steps, gain: { setValueAtTime: (v, t) => steps.push(['set', v, t]), linearRampToValueAtTime: (v, t) => steps.push(['ramp', v, t]) },
             connect(x) { return x; } };
  }
  createOscillator() {
    const c = this, o = { frequency: {}, type: '', connect(g) { o.g = g; return g; },
      start(t) { if (!c.siren) return; window.__notes.push({ type: o.type, hz: o.frequency.value, at: +(t - c.currentTime).toFixed(3),
                 steps: o.g.steps.map(([k, v, s]) => [k, v, +(s - t).toFixed(3)]), wall: performance.now(), state: c.state }); },
      stop() {} };
    return o;
  }
};
"""


def siren_console(browser, site):  # noqa: F811
    ctx = browser.new_context(viewport={"width": 1600, "height": 1000})
    ctx.add_init_script(CTX)
    orig = browser.new_context
    browser.new_context = lambda **kw: ctx
    try:
        pg = page(browser, site)
    finally:
        browser.new_context = orig
    pg.mouse.click(5, 5)                                       # the click that unlocks the siren's sound
    pg.wait_for_function("window.__ctxs.length === 1 && window.__ctxs[0].state === 'running'")
    return pg


def mayday(site, tid):
    """A mayday heard on FG1 (ours: the full alarm); its id."""
    return site.cad.alarms.on_traffic(tx(tid, text="mayday mayday mayday", rig="E64", radio_id="6401",
                                         at=time.time() - 1))["id"]


def first_burst(pg, site, tid):
    """An alarm opens: when the page took it in (its state push), the siren's first burst (its notes), and the wall
    time from the one to the other (ms)."""
    pg.evaluate("""() => { window.__seen = 0; const h = () => { if (!window.__seen && cad.state.alarms
                     && (cad.state.alarms.open || []).length) window.__seen = performance.now(); }; cad.hooks.unshift(h); }""")
    aid = mayday(site, tid)
    pg.wait_for_function("window.__notes.length >= 4", timeout=15000)
    notes = pg.evaluate("window.__notes.slice(0, 4)")
    took = notes[0]["wall"] - pg.evaluate("window.__seen")
    return aid, notes, took


def strip(notes):
    return [{k: v for k, v in n.items() if k not in ("wall", "state")} for n in notes]


def test_idle_the_sirens_context_is_suspended_never_while_an_alarm_is_open(site, browser):  # noqa: F811
    pg = siren_console(browser, site)
    pg.wait_for_function("window.__ctxs[0].state === 'suspended'", timeout=8000)     # unlocked, nothing open: idle
    assert pg.evaluate("document.querySelector('.alarm-pill') === null || document.querySelector('.alarm-pill').hidden")
    aid, notes, _ = first_burst(pg, site, "FG1-1")
    for _ in range(10):                                        # open: it runs (the siren repeats) for as long
        pg.wait_for_timeout(500)
        assert pg.evaluate("window.__ctxs[0].state") == "running"
    site.cad.alarm_ack(aid, {"operator": "JD"})
    pg.wait_for_function("window.__ctxs[0].state === 'suspended'", timeout=15000)    # closed: idle again
    assert pg.errors == []


def test_an_alarm_from_a_suspended_context_sounds_as_soon_and_the_same_as_from_a_running_one(site, browser):  # noqa: F811
    """Today's path (the context running) and the new one (suspended while idle, resumed by the burst): the same notes,
    the same steps, and the first burst within ~100 ms of the same delay after the page took the alarm in."""
    pg = siren_console(browser, site)
    pg.evaluate("() => { window.__keep = setInterval(() => { if (window.__ctxs[0].state !== 'running') window.__ctxs[0].resume(); }, 5); }")
    aid, running, t_run = first_burst(pg, site, "FG1-2")      # as today: the context running
    assert {n["state"] for n in running} == {"running"}
    site.cad.alarm_ack(aid, {"operator": "JD"})
    pg.evaluate("() => clearInterval(window.__keep)")
    pg.wait_for_function("window.__ctxs[0].state === 'suspended'", timeout=15000)
    pg.evaluate("() => { window.__notes = []; }")
    _, woken, t_woke = first_burst(pg, site, "FG1-3")         # suspended while idle: the burst wakes it
    assert strip(woken) == strip(running)                     # the same siren, note for note
    assert [n["hz"] for n in woken] == [1180, 740, 1180, 740] and {n["type"] for n in woken} == {"square"}
    assert t_woke <= t_run + 100, (t_run, t_woke)
    pg.wait_for_function("window.__ctxs[0].state === 'running'", timeout=2000)
    assert pg.errors == []


def test_a_resume_that_never_completes_never_holds_the_burst_back(site, browser):  # noqa: F811
    """The suspended context's resume hangs (or would throw): the burst is scheduled at once anyway (it sounds the
    moment the context runs), one at a time, never piling up."""
    pg = siren_console(browser, site)
    pg.wait_for_function("window.__ctxs[0].state === 'suspended'", timeout=8000)
    pg.evaluate("() => { window.__hang = true; }")
    _, notes, took = first_burst(pg, site, "FG1-4")
    assert took < 500 and len(notes) == 4, (took, notes)
    pg.wait_for_timeout(4500)                                  # two more of its 2 s repeats: still the one burst waiting
    assert pg.evaluate("window.__notes.length") == 4
    assert pg.errors == []
