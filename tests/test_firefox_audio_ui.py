"""Sound in Firefox: one tap allows it and Listen arms (the live player plays what comes), a clip played by hand loads,
every unlock sound decodes, and the alarm siren's context is resumed inside the tap.

The bug: the unlock sound (a "silent" data: WAV, live-player.js SILENT, radio.js and radio-view.js SILENT_WAV) had no
samples, and Firefox refuses such a WAV (play(): NotSupportedError) whatever its autoplay setting, so "Tap for sound"
never cleared and nothing live played there. Chromium and WebKit accept it, so their UI tests never saw it.

Headless Firefox against a real WebServer and CAD, with a real Firefox's autoplay blocking (media.autoplay.default 1:
sound only after a click) and no audio device (tests/browser_flags.py FIREFOX_AUDIO_FREE_PREFS: cubeb's null context).
Without a device a media element never gets past its metadata and play() never settles, so PLAY stands in for the
device: play() still rejects as Firefox does (autoplay refused, a source it can't decode), and resolves once the element
has loaded its metadata without an error (where a device would start it). Skipped without Playwright's Firefox, except
where SIZEUP_NEED_FIREFOX is set (CI's ui-firefox job): there a missing Firefox fails."""
import base64
import io
import json
import os
import re
import wave
from pathlib import Path

import pytest

from tests.test_live_player_ui import Air, open_console, push, site, wait  # noqa: F401  (fixture)

STATIC = Path(__file__).resolve().parent.parent / "sizeup" / "web" / "static"
AUTOPLAY_BLOCKED = {"media.autoplay.default": 1, "media.autoplay.blocking_policy": 0}
DKEY = "sizeup.cad.listen.device"

PLAY = """
(() => {
  const orig = HTMLMediaElement.prototype.play;
  window.__playErrors = [];
  window.__resumes = [];
  HTMLMediaElement.prototype.play = function () {
    const el = this, p = orig.call(el);
    p.catch((e) => window.__playErrors.push(e.name));
    return new Promise((ok, no) => {
      p.then(ok, no);
      const loaded = () => { if (!el.error) ok(); };
      if (el.readyState >= 1) loaded(); else el.addEventListener("loadedmetadata", loaded, { once: true });
    });
  };
  const resume = AudioContext.prototype.resume;
  AudioContext.prototype.resume = function () {
    window.__resumes.push({ active: navigator.userActivation.isActive, alarm: String(new Error().stack).includes("alarm.js") });
    return resume.call(this);
  };
})();
"""


@pytest.fixture(scope="module")
def firefox():
    sync_api = pytest.importorskip("playwright.sync_api", reason="needs Playwright (pip install playwright; playwright install firefox)")
    with sync_api.sync_playwright() as pw:
        try:
            b = pw.firefox.launch(firefox_user_prefs=AUTOPLAY_BLOCKED)      # (+ the audio-free prefs: conftest)
        except Exception as e:  # noqa: BLE001
            if os.environ.get("SIZEUP_NEED_FIREFOX"):
                raise
            pytest.skip(f"no Firefox for Playwright: {str(e).splitlines()[0]}")
        yield b
        b.close()


class _Ctx:
    """The browser, with each new context carrying PLAY (and this device's Listen choice)."""

    def __init__(self, b, device=None):
        self.b, self.device = b, device

    def new_context(self, **kw):
        ctx = self.b.new_context(**kw)
        ctx.add_init_script(PLAY)
        if self.device is not None:
            ctx.add_init_script(f"try {{ localStorage.setItem({json.dumps(DKEY)}, {json.dumps(json.dumps(self.device))}); }} catch (e) {{}}")
        return ctx


def console(firefox, site, air, device=None):  # noqa: F811
    pg = open_console(_Ctx(firefox, device), site, air)
    pg.logs = []
    pg.on("console", lambda m: pg.logs.append(m.text))
    return pg


def prompt(pg) -> str:
    return pg.evaluate("() => { const l = document.querySelector('#lp-on .lbl'); return l && !l.hidden ? l.textContent : ''; }")


