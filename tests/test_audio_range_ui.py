"""Every page that plays a clip still plays it from the real hub's /api/audio now that it answers byte ranges
(fix/live-lapse): the row ▶ player (cad.js play / playBtn), the console's Listen player (live-player.js), a page's or the
station's #t= start (station.js: the same WebServer handler), the alarm's Replay (alarm.js) and an airport pre-alert's
▶ (airport-alerts.js). Each plays past its first half second, and one asked to start partway starts there (it could not
before: no ranges, no seeking). Headless Chromium against a hub in this process; synthetic tones and ids only."""

from __future__ import annotations

import time

import pytest

from tests.test_audio_store import tone
from tests.test_cloud import HubRun, hub_cfg
from tests.test_reminders_ui import browser  # noqa: F401  (fixture)

# every media element a script plays, kept for the test to read (none of them is in the page)
WATCH = """(() => {
  window.__media = [];
  const play = HTMLMediaElement.prototype.play;
  HTMLMediaElement.prototype.play = function () { if (!window.__media.includes(this)) window.__media.push(this); return play.apply(this, arguments); };
})();"""


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setenv("SIZEUP_AUDIO_DIR", str(tmp_path / "objects"))
    monkeypatch.delenv("SIZEUP_AUDIO_BUCKET", raising=False)
    h = HubRun(hub_cfg(tmp_path, gis_layers=()))
    yield h
    h.close()


def clip(h, seconds=4.0, ago=6.0):
    now = time.time()
    cid = f"FG1-{int((now - ago) * 1000)}"
    h.app.apply("traffic", {"id": cid, "source": "FG1", "start": now - ago, "end": now - ago + seconds, "text": "",
                            "status": "done"}, tone(seconds))
    return cid


def console(browser, h, listen=None):  # noqa: F811
    ctx = browser.new_context(viewport={"width": 1600, "height": 1000})
    ctx.add_init_script(WATCH)
    ctx.add_init_script("try { localStorage.setItem('sizeup.cad.operator', 'JD'); } catch (e) {}")
    pg = ctx.new_page()
    pg.set_default_timeout(15000)
    pg.route(lambda url: not url.startswith(h.url), lambda route: route.abort())
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.goto(h.url + "/cad")
    pg.wait_for_function("typeof cad !== 'undefined' && cad.state")
    pg.click("body")                                  # a click: sound allowed (autoplay)
    return pg


def playing(pg, cid, past):
    """A media element playing this clip has reached `past` s (its own clock), with no error."""
    pg.wait_for_function("([cid, past]) => window.__media.some((m) => decodeURIComponent(m.src).includes(cid) && !m.error "
                         "&& m.currentTime > past)", arg=[cid, past], timeout=10000)


def first_time(pg, cid):
    """The first position seen once it plays: where it started."""
    return pg.evaluate("""(cid) => new Promise((ok) => {
      const go = () => { const m = window.__media.find((x) => decodeURIComponent(x.src).includes(cid) && !x.paused && x.currentTime > 0);
                         if (m) ok(m.currentTime); else setTimeout(go, 20); };
      go(); })""", cid)


def test_the_row_player_plays_a_clip_and_can_seek_in_it(browser, hub):  # noqa: F811
    cid = clip(hub)
    pg = console(browser, hub)
    pg.evaluate("(u) => window.play(u)", f"/api/audio/{cid}.wav")          # what a row's ▶ (playBtn) calls
    playing(pg, cid, 0.5)
    pg.evaluate("(cid) => { const m = window.__media.find((x) => x.src.includes(cid)); m.currentTime = 3.0; }", cid)
    playing(pg, cid, 3.0)
    assert not pg.errors, pg.errors


def test_a_t_fragment_starts_partway_as_the_station_page_and_pages_ask(browser, hub):  # noqa: F811
    """station.js plays /api/audio/<id>.wav#t=<s> (and cad.js a page from its voice): it starts there."""
    cid = clip(hub)
    pg = console(browser, hub)
    pg.evaluate("(u) => new Audio(u).play()", f"/api/audio/{cid}.wav#t=2.00")
    assert first_time(pg, cid) >= 1.9
    playing(pg, cid, 2.5)
    assert not pg.errors, pg.errors


def test_the_listen_player_plays_a_new_clip_from_the_hub(browser, hub):  # noqa: F811
    pg = console(browser, hub)
    pg.evaluate("""() => localStorage.setItem('sizeup.cad.listen', JSON.stringify({ rules: { 'view:all': 'priority',
                     'view:ours': 'priority', 'svc:fire': 'priority', 'src:fm:FG1': 'priority' } }))""")
    pg.reload()
    pg.wait_for_function("typeof cad !== 'undefined' && cad.state && window.LivePlayer")
    pg.click("#lp-on")
    pg.wait_for_function("() => LivePlayer.armed && LivePlayer.debug.cursor !== null")
    cid = clip(hub, ago=1.0)
    pg.wait_for_function(f"() => LivePlayer.debug.playing === '{cid}' && LivePlayer.debug.t > 0.5", timeout=15000)
    assert not pg.errors, pg.errors


def test_the_alarm_replay_plays_its_clip(browser, hub):  # noqa: F811
    cid = clip(hub)
    pg = console(browser, hub)
    pg.evaluate("""(cid) => {
      const a = { id: 9001, traffic_id: cid, has_clip: true, what: "Emergency button", who: "Test radio", at: Date.now() / 1000,
                  channel: "FG1", text: "", spans: [], named: [], drill: true };
      cad.state = Object.assign({}, cad.state, { alarms: { open: [a], notices: [], recent: [], windows: [], drill: true } });
      for (const f of cad.hooks) f();
      const b = [...document.querySelectorAll("button")].find((x) => x.textContent === "Replay");
      b.click();
    }""", cid)
    playing(pg, cid, 0.5)
    assert not pg.errors, pg.errors


def test_an_airport_pre_alerts_play_button_plays_its_clip(browser, hub):  # noqa: F811
    cid = clip(hub)
    pg = console(browser, hub)
    pg.evaluate("""(cid) => {
      const a = { id: 77, level: "low", at: Date.now() / 1000, source_name: "Test", channel: "", count: 1,
                  data: { drill: true, lines: [], aircraft: [], snippets: [{ id: cid, at: Date.now() / 1000, text: "test" }] } };
      const ol = document.createElement("ol");
      document.body.append(ol);
      AirportAlerts.column(ol, { open: [a] }, { time: (t) => String(t), readonly: true, more: false, select: () => null,
                                               alarms: {} });
      ol.querySelector(".aa-snip button").click();
    }""", cid)
    playing(pg, cid, 0.5)
    assert not pg.errors, pg.errors
