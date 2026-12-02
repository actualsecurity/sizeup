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


def test_a_ring_trimmed_at_its_front_never_marks_the_clip_heard(browser, site, monkeypatch):  # noqa: F811
    """#1006 review: the player got the stream without its beginning (the ring's front trimmed: a late start, a long
    transmission, the total cap): the beginning was never heard, so its clip plays when it comes."""
    from sizeup.cloud import liveaudio
    from tests.live_fake_station import chunk, stream
    monkeypatch.setattr(liveaudio, "RING_S", 0.5)                 # two chunks of 250 ms
    air = Air()
    pg = open_console(browser, site, air)
    armed_and_wanting(pg, site)
    t0 = time.time()
    sid = f"FG1-{int(t0 * 1000)}"
    site.relay.ingest({"v": 1, "station": "", "streams": [stream(sid, "FG1", t0, [chunk(k, t0 - 0.2 + k * 0.25) for k in range(6)])]})
    assert site.relay.streams[sid].first_seq == 4
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    site.relay.ingest({"v": 1, "station": "", "streams": [stream(sid, "FG1", t0, [], end={
        "outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 1.3}]})]})
    wait(pg, f"() => LivePlayer.debug.playing !== 'live:{sid}'", timeout=8000)
    assert not pg.evaluate(f"() => LivePlayer.seen('{sid}')")
    air.heard(sid, "fm:FG1", "fire", True, 2, "FG1", start=t0)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === '{sid}'", timeout=8000)
    assert pg.evaluate("() => LivePlayer.debug.t") < 1.0           # whole: from its start
    assert not pg.errors, pg.errors


def test_a_stream_cut_short_here_plays_its_clip_from_where_live_stopped(browser, site):  # noqa: F811
    """#1006 review: the push says the stream became clip X, but this player's own stream ended "lost" partway (its ring
    went: a resume after the keep ran out, a dropped connection): never taken as heard; the clip plays from where live
    stopped."""
    from tests.live_fake_station import chunk, stream
    air = Air()
    pg = open_console(browser, site, air)
    armed_and_wanting(pg, site)
    t0 = time.time()
    sid = f"FG1-{int(t0 * 1000)}"
    site.relay.ingest({"v": 1, "station": "", "streams": [stream(sid, "FG1", t0, [chunk(k, t0 - 0.2 + k * 0.25) for k in range(16)])]})
    # this player's GET: held until the push has said "clip"; then the first 2 s, and the connection ends without an end
    # (lost) while the hub has all 4 s
    cut = b"".join(site.relay.listen(sid, 0, wait=False)).splitlines()[:9]
    held = []
    pg.route(lambda url: "/api/live/" in url and "/want" not in url, lambda route: held.append(route))
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    site.relay.ingest({"v": 1, "station": "", "streams": [stream(sid, "FG1", t0, [], end={
        "outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 3.8}]})]})     # the push: clip
    wait(pg, f"() => (cad.state.live_audio.streams || []).some((s) => s.sid === '{sid}' && s.ended && s.ended.outcome === 'clip')")
    pg.wait_for_timeout(200)                                      # (the player has taken it: its stream's end is "clip")
    assert len(held) == 1
    held[0].fulfill(status=200, body=b"\n".join(cut) + b"\n", content_type="application/x-ndjson")
    wait(pg, f"() => LivePlayer.debug.playing !== 'live:{sid}'", timeout=8000)
    assert not pg.evaluate(f"() => LivePlayer.seen('{sid}')")
    air.heard(sid, "fm:FG1", "fire", True, 4, "FG1", start=t0)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === '{sid}' && LivePlayer.debug.t > 0.5", timeout=8000)
    assert pg.evaluate("() => LivePlayer.debug.t") < 3.0          # from where live stopped (about 1.3 s), not the end
    assert not pg.errors, pg.errors


def test_the_handover_follows_end_clips_not_the_sid(browser, site):  # noqa: F811
    """On FG1 / FG2 a leading MDC burst is trimmed, so the clip's id (and start) differ from the stream's sid: the row
    waits for the stream by its source and time, and end.clips alone says it was heard."""
    air = Air()
    fetched = []
    pg = open_console(browser, site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    armed_and_wanting(pg, site)
    sid = f"FG1-{int(time.time() * 1000)}"
    site.station.key_up(sid, "FG1", 2.0)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    site.station.join()
    clip_at = site.station.keyup_at + 0.3
    clip = f"FG1-{int(clip_at * 1000)}"
    assert clip != sid
    air.heard(clip, "fm:FG1", "fire", True, 2, "FG1", start=clip_at)      # the row comes before the stream's end
    push(pg)
    pg.wait_for_timeout(400)
    assert pg.evaluate("() => LivePlayer.debug.waits") == 1              # it waits: it may be this stream's clip
    site.relay.ingest({"v": 1, "station": "", "streams": [{"sid": sid, "kind": "fm", "key": "fm:FG1", "channel": "FG1",
                       "start": site.station.keyup_at, "chunks": [],
                       "end": {"outcome": "clip", "clips": [{"id": clip, "offset_s": 0.3, "dur_s": 1.6}]}}]})
    wait(pg, f"() => LivePlayer.seen('{clip}')", timeout=8000)
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)
    pg.wait_for_timeout(500)
    assert not any(clip in u for u in fetched), fetched
    assert pg.evaluate("() => LivePlayer.debug.waits") == 0
    assert not pg.errors, pg.errors


def test_a_paused_player_wants_nothing_live_and_wants_it_again_on_resume(browser, site):  # noqa: F811
    """The admin's option (b) on #986: Listen on and armed but paused (or held) sends no live demand: [] at once, so the
    channel leaves live_want; Play again: the demand comes back (live from the next transmission, clips until then)."""
    air = Air()
    pg = open_console(browser, site, air)
    armed_and_wanting(pg, site)
    pg.click("#lp-pp")                                            # pause
    wait(pg, "() => LivePlayer.debug.wanted.length === 0")
    assert until(lambda: site.wanted() == [], timeout=3), site.wanted()
    pg.click("#lp-pp")                                            # play
    wait(pg, "() => LivePlayer.debug.wanted.includes('fm:FG1')")
    assert until(lambda: "fm:FG1" in site.wanted(), timeout=3), site.wanted()
    assert not pg.errors, pg.errors


def test_a_player_fetches_only_the_streams_in_its_own_selection(browser, site):  # noqa: F811
    """Per session: the push lists every stream (ids and metadata, no audio) to every signed-in console; a player GETs
    only those its Listening holds at Priority or Normal. Here another listener wants PD Main; this one has it Off."""
    from tests.live_fake_station import chunk, stream
    air = Air()
    gets = []
    pg = open_console(browser, site, air)
    pg.on("request", lambda r: gets.append(r.url) if "/api/live/" in r.url and "/want" not in r.url else None)
    armed_and_wanting(pg, site)
    assert pg.evaluate("() => LivePlayer.debug.wantedPriority") == ["fm:FG1", "p25:westchester:1111"]
    site.relay.want.heartbeat("tab-other", "who:other@example.com", ["p25:westchester:2222"], True)
    t = time.time()
    pd = f"p25:westchester:2222:{int(t * 1000)}"
    site.relay.ingest({"v": 1, "station": "", "streams": [{
        "sid": pd, "kind": "p25", "key": "p25:westchester:2222", "source": "PD Main", "system": "westchester",
        "channel": "PD Main", "talkgroup": 2222, "start": t, "provisional": False,
        "chunks": [chunk(k, t + k * 0.25) for k in range(8)]}]})
    fg = f"FG1-{int(t * 1000)}"
    site.relay.ingest({"v": 1, "station": "", "streams": [stream(fg, "FG1", t, [chunk(k, t - 0.2 + k * 0.25) for k in range(8)])]})
    wait(pg, f"() => (cad.state.live_audio.streams || []).length === 2")
    pushed = pg.evaluate("() => JSON.stringify(cad.state.live_audio)")
    assert pd in pushed and fg in pushed and '"data"' not in pushed and "chunks" not in pushed
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{fg}'")
    pg.wait_for_timeout(1500)
    assert any(fg in u for u in gets) and not any("2222" in u for u in gets), gets
    assert not pg.errors, pg.errors


def test_a_closed_p25_stream_plays_whole_frees_the_player_and_hands_over_at_its_end(browser, site):  # noqa: F811
    """C2: a P25 emergency call's transmission: its audio is complete (closed) long before its end (the call's end).
    The player plays it whole and moves on; its clip row waits for the end; the end marks it heard."""
    from tests.live_fake_station import chunk
    air = Air()
    fetched = []
    air.prefs = {"signed_in": True, "id": 7, "prefs": {"listen": {"rules": {"view:ours": "priority", "view:police": "normal"}}}}
    site.relay.service_of = lambda st: "police" if st.kind == "p25" else "fire"
    pg = open_console(browser, site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    listen_on(pg)
    wait(pg, "() => LivePlayer.debug.wanted.includes('p25:westchester:2222')")
    assert until(lambda: "p25:westchester:2222" in site.wanted()), site.wanted()
    s0 = time.time()
    sid = f"c1-t{int(s0)}"
    base = {"sid": sid, "kind": "p25", "key": "p25:westchester:2222", "source": "PD Main", "system": "westchester",
            "channel": "PD Main", "talkgroup": 2222, "start": s0, "provisional": False}
    site.relay.ingest({"v": 1, "station": "", "streams": [dict(base, closed=True,
                                                               chunks=[chunk(k, s0 + k * 0.25) for k in range(6)])]})
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)         # played whole; the player is free (no end yet)
    air.heard(sid, "p25:westchester:2222", "police", False, 1.5, "PD Main", talkgroup=2222, start=s0)
    push(pg)
    wait(pg, "() => LivePlayer.debug.waits === 1")                     # its row waits for the end
    assert until(lambda: site.relay.listening == {}, timeout=3)        # its GET over (it ends at "closed")
    site.relay.ingest({"v": 1, "station": "", "streams": [dict(base, chunks=[], end={
        "outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 1.9}]})]})
    wait(pg, f"() => LivePlayer.seen('{sid}') && LivePlayer.debug.waits === 0", timeout=8000)
    pg.wait_for_timeout(500)
    assert not fetched, fetched
    assert not pg.errors, pg.errors
