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
window.__ctxs = []; window.__notes = []; window.__resumeMs = 10; window.__hang = false; window.__reject = false;
window.__suspendMs = 0; window.__suspends = 0; window.__queueResume = false;
window.AudioContext = class {
  constructor() {
    this.state = 'suspended'; this._t = 0; this._at = performance.now(); this.destination = {}; this._ls = [];
    this.siren = String(new Error().stack).includes('alarm.js');
    if (this.siren) window.__ctxs.push(this);
  }
  get currentTime() { if (this.state === 'running') { this._t += (performance.now() - this._at) / 1000; } this._at = performance.now(); return this._t; }
  addEventListener(ev, f) { if (ev === 'statechange') this._ls.push(f); }
  _set(s) { this.currentTime; this.state = s; if (this.siren) (window.__states = window.__states || []).push([s, performance.now()]);
            this._ls.forEach((f) => f()); }
  resume() {
    if (window.__hang && this.siren) return new Promise(() => {});
    if (window.__reject && this.siren) return Promise.reject(new Error('not allowed'));
    if (this._pend && window.__queueResume) {            // (WebKit may instead run it after the suspend settles)
      return new Promise((ok) => { const was = this._pendOk; this._pendOk = () => { was(); this._set('running'); ok(); }; });
    }
    if (this._pend) {                                    // undoes a suspend in flight: that suspend() settles now
      clearTimeout(this._pend); this._pend = 0; const done = this._pendOk; this._pendOk = null; done(); return Promise.resolve();
    }
    if (this.state === 'running') return Promise.resolve();
    const ms = window.__resumeMs;
    return new Promise((ok) => setTimeout(() => { this._set('running'); ok(); }, ms));
  }
  // WebKit: the state stays "running" until suspend() settles (window.__suspendMs)
  suspend() {
    if (this.siren) window.__suspends++;
    const ms = this.siren ? window.__suspendMs : 0;
    if (!ms) { this._set('suspended'); return Promise.resolve(); }
    return new Promise((ok) => { this._pendOk = ok; this._pend = setTimeout(() => { this._pend = 0; this._pendOk = null; this._set('suspended'); ok(); }, ms); });
  }
  createGain() {
    const steps = [];
    return { steps, gain: { setValueAtTime: (v, t) => steps.push(['set', v, t]), linearRampToValueAtTime: (v, t) => steps.push(['ramp', v, t]) },
             connect(x) { return x; } };
  }
  createOscillator() {
    const c = this, o = { frequency: {}, type: '', connect(g) { o.g = g; return g; },
      start(t) { if (!c.siren) return; window.__notes.push({ type: o.type, hz: o.frequency.value, at: +(t - c.currentTime).toFixed(3), when: t,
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
    return [{k: v for k, v in n.items() if k not in ("wall", "state")} for n in notes]      # ("when": the clock's)


def same_siren(a, b, tol=0.005):
    """The same notes and steps. When each is scheduled, from the burst's first: within tol s. How far ahead it was as
    it was made ("at") is that less the time the page took to get there: up to 50 ms sooner, never later."""
    a, b = strip(a), strip(b)
    assert len(a) == len(b), (a, b)
    for x, y in zip(a, b):
        assert (x["type"], x["hz"]) == (y["type"], y["hz"]), (a, b)
        assert abs((x["when"] - a[0]["when"]) - (y["when"] - b[0]["when"])) <= tol, (a, b)
        for n, first in ((x, a[0]), (y, b[0])):
            assert -0.05 <= n["at"] - (n["when"] - first["when"] + 0.02) <= 0.001, (a, b)
        assert [s[:2] for s in x["steps"]] == [s[:2] for s in y["steps"]], (a, b)
        assert all(abs(s[2] - t[2]) <= tol for s, t in zip(x["steps"], y["steps"])), (a, b)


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
    same_siren(woken, running)                                # the same siren, note for note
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
    asks_for_a_tap(pg)
    assert pg.errors == []


def asks_for_a_tap(pg):
    """Sound is not OK any more: the header's pill and the overlay's button ask for a tap."""
    pg.wait_for_function("document.querySelector('.alarm-pill') && !document.querySelector('.alarm-pill').hidden", timeout=3000)
    pg.wait_for_function("!!document.querySelector('.alarm-unlock')", timeout=3000)


def test_a_refused_resume_asks_for_a_tap_and_never_piles_up_bursts(site, browser):  # noqa: F811
    """The resume is refused: the burst waits on the frozen clock (it sounds once the context runs), its 2 s repeats
    add nothing to it (they all played at once, later, before), and the header and the overlay ask for a tap; the tap
    lets it run and the waiting burst plays, once."""
    pg = siren_console(browser, site)
    pg.wait_for_function("window.__ctxs[0].state === 'suspended'", timeout=8000)
    pg.evaluate("() => { window.__reject = true; }")
    _, notes, took = first_burst(pg, site, "FG1-5")
    assert took < 500 and len(notes) == 4
    pg.wait_for_timeout(4500)
    assert pg.evaluate("window.__notes.length") == 4
    asks_for_a_tap(pg)
    pg.evaluate("() => { window.__reject = false; }")
    pg.click(".alarm-unlock")
    pg.wait_for_function("window.__ctxs[0].state === 'running'", timeout=3000)
    pg.wait_for_function("document.querySelector('.alarm-pill').hidden && !document.querySelector('.alarm-unlock')", timeout=3000)
    assert pg.errors == []


def test_an_alarm_while_a_suspend_is_still_in_flight_sounds_at_once(site, browser):  # noqa: F811
    """WebKit says "running" until suspend() settles. An alarm in that window: its burst still asks for a resume (which
    undoes the suspend), so the context runs on and the siren sounds at once, once, with its repeats, never frozen."""
    pg = siren_console(browser, site)
    pg.evaluate("() => { window.__suspendMs = 6000; }")
    pg.wait_for_function("window.__suspends >= 1", timeout=8000)                 # idle: suspend() asked, still running
    assert pg.evaluate("window.__ctxs[0].state") == "running"
    _, notes, took = first_burst(pg, site, "FG1-6")
    assert {n["state"] for n in notes} == {"running"}, notes
    ats = [n["at"] for n in notes]                             # at once: from now on the context's clock, which runs on
    assert len(ats) == 4 and all(-0.05 <= x - y <= 0.005       # while the notes are made: a slow page reads them a few
                                 for x, y in zip(ats, [0.02, 0.34, 0.66, 0.98])), ats       # ms sooner, never later
    pg.wait_for_timeout(1500)                                  # sound OK all along: no tap asked for
    assert pg.evaluate("""() => { const p = document.querySelector('.alarm-pill');
                                  return (!p || p.hidden) && !document.querySelector('.alarm-unlock'); }""")
    pg.wait_for_timeout(6500)                                  # past when the suspend would have landed
    states = pg.evaluate("window.__states || []")
    assert not [st for st, at in states if st == "suspended" and at > notes[0]["wall"]], states     # never frozen meanwhile
    assert pg.evaluate("window.__ctxs[0].state") == "running"
    walls = [n["wall"] for n in pg.evaluate("window.__notes")]
    bursts = [walls[i] for i in range(0, len(walls), 4)]
    assert len(walls) % 4 == 0 and all(b - a > 1500 for a, b in zip(bursts, bursts[1:])), walls     # never overlapped
    assert pg.errors == []



def test_a_suspend_that_never_settles_asks_for_a_tap(site, browser):  # noqa: F811
    """WebKit says "running" while a suspend is in flight, and may run a resume only after it: a suspend that never
    settles leaves the siren on a context that will not play, however "running" it says it is. A second after its
    burst asked, sound is not OK: the header and the overlay ask for a tap."""
    pg = siren_console(browser, site)
    pg.evaluate("() => { window.__suspendMs = 1e9; window.__queueResume = true; }")
    pg.wait_for_function("window.__suspends >= 1", timeout=8000)
    assert pg.evaluate("window.__ctxs[0].state") == "running"
    _, notes, took = first_burst(pg, site, "FG1-7")
    assert took < 500 and len(notes) == 4
    asks_for_a_tap(pg)
    assert pg.errors == []