def test_one_tap_allows_sound_and_listen_arms(firefox, site):  # noqa: F811
    air = Air()
    pg = console(firefox, site, air)
    assert not pg.evaluate("LivePlayer.armed")
    pg.click("#lp-on")
    wait(pg, "() => LivePlayer.armed && LivePlayer.debug.cursor !== null")
    assert prompt(pg) == "" and pg.is_visible("#lp")
    assert pg.evaluate("window.__playErrors") == []
    assert not pg.errors


def test_a_reload_with_listen_on_asks_for_the_tap_then_arms_and_plays(firefox, site):  # noqa: F811
    """Listen was on (this device's choice): the reload waits for a click (autoplay), says Tap for sound, and the tap
    arms it; what is heard after plays."""
    air = Air()
    pg = console(firefox, site, air, device={"on": True, "volume": 1, "muted": False})
    wait(pg, "() => LivePlayer.on && !LivePlayer.armed && !!document.querySelector('#lp-on .lbl:not([hidden])')")
    assert prompt(pg) == "Tap for sound"
    pg.click("#lp-on")
    wait(pg, "() => LivePlayer.armed && LivePlayer.debug.cursor !== null")
    assert prompt(pg) == ""
    assert "NotSupportedError" not in pg.evaluate("window.__playErrors")
    air.heard("c1", "fm:FG1", "fire", True, 2, "FG1")
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'c1'")
    assert not pg.errors


def test_a_clip_played_by_hand_loads(firefox, site):  # noqa: F811
    air = Air()
    air.secs["h1"] = 2
    pg = console(firefox, site, air)
    pg.evaluate("""() => { window.__meta = null; player.addEventListener('loadedmetadata', () => { window.__meta = player.duration; },
                                                       { once: true }); document.body.click(); play('/api/audio/h1.wav'); }""")
    # its metadata read (the WAV decodes: 2 s). (What happens after depends on an audio device: on Linux, cubeb's null
    # context then fails the element, which a real Firefox, with a device, does not)
    wait(pg, "() => window.__meta !== null")
    assert abs(pg.evaluate("window.__meta") - 2) < 0.05


def test_every_unlock_sound_decodes_in_firefox(firefox):
    """Each data: WAV the scripts play to unlock sound loads in Firefox (an empty one fails: its error event)."""
    lits = {f"{p.name}:{m.start()}": m.group(0) for p in STATIC.glob("*.js")
            for m in re.finditer(r"data:audio/wav;base64,[A-Za-z0-9+/=]+", p.read_text())}
    assert len(lits) >= 3, lits.keys()
    pg = firefox.new_page()
    try:
        for name, u in lits.items():
            got = pg.evaluate("""(u) => new Promise((done) => { const a = new Audio(); a.preload = 'auto';
                a.addEventListener('loadedmetadata', () => done('ok')); a.addEventListener('error', () => done('error ' + a.error.code));
                a.src = u; a.load(); })""", u)
            assert got == "ok", f"{name}: {got}"
    finally:
        pg.close()


def test_the_alarm_siren_is_resumed_inside_the_tap(firefox, site):  # noqa: F811
    air = Air()
    pg = console(firefox, site, air)
    pg.mouse.click(5, 5)
    pg.wait_for_function("() => window.__resumes.some((r) => r.alarm)")
    assert all(r["active"] for r in pg.evaluate("window.__resumes") if r["alarm"])


def test_every_unlock_wav_has_samples():
    """(No browser) the data: WAVs in the scripts each hold at least one sample: Firefox refuses an empty one."""
    found = 0
    for p in STATIC.glob("*.js"):
        for m in re.finditer(r'"data:audio/wav;base64,([A-Za-z0-9+/=]+)"', p.read_text()):
            with wave.open(io.BytesIO(base64.b64decode(m.group(1)))) as w:
                assert w.getnframes() > 0, f"{p.name}: an empty WAV (Firefox: NotSupportedError)"
            found += 1
    assert found >= 3
