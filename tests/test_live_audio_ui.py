"""Live audio from the key-up (#986) in a browser: the console's Listen player (live-player.js) asks for what its person
hears (the want heartbeat), a fake station streams synthetic tone chunks into a real hub relay (sizeup/cloud/liveaudio.py)
behind a real WebServer, and playback starts from the stream, through WebAudio, before the clip exists. Its end decides the
clip: heard live (never played again), noise (stopped, nothing follows) or lost (the clip plays when it comes). Without
WebAudio, or a station without live audio, the clip plays as before.

Headless Chromium (skipped without Playwright, as on CI). Rows, ids and tones are invented. Prints the measured lag from
the fake key-up to the first audible sample (LIVE_LAG lines)."""

from __future__ import annotations

import os
import threading
import time

import pytest

from sizeup import sourcekeys
from sizeup.cloud.liveaudio import Relay, Want
from tests.live_fake_station import FakeStation
from tests.test_live_player_ui import Air, listen_on, open_console, push
from tests.test_reminders_ui import browser  # noqa: F401  (fixture)


SHOTS = os.environ.get("SIZEUP_SHOTS", "")


class LiveSite:
    def __init__(self, tmp_path, monkeypatch, station_live=True):
        from sizeup.cad.api import CadApi
        from sizeup.cad.automode import AutoDispatch
        from sizeup.web.server import WebServer
        from tests.test_cad import make_cad
        monkeypatch.setattr(AutoDispatch, "hand_dispatch", lambda self: None)
        monkeypatch.setattr(sourcekeys, "may_see_context", lambda broadcast_ok=False: True)
        self.cad = make_cad(tmp_path)
        self.relay = Relay(Want(), log=lambda m: None)
        self.relay.station_live = lambda: station_live
        self.relay.ours_of = lambda row: row.get("source") == "fm:FG1"
        self.cad.live_audio = self.relay.state
        self.ws = WebServer("127.0.0.1", 0, {"timezone": "America/New_York"}, lambda: {"time": 0}, lambda cid: None,
                            lambda iid: False, cad=CadApi(self.cad), live=self.relay)
        self.relay.on_change = self.ws.poke
        threading.Thread(target=self.ws.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.ws.httpd.server_address[1]}"
        self.station = FakeStation(self.relay.ingest)

    def wanted(self) -> list[str]:
        return self.relay.want.signal()["channels"]


@pytest.fixture
def site(tmp_path, monkeypatch):
    s = LiveSite(tmp_path, monkeypatch)
    yield s
    s.ws.shutdown()


def until(fn, timeout=10.0, every=0.05):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(every)
    return False


def wait(pg, js, timeout=10000):
    pg.wait_for_function(js, timeout=timeout)


def armed_and_wanting(pg, site):
    listen_on(pg)
    wait(pg, "() => LivePlayer.debug.wanted.includes('fm:FG1')")
    assert until(lambda: "fm:FG1" in site.wanted()), site.wanted()


