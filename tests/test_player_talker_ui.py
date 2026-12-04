"""The console's player bar and who is talking (live-player.js, radio.js): the unit the hub names for the radio ID keying
up (the push's `talking`, the same as the talk alerts) on the now-playing line, per key-up within a live stream and on a
clip (an unknown radio: nothing extra, its ID in the hover); the recent talkers across the bar (the talk alerts' units,
newest first, capped, fading, shown with Listen off too, a click goes to the channel's rows); and a talker first seen
already over (an MDC post-ID) alerts as a key-up, late, once per transmission, never as an "ended" toast (the admin,
2026-12-03).

Headless Chromium against a real WebServer and CAD (skipped without Playwright). Units, radio IDs and rows are invented."""
import time

import pytest

from tests.test_live_audio_ui import LiveSite
from tests.test_live_player_ui import Air, listen_on, open_console, push, wait
from tests.test_live_player_ui import site  # noqa: F401  (fixture)
from tests.test_reminders_ui import browser  # noqa: F401  (fixture)

UNITS = ["U91", "U92", "U93", "U94", "U95", "U96", "U97", "U98", "U99"]       # the talk alerts' units (this browser's choice)
ALERTS = ("try { localStorage.setItem('sizeup.alerts', JSON.stringify({ on: %s, chime: true, units: %s })); } catch (e) {}"
          % ("true", str(UNITS).replace("'", '"')))
# the alerts' chime counted, nothing heard: an <audio> play of a long data: WAV (the chime; the unlock's, 10 ms, is ~300 chars)
CHIME_STUB = """
window.__chimes = 0;
const __play = HTMLMediaElement.prototype.play;
HTMLMediaElement.prototype.play = function () {
  if (String(this.src).startsWith('data:audio/wav') && String(this.src).length > 1000) { window.__chimes++; return Promise.resolve(); }
  return __play.call(this);
};
"""


def fm(rid, rig="", ended=False, at=None, channel="FG1"):
    at = time.time() if at is None else at
    return {"key": f"fm:{channel}:{at:.2f}:{rid}", "system": "fm", "channel": channel, "tg": None, "radio_id": rid,
            "alias": "", "rig": rig, "label": "", "since": at, "talk_since": at, "ended": ended,
            "until": at + 10 if ended else None, "dispatcher": False, "main": True, "id_on_release": False}


def p25(rid, rig, tg=1111, at=None):
    at = time.time() if at is None else at
    return {"key": f"p25:westchester:9{tg}:{rid}", "system": "p25", "channel": "Fire Dispatch", "tg": tg, "radio_id": rid,
            "alias": "", "rig": rig, "label": "", "since": at, "talk_since": at, "ended": False, "until": None,
            "dispatcher": False, "main": True}


class Talk:
    """The hub's `talking` (sizeup/radio/live.py state) as this test sets it, pushed at once."""

    def __init__(self, site):
        self.site, self.now = site, []
        site.cad.live = lambda: list(self.now)

    def set(self, *entries):
        self.now = list(entries)
        self.site.ws.poke()


def console(browser, site, air, init="", width=1600, path="/cad"):  # noqa: F811
    ctx = browser.new_context(viewport={"width": width, "height": 1000}, color_scheme="dark")
    ctx.add_init_script(ALERTS + CHIME_STUB + init)
    shim = type("B", (), {"new_context": lambda self, **kw: ctx})()      # open_console's page in this context
    return open_console(shim, site, air, path)


def seen(pg, rid):
    """The console has the hub's talking with this radio ID (the state push came)."""
    wait(pg, f"() => ((cad.state && cad.state.talking) || []).some((e) => e.radio_id === '{rid}')")


# ---- the now-playing line: a live stream's talker, per key-up ------------------------------------------------------------

@pytest.fixture
def live_site(tmp_path, monkeypatch):
    s = LiveSite(tmp_path, monkeypatch)
    yield s
    s.ws.shutdown()


def test_a_live_stream_shows_its_talkers_unit_per_key_up_and_an_unknown_radio_only_in_the_hover(browser, live_site):  # noqa: F811
    site, air = live_site, Air()
    talk = Talk(site)
    pg = console(browser, site, air)
    listen_on(pg)
    wait(pg, "() => LivePlayer.debug.wanted.includes('fm:FG1')")
    sid = f"FG1-{int(time.time() * 1000)}"
    site.station.key_up(sid, "FG1", 8.0)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}' && LivePlayer.debug.live")
    assert not pg.query_selector("#lp-now .lp-who")                 # nobody named yet
    talk.set(fm("4242", "U99"))
    wait(pg, "() => (document.querySelector('#lp-now .lp-who') || {}).textContent === 'U99'")
    assert "radio 4242" in pg.get_attribute("#lp-now", "title")
    # the next key-up in the same stream (another radio): its unit now
    talk.set(fm("4343", "U98", at=time.time() + 0.5), fm("4242", "U99", ended=True))
    wait(pg, "() => (document.querySelector('#lp-now .lp-who') || {}).textContent === 'U98'")
    assert LivePlayerPlaying(pg) == f"live:{sid}"
    # a radio the hub has no unit for: nothing extra on the line, its ID in the hover
    talk.set(fm("4444", "", at=time.time() + 1.0))
    wait(pg, "() => !document.querySelector('#lp-now .lp-who') && /radio 4444/.test(document.getElementById('lp-now').title)")
    assert "4444" not in pg.inner_text("#lp-now")
    assert not pg.errors, pg.errors


def LivePlayerPlaying(pg):  # noqa: N802
    return pg.evaluate("() => LivePlayer.debug.playing")


# ---- the now-playing line: a clip -------------------------------------------------------------------------------------------

def test_a_clip_shows_its_unit_and_an_unknown_radio_only_in_the_hover(browser, site):  # noqa: F811
    air = Air()
    pg = console(browser, site, air)
    listen_on(pg)
    air.heard("tx-a", "fm:FG1", "fire", True, 3, "FG1", rig="U99", radio_id="4242")
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'tx-a'")
    assert pg.inner_text("#lp-now .lp-who") == "U99"
    assert "radio 4242" in pg.get_attribute("#lp-now", "title")
    pg.click("#lp-skip")
    air.heard("tx-b", "fm:FG1", "fire", True, 3, "FG1", radio_id="4444")
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'tx-b'")
    assert not pg.query_selector("#lp-now .lp-who") and "4444" not in pg.inner_text("#lp-now")
    assert "radio 4444" in pg.get_attribute("#lp-now", "title")
    assert not pg.errors, pg.errors


# ---- no "ended" toast; the key-up toast and its chime stay ----------------------------------------------------------------

def toasts(pg):
    return pg.eval_on_selector_all(".toasts .toast", "ts => ts.map((t) => t.textContent)")


def tx_toasts(pg, rig):
    return [t for t in toasts(pg) if f"TX {rig}" in t]


@pytest.mark.parametrize("listen", [False, True])
def test_a_release_only_id_alerts_as_a_key_up_once_and_is_in_the_recent_talkers(browser, site, listen):  # noqa: F811
    """An MDC post-ID (first seen already over): the key-up's TX toast and chime, late, never an "ended" one."""
    talk = Talk(site)
    pg = console(browser, site, Air())
    if listen:
        listen_on(pg)
    talk.set()
    pg.wait_for_timeout(300)
    talk.set(fm("4242", "U99", ended=True))
    wait(pg, "() => [...document.querySelectorAll('.toasts .toast')].some((t) => /TX U99/.test(t.textContent))")
    wait(pg, "() => window.__chimes === 1")
    wait(pg, "() => (document.querySelector('#lp-hist .lp-h .lp-hu') || {}).textContent === 'U99'")
    pg.wait_for_timeout(800)                                         # (more pushes: still one)
    assert len(tx_toasts(pg, "U99")) == 1 and any("radio 4242" in t for t in tx_toasts(pg, "U99")), toasts(pg)
    assert not [t for t in toasts(pg) if "ended" in t], toasts(pg)
    assert pg.evaluate("window.__chimes") == 1
    assert not pg.errors, pg.errors


def test_an_id_at_key_up_and_release_alerts_once_and_two_transmissions_twice(browser, site):  # noqa: F811
    talk = Talk(site)
    pg = console(browser, site, Air())
    talk.set()
    pg.wait_for_timeout(300)
    at = time.time()
    talk.set(fm("4343", "U98", at=at))                               # its ID at key-up: the toast now
    wait(pg, "() => window.__chimes === 1")
    # on release the station flashes it again, its start a moment off the carrier's (another entry, already over)
    talk.set(fm("4343", "U98", ended=True, at=at + 0.3))
    seen(pg, "4343")
    pg.wait_for_timeout(800)
    assert len(tx_toasts(pg, "U98")) == 1, toasts(pg)
    assert pg.evaluate("window.__chimes") == 1
    # another transmission from the same radio: another toast and chime
    talk.set(fm("4343", "U98", at=at + 8))
    wait(pg, "() => window.__chimes === 2")
    wait(pg, "() => [...document.querySelectorAll('.toasts .toast')].filter((t) => /TX U98/.test(t.textContent)).length === 2")
    talk.set(fm("4343", "U98", ended=True, at=at + 8.2))
    pg.wait_for_timeout(800)
    assert len(tx_toasts(pg, "U98")) == 2 and pg.evaluate("window.__chimes") == 2, toasts(pg)
    # a P25 key-up still toasts and chimes as before
    talk.set(p25("4444", "U97"))
    wait(pg, "() => window.__chimes === 3")
    assert any("radio 4444" in t for t in tx_toasts(pg, "U97")), toasts(pg)
    assert not [t for t in toasts(pg) if "ended" in t], toasts(pg)
    assert not pg.errors, pg.errors