def test_playback_starts_from_the_stream_before_the_clip_exists_and_the_clip_never_replays(browser, site):  # noqa: F811
    air = Air()
    fetched = []
    pg = open_console(browser, site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    armed_and_wanting(pg, site)
    # the person's Listening: Our calls (FG1, Fire Dispatch) Priority, the rest Off: exactly those are asked for
    assert sorted(site.wanted()) == ["fm:FG1", "p25:westchester:1111"]
    sid = f"FG1-{int(time.time() * 1000)}"
    site.station.key_up(sid, "FG1", 3.0, end={"outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 3.0}]})
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}' && LivePlayer.debug.live")
    wait(pg, f"() => LivePlayer.debug.firstAudible['{sid}'] > 0")
    lag = pg.evaluate(f"() => LivePlayer.debug.firstAudible['{sid}']") / 1000 - site.station.keyup_at
    print(f"LIVE_LAG key-up -> first audible sample: {lag:.3f} s")
    assert 0.25 < lag < 2.5, lag                      # the first chunk is 250 ms of air: never before that
    assert not air.rows and not air.pending and not fetched      # no clip yet: what plays is the stream
    assert pg.is_visible("#lp-now .lp-live")
    if SHOTS:
        pg.locator("#lp").screenshot(path=f"{SHOTS}/live-dock.png")
    site.station.join()
    # the clip arrives (the station's events lane): heard live, never played again
    air.heard(sid, "fm:FG1", "fire", True, 3, "FG1", start=site.station.keyup_at)
    push(pg)
    wait(pg, f"() => LivePlayer.seen('{sid}')")
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)
    pg.wait_for_timeout(500)
    assert not any(sid in u for u in fetched), fetched
    assert pg.evaluate("() => LivePlayer.debug.waits") == 0
    # Listen off: this tab leaves the want set at once (not at the end of its lease)
    pg.click("#lp-off")
    assert until(lambda: site.wanted() == [], timeout=3), site.wanted()
    assert not pg.errors, pg.errors


def test_noise_stops_and_nothing_follows(browser, site):  # noqa: F811
    air = Air()
    pg = open_console(browser, site, air)
    armed_and_wanting(pg, site)
    sid = f"FG1-{int(time.time() * 1000)}"
    site.station.key_up(sid, "FG1", 1.5)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    site.station.join()
    site.relay.ingest({"streams": [{"sid": sid, "kind": "fm", "key": "fm:FG1", "channel": "FG1", "start": site.station.keyup_at,
                                    "chunks": [], "end": {"outcome": "dropped", "clips": []}}]})
    wait(pg, "() => !LivePlayer.debug.playing && LivePlayer.debug.priority === 0 && LivePlayer.debug.normal === 0", timeout=5000)
    assert not pg.errors, pg.errors


def test_a_lost_stream_plays_its_clip_when_it_comes(browser, site):  # noqa: F811
    air = Air()
    pg = open_console(browser, site, air)
    armed_and_wanting(pg, site)
    sid = f"FG1-{int(time.time() * 1000)}"
    site.station.key_up(sid, "FG1", 1.0)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    site.station.join()
    site.relay._forget(sid)                           # a hub handover: the new leader has no ring
    site.relay.on_change()
    wait(pg, f"() => LivePlayer.debug.playing !== 'live:{sid}'", timeout=8000)
    air.heard(sid, "fm:FG1", "fire", True, 3, "FG1", start=site.station.keyup_at)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === '{sid}'", timeout=8000)
    assert not pg.errors, pg.errors


def test_an_off_channels_stream_is_never_asked_for_or_played(browser, site):  # noqa: F811
    air = Air()
    pg = open_console(browser, site, air)
    armed_and_wanting(pg, site)
    sid = f"PDM-{int(time.time() * 1000)}"
    got = site.relay.ingest({"streams": [{"sid": sid, "kind": "p25", "key": "p25:westchester:2222", "system": "westchester",
                                          "talkgroup": 2222, "start": time.time(), "chunks": []}]})
    assert got["dropped"] == {"unwanted": 1} and site.relay.streams == {}
    assert not pg.errors, pg.errors


@pytest.mark.parametrize("why", ["no-webaudio", "station-without-live"])
def test_the_clip_plays_as_before_without_live_audio(browser, tmp_path, monkeypatch, why):  # noqa: F811
    s = LiveSite(tmp_path, monkeypatch, station_live=why != "station-without-live")
    try:
        air = Air()
        if why == "no-webaudio":
            ctx_init = "delete window.AudioContext; delete window.webkitAudioContext;"
        else:
            ctx_init = ""
        pg = open_console(browser, s, air) if not ctx_init else _console_without(browser, s, air, ctx_init)
        listen_on(pg)
        pg.wait_for_timeout(1500)
        assert pg.evaluate("() => LivePlayer.debug.wanted") == [] and s.wanted() == []
        air.heard("FG1-1", "fm:FG1", "fire", True, 1, "FG1")
        push(pg)
        wait(pg, "() => LivePlayer.debug.playing === 'FG1-1'")
        assert not pg.errors, pg.errors
    finally:
        s.ws.shutdown()


def _console_without(browser, site, air, script):  # noqa: F811
    ctx = browser.new_context(viewport={"width": 1600, "height": 1000})
    ctx.add_init_script(script)
    orig = browser.new_context
    browser.new_context = lambda **kw: ctx
    try:
        return open_console(browser, site, air)
    finally:
        browser.new_context = orig