# ---- the recent talkers across the bar ------------------------------------------------------------------------------------

def hist(pg):
    return pg.eval_on_selector_all("#lp-hist .lp-h", "hs => hs.map((h) => h.querySelector('.lp-hu').textContent)")


def short_history(pg, ms):
    pg.evaluate(f"() => {{ Radio.HIST.ms = {ms}; }}")


def test_recent_talkers_show_with_listen_off_newest_first_capped_and_fade(browser, site):  # noqa: F811
    talk = Talk(site)
    pg = console(browser, site, Air())
    short_history(pg, 4000)
    assert not pg.is_visible("#lp")
    t0 = time.time()
    shown = []
    for i, (rid, rig) in enumerate([("4201", "U91"), ("4202", "U92"), ("4203", "U93"), ("4204", "U94"), ("4205", "U95")]):
        talk.set(fm(rid, rig, ended=True, at=t0 + i))
        seen(pg, rid)
        shown.insert(0, rig)
        wait(pg, f"() => (document.querySelector('#lp-hist .lp-h .lp-hu') || {{}}).textContent === '{rig}'")
    assert hist(pg) == shown[:4]                                     # newest first, 4 at most
    # Listen off: the bar holds only them (no controls), dimmed
    assert pg.is_visible("#lp") and pg.is_visible("#lp-hist")
    for c in ("#lp-pp", "#lp-skip", "#lp-now", "#lp-mute", "#lp-set", "#lp-off", "#lp-live"):
        assert not pg.is_visible(c), c
    op = pg.evaluate("() => +getComputedStyle(document.querySelector('#lp-hist .lp-h')).opacity")
    assert 0 < op < 1
    # a radio the hub names no unit for, and a unit not among the alerts' units: never there
    talk.set(fm("4206", ""), fm("4207", "X12", at=time.time() + 0.1))
    seen(pg, "4207")
    pg.wait_for_timeout(400)
    assert "X12" not in hist(pg) and len(hist(pg)) == 4
    # gone after the (shortened) while, and the bar with them
    talk.set()
    wait(pg, "() => !document.querySelector('#lp-hist .lp-h')", timeout=8000)
    wait(pg, "() => document.getElementById('lp').hidden")
    assert not pg.errors, pg.errors


def test_a_recent_talkers_hover_and_click(browser, site):  # noqa: F811
    talk = Talk(site)
    pg = console(browser, site, Air())
    at = time.time()
    talk.set(fm("4242", "U99", ended=True, at=at))
    wait(pg, "() => document.querySelector('#lp-hist .lp-h')")
    tip = pg.get_attribute("#lp-hist .lp-h", "title")
    when = pg.evaluate(f"() => fmtTime({at}, true)")
    assert when and when in tip and "radio 4242" in tip and "FG1" in tip, tip
    assert pg.inner_text("#lp-hist .lp-h .lp-hu") == "U99"
    pg.click("#lp-hist .lp-h")
    wait(pg, "() => location.hash.startsWith('#radio') && decodeURIComponent(location.hash).includes('source=fm:FG1')")
    assert not pg.errors, pg.errors


def test_recent_talkers_never_cover_the_controls_and_a_phone_shows_only_the_latest(browser, site):  # noqa: F811
    talk = Talk(site)
    pg = console(browser, site, Air())
    listen_on(pg)
    t0 = time.time()
    talk.set(fm("4201", "U91", ended=True, at=t0), fm("4202", "U92", ended=True, at=t0 + 1),
             p25("4203", "U93", at=t0 + 2))
    wait(pg, "() => document.querySelectorAll('#lp-hist .lp-h').length === 3")
    boxes = pg.evaluate("""() => {
      const b = (n) => { const r = n.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; };
      const ctl = [...document.querySelectorAll('#lp > :not(#lp-hist):not(.spacer):not([hidden]), #lp .lp-quick > *')]
        .filter((n) => n.getClientRects().length && n.id !== 'lp-panel').map(b);
      return { hist: [...document.querySelectorAll('#lp-hist .lp-h')].map(b), ctl };
    }""")
    assert boxes["ctl"]
    for h in boxes["hist"]:
        for c in boxes["ctl"]:
            assert h[2] <= c[0] or c[2] <= h[0] or h[3] <= c[1] or c[3] <= h[1], (h, c)
    pg.set_viewport_size({"width": 400, "height": 800})               # a phone: only the latest
    wait(pg, "() => [...document.querySelectorAll('#lp-hist .lp-h')].filter((h) => h.getClientRects().length).length === 1")
    assert pg.is_visible("#lp-hist .lp-h:first-child") and pg.inner_text("#lp-hist .lp-h:first-child .lp-hu") == "U93"
    assert not pg.errors, pg.errors
