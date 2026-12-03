"""Live audio from the key-up (#986) in a browser: the console's Listen player (live-player.js) asks for what its person
hears (the want heartbeat), a fake station streams synthetic tone chunks into a real hub relay (sizeup/cloud/liveaudio.py)
behind a real WebServer, and playback starts from the stream, through WebAudio, before the clip exists. Its end decides the
clip: heard live (never played again), noise (stopped, nothing follows) or lost (the clip plays when it comes). Without
WebAudio, or a station without live audio, the clip plays as before.

Headless Chromium (skipped without Playwright, as on CI). Rows, ids and tones are invented. Prints the measured lag from
the fake key-up to the first audible sample (LIVE_LAG lines)."""

from __future__ import annotations

import json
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


# -- production, 2026-12-02: an airband transmission heard live, then its clip played again ------------------------------
TOWER = {"key": "air:HPN Tower", "system": "airband", "system_label": "Airband", "group": "Airband", "name": "HPN Tower",
         "service": "air", "tier": "", "ours": False, "mutable": False, "last": 0, "counts": [], "mhz": 118.575}


def tower_console(browser, site, air):  # noqa: F811
    """The console with HPN Tower in its sources and at Normal in this person's Listening."""
    from tests.test_live_player_ui import SOURCES
    air.prefs = {"signed_in": True, "id": 7, "prefs": {"listen": {"rules": {"view:ours": "priority",
                                                                            "src:air:HPN Tower": "normal"}}}}
    pg = open_console(browser, site, air)
    srcs = {**SOURCES, "sources": SOURCES["sources"] + [TOWER]}
    pg.route(lambda url: "/api/cad/comms/sources" in url, lambda route: route.fulfill(
        status=200, body=json.dumps({**srcs, "now": time.time()}), content_type="application/json"))
    listen_on(pg)
    wait(pg, "() => LivePlayer.debug.wanted.includes('air:HPN Tower')")
    assert until(lambda: "airband:HPN Tower" in site.wanted()), site.wanted()
    return pg


@pytest.mark.parametrize("lead", [0.2, 0.55], ids=["opening", "weak-sustained"])
def test_an_am_stream_heard_live_never_plays_its_clip_again(browser, site, lead):  # noqa: F811
    """The real sequence: the AM squelch keeps 0.4 s before the open and the lane 0.2 s, so the stream's chunk 0 begins
    0.2 s after its `start`, and the clip (offset 0) starts at `start`; a weak carrier's "sustained" opening (#270) starts
    them 0.55 s apart. Heard live in full: the clip is never fetched."""
    air = Air()
    fetched = []
    pg = tower_console(browser, site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    t = time.time()
    start = t - lead
    sid = f"HPNTower-{int(start * 1000)}"
    site.station.key_up(sid, "HPN Tower", 2.0, kind="airband", start=t, lead=lead, end={
        "outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 2.4}]})
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    site.station.join()
    air.heard(sid, "air:HPN Tower", "air", False, 2, "HPN Tower", system="airband", mhz=118.575, start=start)
    push(pg)
    wait(pg, f"() => LivePlayer.seen('{sid}')", timeout=8000)
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)
    pg.wait_for_timeout(800)
    assert not fetched, fetched
    assert not pg.errors, pg.errors


def test_a_clip_that_came_before_its_stream_is_not_played_twice(browser, site):  # noqa: F811
    """A short transmission: its clip (the events lane) reaches the console before its stream (the live lane, after the
    carrier has lasted 0.5 s): the clip plays, and the stream that shows up then is never played too."""
    air = Air()
    pg = tower_console(browser, site, air)
    t = time.time()
    start = t - 0.2
    sid = f"HPNTower-{int(start * 1000)}"
    air.heard(sid, "air:HPN Tower", "air", False, 0.6, "HPN Tower", system="airband", mhz=118.575, start=start)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === '{sid}'")
    live_played = []
    site.station.key_up(sid, "HPN Tower", 2.5, kind="airband", start=t, lead=0.2, end={
        "outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 2.9}]})
    deadline = time.time() + 4
    while time.time() < deadline:
        if pg.evaluate("() => LivePlayer.debug.playing") == f"live:{sid}":
            live_played.append(1)
        pg.wait_for_timeout(100)
    site.station.join()
    assert not live_played
    assert pg.evaluate("() => LivePlayer.debug.streams") >= 1           # it was seen, and left alone
    assert not pg.errors, pg.errors


# -- #1028 review: a clip and its stream, whichever comes first, play once ---------------------------------------------
def fg1_stream(site, sid, start, seconds, clip=None):
    """A stream on FG1 from `start` (its chunk 0 0.2 s before, as FM's), ending as `clip` (or not at all)."""
    site.station.key_up(sid, "FG1", seconds, start=start - 0.2, lead=-0.2, end=None if clip is None else {
        "outcome": "clip", "clips": [{"id": clip, "offset_s": 0.0, "dur_s": seconds}]})


def never(pg, js, seconds=3.0):
    end = time.time() + seconds
    while time.time() < end:
        assert not pg.evaluate(js), js
        pg.wait_for_timeout(100)


def test_a_clip_queued_before_its_stream_waits_for_it_and_plays_once(browser, site):  # noqa: F811
    air = Air()
    fetched = []
    pg = open_console(browser, site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    armed_and_wanting(pg, site)
    now0 = time.time()
    air.heard("FG1-x", "fm:FG1", "fire", True, 1.2, "FG1", start=now0 - 8)      # an earlier one, playing
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'FG1-x'")
    s0 = time.time()
    sid = f"FG1-{int(s0 * 1000)}"
    air.heard(sid, "fm:FG1", "fire", True, 3, "FG1", start=s0)                  # its clip, queued behind it
    push(pg)
    wait(pg, "() => LivePlayer.debug.priority === 1")
    fg1_stream(site, sid, s0, 3.0, clip=sid)                                     # ... then its stream (still on when
    #                                                                              its turn comes)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'", timeout=10000)
    site.station.join()
    wait(pg, f"() => LivePlayer.seen('{sid}') && !LivePlayer.debug.playing", timeout=10000)
    pg.wait_for_timeout(500)
    assert not any(sid in u for u in fetched), fetched
    assert not pg.errors, pg.errors


def test_a_clip_played_before_its_stream_came_is_not_followed_by_the_stream(browser, site):  # noqa: F811
    air = Air()
    fetched = []
    pg = open_console(browser, site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    armed_and_wanting(pg, site)
    s0 = time.time()
    sid = f"FG1-{int(s0 * 1000)}"
    air.heard(sid, "fm:FG1", "fire", True, 0.5, "FG1", start=s0)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === '{sid}'")
    wait(pg, "() => !LivePlayer.debug.playing")                                  # played whole
    fg1_stream(site, sid, s0, 1.5, clip=sid)                                     # its stream, late
    never(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    site.station.join()
    assert len([u for u in fetched if sid in u]) == 1
    assert not pg.errors, pg.errors


def test_a_fast_reply_on_the_channel_still_plays_live(browser, site):  # noqa: F811
    """An earlier exchange's clip, played just before, is not the new stream's clip (their starts are 0.9 s apart): the
    reply plays live."""
    air = Air()
    pg = open_console(browser, site, air)
    armed_and_wanting(pg, site)
    s0 = time.time()
    air.heard(f"FG1-{int(s0 * 1000)}", "fm:FG1", "fire", True, 0.4, "FG1", start=s0)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === 'FG1-{int(s0 * 1000)}'")
    s1 = s0 + 0.9                                                 # (inside the old -1..+2 s window)
    sid = f"FG1-{int(s1 * 1000)}"
    fg1_stream(site, sid, s1, 1.5, clip=sid)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'", timeout=8000)
    site.station.join()
    assert not pg.errors, pg.errors


def police_console(browser, site, air, script=""):  # noqa: F811
    air.prefs = {"signed_in": True, "id": 7, "prefs": {"listen": {"rules": {"view:ours": "priority", "view:police": "normal"}}}}
    site.relay.service_of = lambda st: "police" if st.kind == "p25" else "fire"
    pg = _console_without(browser, site, air, script) if script else open_console(browser, site, air)
    listen_on(pg)
    wait(pg, "() => LivePlayer.debug.wanted.includes('p25:westchester:2222')")
    assert until(lambda: "p25:westchester:2222" in site.wanted()), site.wanted()
    return pg


def pd_stream(site, sid, start, seconds, end=None):
    """A stream on PD Main (p25:westchester:2222), posted whole now."""
    from tests.live_fake_station import chunk
    n = int(seconds / 0.25)
    site.relay.ingest({"v": 1, "station": "", "streams": [dict(
        {"sid": sid, "kind": "p25", "key": "p25:westchester:2222", "source": "PD Main", "system": "westchester",
         "channel": "PD Main", "talkgroup": 2222, "start": start, "provisional": False,
         "chunks": [chunk(k, start + k * 0.25) for k in range(n)]}, **({"end": end} if end else {}))]})


@pytest.mark.parametrize("how", ["interrupted", "requeued"])
def test_a_clip_paused_partway_is_not_replayed_by_its_stream(browser, site, how):  # noqa: F811
    """A Normal clip interrupted by a Priority one was partly heard: its stream, showing up then, is not played (that
    would repeat its beginning); the clip resumes after the Priority one. requeued: the browser refused sound for the
    Priority one (autoplay), so both went back in the queue (the Normal one as the paused one) until the click."""
    air = Air()
    pg = police_console(browser, site, air)
    s0 = time.time()
    pd = f"PD-{int(s0 * 1000)}"
    air.heard(pd, "p25:westchester:2222", "police", False, 6, "PD Main", talkgroup=2222, start=s0)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === '{pd}' && LivePlayer.debug.t > 0.4")
    if how == "requeued":                                         # the next play() is refused once
        pg.evaluate("""() => { const real = HTMLMediaElement.prototype.play; let once = true;
            HTMLMediaElement.prototype.play = function () {
              if (once) { once = false; return Promise.reject(Object.assign(new Error("no"), { name: "NotAllowedError" })); }
              return real.call(this); }; }""")
    air.heard("fg-1", "fm:FG1", "fire", True, 1.0, "FG1")
    push(pg)
    if how == "requeued":
        wait(pg, f"() => !LivePlayer.armed && LivePlayer.debug.paused === '{pd}'")
    else:
        wait(pg, f"() => LivePlayer.debug.playing === 'fg-1' && LivePlayer.debug.paused === '{pd}'")
    sid = f"p25:westchester:2222:{int(s0 * 1000)}"
    pd_stream(site, sid, s0, 5.0)
    if how == "requeued":
        pg.click("#lp-on")                                        # Tap for sound
        wait(pg, "() => LivePlayer.armed")
    never(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'", seconds=4.0)
    assert not pg.errors, pg.errors


def test_a_row_held_too_long_takes_its_streams_place_in_the_queue(browser, site):  # noqa: F811
    """A row waiting for a stream whose end never comes is offered after HELD_MAX_S; the stream, still queued, leaves
    the queue: only the clip plays, never both."""
    air = Air()
    pg = police_console(browser, site, air, "window.SIZEUP_LIVE_HELD_MAX_S = 2;")
    s0 = time.time()
    air.heard("PD-x", "p25:westchester:2222", "police", False, 6, "PD Main", talkgroup=2222, start=s0 - 9)
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'PD-x'")                          # a Normal one, long, playing
    sid = f"p25:westchester:2222:{int(s0 * 1000)}"
    pd_stream(site, sid, s0, 2.0)                                                   # its stream, queued; no end
    wait(pg, "() => LivePlayer.debug.normal === 1")
    clip = f"PD-{int(s0 * 1000)}"
    air.heard(clip, "p25:westchester:2222", "police", False, 1, "PD Main", talkgroup=2222, start=s0 + 0.1)
    push(pg)
    wait(pg, "() => LivePlayer.debug.waits === 1")
    wait(pg, "() => LivePlayer.debug.waits === 0", timeout=8000)                  # held too long: offered
    end = time.time() + 15
    while time.time() < end:                                                     # the clip plays, the stream never
        playing = pg.evaluate("() => LivePlayer.debug.playing")
        assert playing != f"live:{sid}", "the stream played too"
        if playing == clip:
            break
        pg.wait_for_timeout(100)
    assert playing == clip
    assert not pg.errors, pg.errors


# -- digital (P25) streams: no pre-roll, the clip's id is the stream's, a call split into transmissions -----------------
def test_a_p25_stream_without_pre_roll_marks_its_clip_heard(browser, site):  # noqa: F811
    """A P25 stream starts at the grant: chunk 0 at its `start` (no pre-roll), its clip's id is the stream's sid
    (end.clips = [sid], offset 0). Heard live: the clip is never fetched."""
    air = Air()
    fetched = []
    pg = police_console(browser, site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    s0 = time.time()
    sid = f"p25:westchester:2222:{int(s0 * 1000)}"
    pd_stream(site, sid, s0, 2.0)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    air.heard(sid, "p25:westchester:2222", "police", False, 2, "PD Main", talkgroup=2222, start=s0)
    push(pg)
    pd_stream(site, sid, s0, 0, end={"outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 2.0}]})
    wait(pg, f"() => LivePlayer.seen('{sid}') && !LivePlayer.debug.playing", timeout=10000)
    pg.wait_for_timeout(800)
    assert not fetched, fetched
    assert not pg.errors, pg.errors


def test_a_p25_call_split_into_transmissions_plays_once(browser, site):  # noqa: F811
    """One stream for a call, several clips (#647's turns) with increasing offsets, their rows coming before and after
    the stream's end: each is marked heard, none is queued or fetched."""
    air = Air()
    fetched = []
    pg = police_console(browser, site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    s0 = time.time()
    sid = f"p25:westchester:2222:{int(s0 * 1000)}"
    turns = [(f"PD-{int(s0 * 1000)}", 0.0, 1.5), (f"PD-{int(s0 * 1000) + 2000}", 2.0, 1.0),
             (f"PD-{int(s0 * 1000) + 3500}", 3.5, 1.0)]
    pd_stream(site, sid, s0, 4.5)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    for cid, off, dur in turns[:2]:                                      # two rows come while it plays
        air.heard(cid, "p25:westchester:2222", "police", False, dur, "PD Main", talkgroup=2222, start=s0 + off)
    push(pg)
    wait(pg, "() => LivePlayer.debug.waits === 2")
    pd_stream(site, sid, s0, 0, end={"outcome": "clip", "clips": [
        {"id": cid, "offset_s": off, "dur_s": dur} for cid, off, dur in turns]})
    wait(pg, f"() => LivePlayer.seen('{turns[0][0]}') && LivePlayer.seen('{turns[1][0]}') && !LivePlayer.debug.playing",
         timeout=12000)
    cid, off, dur = turns[2]                                             # the last row after the end
    air.heard(cid, "p25:westchester:2222", "police", False, dur, "PD Main", talkgroup=2222, start=s0 + off)
    push(pg)
    pg.wait_for_timeout(1500)
    d = pg.evaluate("() => LivePlayer.debug")
    assert pg.evaluate(f"() => LivePlayer.seen('{cid}')") and d["normal"] == 0 and d["priority"] == 0 and not d["playing"]
    assert not fetched, fetched
    assert not pg.errors, pg.errors


def test_a_p25_stream_cut_short_plays_its_clip_from_where_live_stopped(browser, site):  # noqa: F811
    from tests.live_fake_station import chunk
    air = Air()
    pg = police_console(browser, site, air)
    s0 = time.time()
    sid = f"p25:westchester:2222:{int(s0 * 1000)}"
    pd_stream(site, sid, s0, 4.0)
    # this player's GET: held until the push has said "clip", then 2 s and the connection ends without an end (lost)
    cut = b"".join(site.relay.listen(sid, 0, wait=False)).splitlines()[:9]
    held = []
    pg.route(lambda url: "/api/live/" in url and "/want" not in url, lambda route: held.append(route))
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    pd_stream(site, sid, s0, 0, end={"outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 4.0}]})
    wait(pg, f"() => (cad.state.live_audio.streams || []).some((s) => s.sid === '{sid}' && s.ended)")
    pg.wait_for_timeout(200)
    held[0].fulfill(status=200, body=b"\\n".join(cut) + b"\\n", content_type="application/x-ndjson")
    wait(pg, f"() => LivePlayer.debug.playing !== 'live:{sid}'", timeout=8000)
    assert not pg.evaluate(f"() => LivePlayer.seen('{sid}')")
    air.heard(sid, "p25:westchester:2222", "police", False, 4, "PD Main", talkgroup=2222, start=s0)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === '{sid}' && LivePlayer.debug.t > 0.5", timeout=8000)
    assert pg.evaluate("() => LivePlayer.debug.t") < 3.0               # from where live stopped (about 1.5 s)
    assert not pg.errors, pg.errors


def test_an_fm_stream_joined_mid_carrier_plays_its_clip(browser, site):  # noqa: F811
    """FM's chunk 0 always sits 0.2 s before the open: a stream whose chunk 0 is 0.5 s after it joined mid-carrier (the
    want came late) and lost that speech, so its clip plays (a slack of 0.8 s, right for AM, would lose it)."""
    air = Air()
    fetched = []
    pg = open_console(browser, site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    armed_and_wanting(pg, site)
    s0 = time.time()
    sid = f"FG1-{int(s0 * 1000)}"
    site.station.key_up(sid, "FG1", 2.0, start=s0 + 0.5, lead=0.5, end={
        "outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 2.5}]})
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    site.station.join()
    air.heard(sid, "fm:FG1", "fire", True, 2.5, "FG1", start=s0)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === '{sid}'", timeout=10000)
    for _ in range(30):                      # (its request event may come just after the player took the clip)
        if any(sid in u for u in fetched):
            break
        pg.wait_for_timeout(100)
    assert any(sid in u for u in fetched)
    assert not pg.errors, pg.errors


def test_a_p25_call_joined_mid_way_plays_its_first_turn_and_not_the_rest(browser, site):  # noqa: F811
    """A split call's stream joined after its first turn (chunk 0 at 2.5 s, the first turn at 0-2 s, the second at
    2.5 s): the first turn was never heard, so its clip plays whole; the second was heard live and never plays."""
    from tests.live_fake_station import chunk
    air = Air()
    fetched = []
    pg = police_console(browser, site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    s0 = time.time()
    sid = f"p25:westchester:2222:{int(s0 * 1000)}"
    t1, t2 = f"PD-{int(s0 * 1000)}", f"PD-{int(s0 * 1000) + 2500}"
    site.relay.ingest({"v": 1, "station": "", "streams": [{
        "sid": sid, "kind": "p25", "key": "p25:westchester:2222", "source": "PD Main", "system": "westchester",
        "channel": "PD Main", "talkgroup": 2222, "start": s0, "provisional": False,
        "chunks": [chunk(k, s0 + 2.5 + k * 0.25) for k in range(6)]}]})
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    pd_stream(site, sid, s0, 0, end={"outcome": "clip", "clips": [{"id": t1, "offset_s": 0.0, "dur_s": 2.0},
                                                                   {"id": t2, "offset_s": 2.5, "dur_s": 1.5}]})
    wait(pg, f"() => LivePlayer.seen('{t2}') && !LivePlayer.debug.playing", timeout=10000)
    for cid, off, dur in ((t1, 0.0, 2.0), (t2, 2.5, 1.5)):
        air.heard(cid, "p25:westchester:2222", "police", False, dur, "PD Main", talkgroup=2222, start=s0 + off)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === '{t1}'", timeout=8000)
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)
    pg.wait_for_timeout(500)
    assert any(t1 in u for u in fetched) and not any(t2 in u for u in fetched), fetched
    assert not pg.errors, pg.errors


def test_a_short_p25_transmissions_clip_before_its_stream_plays_once(browser, site):  # noqa: F811
    """A short P25 transmission: its clip (id = the stream's sid; its start a little before the stream's, by the station's
    clock) reaches the console first and plays; the stream showing up then is never played (matched by id)."""
    air = Air()
    pg = police_console(browser, site, air)
    s0 = time.time()
    sid = f"p25:westchester:2222:{int(s0 * 1000)}"
    air.heard(sid, "p25:westchester:2222", "police", False, 0.6, "PD Main", talkgroup=2222, start=s0 - 0.2)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === '{sid}'")
    pd_stream(site, sid, s0, 3.0)
    never(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'", seconds=4.0)
    assert pg.evaluate("() => LivePlayer.debug.streams") >= 1
    assert not pg.errors, pg.errors


# -- #1035 review: the stall rule, a closed stream's hold and its lost end ----------------------------------------------
def test_audio_still_buffered_is_never_a_stall_only_running_dry_is(browser, site):  # noqa: F811
    """A stream's chunks all arrive at once (a burst after an uplink hiccup): no chunk comes for more than STALL_MS
    while 6 s of audio still plays: never a gap. Once the buffer has run dry for STALL_MS (no end), it is."""
    air = Air()
    pg = police_console(browser, site, air)
    s0 = time.time()
    sid = f"p25:westchester:2222:{int(s0 * 1000)}"
    pd_stream(site, sid, s0, 6.0)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    never(pg, "() => LivePlayer.debug.gap", seconds=3.5)
    assert pg.evaluate("() => LivePlayer.debug.playing") == f"live:{sid}"
    wait(pg, "() => LivePlayer.debug.gap", timeout=10000)
    assert not pg.errors, pg.errors


def closed_pd(site, sid, s0, n=6, end=None):
    from tests.live_fake_station import chunk
    base = {"sid": sid, "kind": "p25", "key": "p25:westchester:2222", "source": "PD Main", "system": "westchester",
            "channel": "PD Main", "talkgroup": 2222, "start": s0, "provisional": False}
    if end is None:
        site.relay.ingest({"v": 1, "station": "", "streams": [dict(base, closed=True,
                                                                   chunks=[chunk(k, s0 + k * 0.25) for k in range(n)])]})
    else:
        site.relay.ingest({"v": 1, "station": "", "streams": [dict(base, chunks=[], end=end)]})


def test_a_closed_streams_rows_wait_closed_wait_s_not_held_max_s(browser, site):  # noqa: F811
    """The push says the stream is closed: its rows wait CLOSED_WAIT_S (the hub's 180 s hold and a margin), not
    HELD_MAX_S; then they are offered as any other. (Shortened here: 1 s and 5 s.)"""
    air = Air()
    fetched = []
    pg = police_console(browser, site, air, "window.SIZEUP_LIVE_HELD_MAX_S = 1; window.SIZEUP_LIVE_CLOSED_WAIT_S = 5;")
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    s0 = time.time()
    sid = f"c1-t{int(s0)}"
    closed_pd(site, sid, s0)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)
    clip = f"PD-{int(s0 * 1000)}"                                     # (not its sid: only the end would say)
    air.heard(clip, "p25:westchester:2222", "police", False, 1.5, "PD Main", talkgroup=2222, start=s0 + 5)
    push(pg)
    wait(pg, "() => LivePlayer.debug.waits === 1")
    t = time.time()
    while time.time() - t < 2.5:                                      # past HELD_MAX_S: still waiting
        push(pg)
        assert pg.evaluate("() => LivePlayer.debug.waits") == 1
        pg.wait_for_timeout(250)
    deadline = time.time() + 8
    while pg.evaluate("() => LivePlayer.debug.waits") and time.time() < deadline:
        push(pg)
        pg.wait_for_timeout(250)
    assert pg.evaluate("() => LivePlayer.debug.waits") == 0
    wait(pg, f"() => LivePlayer.debug.playing === '{clip}'", timeout=8000)
    for _ in range(30):                      # (its request event may come just after the player took the clip)
        if any(clip in u for u in fetched):
            break
        pg.wait_for_timeout(100)
    assert any(clip in u for u in fetched)
    assert not pg.errors, pg.errors


@pytest.mark.parametrize("by", ["sid", "time"])
def test_a_closed_stream_heard_whole_that_ends_lost_is_not_played_again(browser, site, by):  # noqa: F811
    """A P25 emergency call's transmission: closed, played whole; the call's end never came (the hub's hold ran out:
    lost). Its clip (by its sid, or a one-piece call's bare id by source and start) counts as heard: never played."""
    air = Air()
    fetched = []
    pg = police_console(browser, site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    s0 = time.time()
    sid = f"c{int(s0)}-t1"
    clip = sid if by == "sid" else f"c{int(s0)}"                      # (a one-piece call keeps the bare call id)
    closed_pd(site, sid, s0)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)
    air.heard(clip, "p25:westchester:2222", "police", False, 1.5, "PD Main", talkgroup=2222, start=s0)
    push(pg)
    wait(pg, "() => LivePlayer.debug.waits === 1")
    closed_pd(site, sid, s0, end={"outcome": "lost", "clips": []})
    push(pg)
    wait(pg, f"() => LivePlayer.seen('{clip}') && LivePlayer.debug.waits === 0", timeout=8000)
    pg.wait_for_timeout(800)
    assert not fetched and not pg.evaluate("() => LivePlayer.debug.playing"), fetched
    assert not pg.errors, pg.errors


# -- the dock's Live toggle: per person, off = finished clips only, no live demand ------------------------------------
def live_traffic(pg):
    """Every /api/live/want body and every GET /api/live/<sid> this page sends from now on."""
    wants, gets = [], []

    def seen(r):
        if "/api/live/want" in r.url:
            wants.append(json.loads(r.post_data or "{}"))
        elif "/api/live/" in r.url:
            gets.append(r.url)
    pg.on("request", seen)
    return wants, gets


def live_off(pg, site):
    pg.click("#lp-live")
    wait(pg, "() => LivePlayer.prefs.live === false && LivePlayer.debug.wanted.length === 0")
    assert pg.get_attribute("#lp-live", "aria-pressed") == "false"
    assert until(lambda: site.wanted() == [], timeout=3), site.wanted()


def test_live_off_sends_no_demand_fetches_no_stream_and_plays_the_clip_as_before(browser, site):  # noqa: F811
    air = Air()
    fetched = []
    pg = open_console(browser, site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    armed_and_wanting(pg, site)
    wants, gets = live_traffic(pg)
    live_off(pg, site)
    # another person still wants FG1: the stream exists and is in this console's push, and is left alone
    site.relay.want.heartbeat("tab-other", "who:other@example.com", ["fm:FG1"], True)
    sid = f"FG1-{int(time.time() * 1000)}"
    site.station.key_up(sid, "FG1", 1.5, end={"outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 1.5}]})
    wait(pg, f"() => (cad.state.live_audio.streams || []).some((s) => s.sid === '{sid}')")
    never(pg, "() => LivePlayer.debug.live || LivePlayer.debug.streams > 0", seconds=2.0)
    site.station.join()
    air.heard(sid, "fm:FG1", "fire", True, 1.5, "FG1", start=site.station.keyup_at)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === '{sid}'")
    assert pg.evaluate("() => LivePlayer.debug.t") < 1.0          # the clip, whole, from its start
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)
    for _ in range(3):                                            # pushes go on: still nothing live
        push(pg)
        pg.wait_for_timeout(300)
    assert all(w.get("sources") == [] for w in wants), wants      # at most the one "nothing" heartbeat
    assert len(wants) <= 1, wants
    assert gets == [], gets
    assert len([u for u in fetched if sid in u]) == 1
    assert not pg.errors, pg.errors


def test_live_off_mid_stream_plays_its_clip_from_where_live_stopped_once(browser, site):  # noqa: F811
    air = Air()
    fetched = []
    pg = open_console(browser, site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    armed_and_wanting(pg, site)
    s0 = time.time()
    sid = f"FG1-{int(s0 * 1000)}"
    site.station.key_up(sid, "FG1", 4.0, end={"outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 4.0}]})
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}' && LivePlayer.debug.t > 1.2", timeout=8000)
    at = pg.evaluate("() => LivePlayer.debug.t")
    pg.click("#lp-live")
    wait(pg, f"() => LivePlayer.debug.playing !== 'live:{sid}'", timeout=1000)      # stopped at once
    wants, gets = live_traffic(pg)
    site.station.join()
    air.heard(sid, "fm:FG1", "fire", True, 4, "FG1", start=site.station.keyup_at)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === '{sid}' && LivePlayer.debug.t > 0.05", timeout=8000)
    t = pg.evaluate("() => LivePlayer.debug.t")
    assert at - 1.0 <= t < at + 1.0, (at, t)                     # from where live stopped: not again, nothing missed
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)
    pg.wait_for_timeout(500)
    assert len([u for u in fetched if sid in u]) == 1, fetched     # once
    assert gets == [] and all(w.get("sources") == [] for w in wants), (gets, wants)
    assert not pg.errors, pg.errors


def test_live_on_again_from_the_next_key_up_not_one_on_the_air(browser, site):  # noqa: F811
    air = Air()
    pg = open_console(browser, site, air)
    armed_and_wanting(pg, site)
    live_off(pg, site)
    site.relay.want.heartbeat("tab-other", "who:other@example.com", ["fm:FG1"], True)
    wants, gets = live_traffic(pg)
    s0 = time.time()
    on_air = f"FG1-{int(s0 * 1000)}"
    site.station.key_up(on_air, "FG1", 2.5, end={"outcome": "clip", "clips": [{"id": on_air, "offset_s": 0.0, "dur_s": 2.5}]})
    wait(pg, f"() => (cad.state.live_audio.streams || []).some((s) => s.sid === '{on_air}')")
    pg.click("#lp-live")                                          # on, while it is on the air
    wait(pg, "() => LivePlayer.prefs.live === true && LivePlayer.debug.wanted.includes('fm:FG1')")
    assert until(lambda: "fm:FG1" in site.wanted(), timeout=3), site.wanted()
    never(pg, f"() => LivePlayer.debug.playing === 'live:{on_air}'", seconds=1.5)
    site.station.join()
    assert not any(on_air in u for u in gets), gets
    nxt = f"FG1-{int(time.time() * 1000)}"
    site.station.key_up(nxt, "FG1", 1.5, end={"outcome": "clip", "clips": [{"id": nxt, "offset_s": 0.0, "dur_s": 1.5}]})
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{nxt}' && LivePlayer.debug.live", timeout=8000)
    assert any(nxt in u for u in gets), gets
    assert any(w.get("sources") for w in wants)
    site.station.join()
    assert not pg.errors, pg.errors


def test_live_off_while_a_live_priority_one_plays_over_a_normal_one(browser, site):  # noqa: F811
    """The live one on the second element (Priority over an interrupted Normal clip): it stops at once, the Normal one
    goes on, and its clip plays from where live stopped, once."""
    air = Air()
    fetched = []
    pg = police_console(browser, site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    pd = f"PD-{int(time.time() * 1000)}"
    air.heard(pd, "p25:westchester:2222", "police", False, 8, "PD Main", talkgroup=2222)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === '{pd}' && LivePlayer.debug.t > 0.3")
    sid = f"FG1-{int(time.time() * 1000)}"
    site.station.key_up(sid, "FG1", 4.0, end={"outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 4.0}]})
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}' && LivePlayer.debug.under === '{pd}' && LivePlayer.debug.t > 1.2",
         timeout=8000)
    at = pg.evaluate("() => LivePlayer.debug.t")
    pg.click("#lp-live")
    wait(pg, f"() => LivePlayer.debug.playing === '{pd}' && !LivePlayer.debug.under", timeout=1000)   # stopped at once
    site.station.join()
    air.heard(sid, "fm:FG1", "fire", True, 4, "FG1", start=site.station.keyup_at)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === '{sid}' && LivePlayer.debug.t > 0.05", timeout=8000)
    t = pg.evaluate("() => LivePlayer.debug.t")
    assert at - 1.0 <= t < at + 1.0, (at, t)
    wait(pg, f"() => LivePlayer.debug.playing !== '{sid}'", timeout=8000)
    assert len([u for u in fetched if sid in u]) == 1, fetched
    assert not pg.errors, pg.errors


def test_live_off_with_a_started_stream_back_in_the_queue_resumes_its_clip_where_it_stopped(browser, site):  # noqa: F811
    """A live Normal one interrupted, then the browser refused sound (both back in the queue, the live one as the paused
    one, detached): Live off then cuts it where it stopped; after Tap for sound its clip plays from there."""
    air = Air()
    pg = police_console(browser, site, air)
    s0 = time.time()
    sid = f"p25:westchester:2222:{int(s0 * 1000)}"
    pd_stream(site, sid, s0, 6.0)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}' && LivePlayer.debug.t > 1.5", timeout=8000)
    pg.evaluate("""() => { const real = HTMLMediaElement.prototype.play; let once = true;
        HTMLMediaElement.prototype.play = function () {
          if (once) { once = false; return Promise.reject(Object.assign(new Error("no"), { name: "NotAllowedError" })); }
          return real.call(this); }; }""")
    at = pg.evaluate("() => LivePlayer.debug.t")
    air.heard("fg-1", "fm:FG1", "fire", True, 0.5, "FG1")
    push(pg)
    wait(pg, f"() => !LivePlayer.armed && LivePlayer.debug.paused === 'live:{sid}'")
    pg.click("#lp-live")
    wait(pg, "() => LivePlayer.prefs.live === false && !LivePlayer.debug.paused")
    clip = f"PD-{int(s0 * 1000)}"
    pd_stream(site, sid, s0, 0, end={"outcome": "clip", "clips": [{"id": clip, "offset_s": 0.0, "dur_s": 6.0}]})
    pg.click("#lp-on")                                            # Tap for sound
    wait(pg, "() => LivePlayer.armed")
    air.heard(clip, "p25:westchester:2222", "police", False, 6, "PD Main", talkgroup=2222, start=s0)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === '{clip}' && LivePlayer.debug.t > 0.05", timeout=10000)
    t = pg.evaluate("() => LivePlayer.debug.t")
    assert at - 1.0 <= t < at + 1.5, (at, t)                     # from where it stopped, not from the start
    assert not pg.errors, pg.errors


# -- 2026-12-02: live sounded worse than its clip. The player resampled each 8 kHz chunk on its own (WebAudio's linear
# resampling, a sample held flat at every 250 ms join); now one continuous resampler at the AudioContext's rate, the
# blocks scheduled back to back, 16-bit PCM decoded, and how the stream played reported to the hub ----------------------
SPY = """() => {
  window.__sched = [];
  const st = AudioBufferSourceNode.prototype.start;
  AudioBufferSourceNode.prototype.start = function (when, off) {
    window.__sched.push({ when: when || 0, off: off || 0, now: this.context.currentTime, n: this.buffer.length, rate: this.buffer.sampleRate,
                          ctx: this.context.sampleRate, peak: Math.max(...this.buffer.getChannelData(0).map(Math.abs)),
                          data: window.__keep ? btoa(String.fromCharCode(...new Uint8Array(this.buffer.getChannelData(0).slice().buffer))) : "" });
    return st.apply(this, arguments);
  };
}"""


def test_a_pcm16_stream_plays_as_one_continuous_signal_at_the_contexts_rate_and_reports_how_it_played(browser, site):  # noqa: F811
    air = Air()
    pg = open_console(browser, site, air)
    pg.evaluate(SPY)
    pg.evaluate("() => { window.__keep = true; }")
    armed_and_wanting(pg, site)
    sid = f"FG1-{int(time.time() * 1000)}"
    site.station.key_up(sid, "FG1", 2.0, codec="pcm16_8k", end={"outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 2.0}]})
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}' && LivePlayer.debug.live")
    site.station.join()
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)
    sched = [s for s in pg.evaluate("() => window.__sched") if s["n"] > 100]
    assert sched, sched
    ctx = sched[0]["ctx"]
    assert all(s["rate"] == ctx for s in sched), {s["rate"] for s in sched}      # never an 8 kHz buffer for WebAudio
    for a, b in zip(sched, sched[1:]):                                            # sample after sample: no gap, no overlap
        assert abs(b["when"] - (a["when"] + a["n"] / ctx)) < 0.5 / ctx, (a, b)
    assert abs(sum(s["n"] for s in sched) - 2.0 * ctx) <= 64                       # all of it, the resampler's tail too
    assert all(0.15 < s["peak"] < 0.2 for s in sched[1:-1]), [s["peak"] for s in sched]   # 6000 / 32768 = 0.183: PCM, not mu-law
    # what the player scheduled, back to back, is the station's 600 Hz tone: nothing at the 250 ms joins (a resampler
    # restarted or flushed at each chunk leaves a dip or a click there)
    import base64 as b64

    import numpy as np
    y = np.concatenate([np.frombuffer(b64.b64decode(s["data"]), np.float32) for s in sched]).astype(np.float64)
    k = np.arange(len(y))
    m = slice(int(0.02 * ctx), len(y) - int(0.02 * ctx))
    best = None
    for lag in np.arange(-0.004, 0.004, 1 / ctx):                       # (the resampler's delay: under a sample at 8 kHz)
        ref = np.sin(2 * np.pi * 600 * (k / ctx + lag))
        a, b = np.linalg.lstsq(np.c_[ref[m], np.cos(2 * np.pi * 600 * (k[m] / ctx + lag))], y[m], rcond=None)[0]
        e = y[m] - a * ref[m] - b * np.cos(2 * np.pi * 600 * (k[m] / ctx + lag))
        if best is None or np.max(np.abs(e)) < best[0]:
            best = (np.max(np.abs(e)), np.hypot(a, b))
    worst, amp = best
    assert amp == pytest.approx(6000 / 32768, rel=0.02) and worst < amp * 10 ** (-40 / 20), (worst, amp)
    # its qos comes with the next heartbeat: one stream, nothing missing
    for _ in range(30):                     # (the page's routes run only while Playwright is called: wait in it)
        if sum(t["q_streams"] for t in site.relay.stats.window(300).values()):
            break
        pg.wait_for_timeout(200)
    assert sum(t["q_streams"] for t in site.relay.stats.window(300).values()) == 1
    t = {k: sum(w[k] for w in site.relay.stats.window(300).values()) for k in ("q_seq_gaps", "q_underruns")}
    assert t == {"q_seq_gaps": 0, "q_underruns": 0}, t
    assert not pg.errors, pg.errors


def test_the_lead_starts_at_the_kinds_seed_a_late_chunk_costs_its_lateness_and_the_source_keeps_the_grown_lead(browser, site):  # noqa: F811
    """A new FM source: its first sample 0.4 s (the seed) after its first chunk; ran dry (a chunk 1 s late), the next one
    plays REANCHOR_S (0.1 s) after it comes, not a whole lead after it (a second underrun in the stream, as a loaded
    machine may make one: at the lead grown a step, 0.5 s). The source's lead grows past what it measured (to the cap,
    0.8 s), and its next stream starts there; both go to the hub in the qos, the silence too."""
    air = Air()
    pg = open_console(browser, site, air)
    pg.evaluate(SPY)
    armed_and_wanting(pg, site)
    sched = fg1_key_up(pg, site, late_from=4, late_s=1.0)          # chunk 4 on: a second late
    ctx = sched[0]["ctx"]
    assert sched[0]["when"] - sched[0]["now"] == pytest.approx(0.4, abs=0.03)
    jumps = [(a, b) for a, b in zip(sched, sched[1:]) if b["when"] - (a["when"] + a["n"] / ctx) > 0.01]
    assert 1 <= len(jumps) <= 2, jumps                   # the underrun (and, loaded, one more) ...
    assert jumps[0][1]["when"] - jumps[0][1]["now"] == pytest.approx(0.1, abs=0.03)     # ... built again 0.1 s on
    if len(jumps) == 2:
        assert jumps[1][1]["when"] - jumps[1][1]["now"] == pytest.approx(0.5, abs=0.03)  # ... then at the grown lead
    lead = pg.evaluate("() => JSON.parse(localStorage.getItem('sizeup.cad.listen.lead'))")
    assert lead["fm:FG1"]["lead"] == pytest.approx(0.8)
    sched = fg1_key_up(pg, site)                         # the source's next stream: at its grown lead
    assert sched[0]["when"] - sched[0]["now"] == pytest.approx(0.8, abs=0.03)
    t = qos_sum(pg, site, 2)
    assert t["q_streams"] == 2 and t["q_lead0_ms"] == 400 + 800 and t["q_underruns"] == len(jumps), t
    gap = sum(b["when"] - (a["when"] + a["n"] / ctx) for a, b in jumps)      # the silence it put in, as scheduled
    assert t["q_gap_ms"] == pytest.approx(gap * 1000, abs=30) and 0.5 < gap < 1.6, (t, gap)
    assert not pg.errors, pg.errors


def fg1_key_up(pg, site, late_from=99, late_s=0.0, n=10, first_late_s=0.0, shifts=None):
    """One FM transmission of n pcm16 chunks, chunk late_from on late_s late (chunk 0 first_late_s late; shifts: {k: s}
    every chunk from k on s later still), posted to the relay in real time; the player's scheduled buffers (SPY) once it
    has played it."""
    from tests.live_fake_station import chunk as mk, stream as st
    t = time.time()
    sid = f"FG1-{int(t * 1000)}"

    def run():
        for k in range(n):
            due = t + 0.25 * (k + 1) + (late_s if k >= late_from else 0.0) + (first_late_s if k == 0 else 0.0) \
                + sum(v for j, v in (shifts or {}).items() if k >= j)
            time.sleep(max(0.0, due - time.time()))
            site.relay.ingest({"v": 1, "station": "st-test", "streams": [st(sid, "FG1", t, [mk(k, t + 0.25 * k, codec="pcm16_8k")])]})
        site.relay.ingest({"v": 1, "station": "st-test", "streams": [st(sid, "FG1", t, [], end={
            "outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": n * 0.25}]})]})
    th = threading.Thread(target=run, daemon=True)
    th.start()
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    while th.is_alive():
        pg.wait_for_timeout(100)
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)
    return [s for s in pg.evaluate("() => window.__sched.splice(0)") if s["n"] > 100]


def qos_sum(pg, site, n):
    """The relay's qos counts, every station, once n streams' reports came (the page's routes run only while
    Playwright is called: wait in it)."""
    for _ in range(40):
        if sum(w["q_streams"] for w in site.relay.stats.window(300).values()) >= n:
            break
        pg.wait_for_timeout(200)
    return {k: sum(w[k] for w in site.relay.stats.window(300).values())
            for k in ("q_streams", "q_underruns", "q_gap_ms", "q_lead0_ms", "q_spread_ms", "q_bad")}


def test_a_second_underrun_in_a_stream_plays_again_at_the_grown_lead_not_01_s(browser, site):  # noqa: F811
    """After the first underrun only REANCHOR_S (0.1 s) is left for the rest of the stream; a second one builds again at
    the lead grown a step (0.4 + 0.1 s), so a third is less likely."""
    air = Air()
    pg = open_console(browser, site, air)
    pg.evaluate(SPY)
    armed_and_wanting(pg, site)
    sched = fg1_key_up(pg, site, n=12, shifts={3: 0.8, 7: 0.8})
    ctx = sched[0]["ctx"]
    jumps = [b for a, b in zip(sched, sched[1:]) if b["when"] - (a["when"] + a["n"] / ctx) > 0.01]
    assert len(jumps) == 2, jumps
    assert jumps[0]["when"] - jumps[0]["now"] == pytest.approx(0.1, abs=0.03)
    assert jumps[1]["when"] - jumps[1]["now"] == pytest.approx(0.5, abs=0.03)
    assert not pg.errors, pg.errors


def test_the_spread_is_measured_from_the_most_on_time_chunk_not_chunk_0(browser, site):  # noqa: F811
    """Chunk 0 0.15 s late, the rest on time: measured from chunk 0 the rest looked early (spread 0, the review's 100 ms
    of jank read as nothing); from the most on-time chunk it is 0.15 s."""
    air = Air()
    pg = open_console(browser, site, air)
    pg.evaluate(SPY)
    armed_and_wanting(pg, site)
    fg1_key_up(pg, site, first_late_s=0.15)
    t = qos_sum(pg, site, 1)
    assert 100 <= t["q_spread_ms"] <= 260, t
    assert not pg.errors, pg.errors


def test_a_resume_starts_at_the_streams_own_lead_not_one_learned_meanwhile(browser, site):  # noqa: F811
    """Paused and resumed, a stream plays again at the lead it started with (lead0), not at what the source's record
    says now."""
    air = Air()
    pg = open_console(browser, site, air)
    pg.evaluate(SPY)
    armed_and_wanting(pg, site)
    from tests.live_fake_station import chunk as mk, stream as st
    t = time.time()
    sid = f"FG1-{int(t * 1000)}"
    site.relay.ingest({"v": 1, "station": "st-test", "streams": [st(sid, "FG1", t, [mk(k, t + 0.25 * k, codec="pcm16_8k")
                                                                                     for k in range(16)])]})
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}' && LivePlayer.debug.t > 0.5")
    pg.evaluate("() => localStorage.setItem('sizeup.cad.listen.lead', JSON.stringify({'fm:FG1': {lead: 0.8, at: Date.now()}}))")
    pg.click("#lp-pp")                                            # pause
    pg.wait_for_timeout(300)
    pg.evaluate("() => window.__sched.splice(0)")
    pg.click("#lp-pp")                                            # resume
    wait(pg, "() => window.__sched.length > 0")
    s0 = pg.evaluate("() => window.__sched[0]")
    assert s0["when"] - s0["now"] == pytest.approx(0.4, abs=0.03), s0
    assert not pg.errors, pg.errors


def test_an_unreadable_line_or_chunk_is_skipped_and_counted_never_the_stream(browser, site):  # noqa: F811
    """A line that isn't JSON, or a chunk whose data isn't base64: that chunk is skipped (its gap counted), the rest
    plays, and the qos says how many could not be read."""
    from tests.live_fake_station import chunk as mk
    air = Air()
    pg = open_console(browser, site, air)
    pg.evaluate(SPY)
    armed_and_wanting(pg, site)
    t = time.time()
    sid = f"FG1-{int(t * 1000)}"
    lines = [json.dumps({"sid": sid, "start": t, "first": 0})]
    for k in range(8):
        c = mk(k, t + 0.25 * k, codec="pcm16_8k")
        lines.append("{not json" if k == 2 else json.dumps({**c, "data": "%%%"} if k == 5 else c))
    lines.append(json.dumps({"end": {"outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 2.0}]}}))
    pg.route(lambda u: f"/api/live/{sid}" in u, lambda r: r.fulfill(status=200, body="\n".join(lines) + "\n",
                                                                    content_type="application/x-ndjson"))
    posts = []
    pg.on("request", lambda r: posts.append(r.post_data) if r.url.endswith("/api/live/want") and r.post_data else None)
    from tests.live_fake_station import stream as st
    site.relay.ingest({"v": 1, "station": "st-test", "streams": [st(sid, "FG1", t, [mk(0, t, codec="pcm16_8k")])]})
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)
    sched = [s for s in pg.evaluate("() => window.__sched") if s["n"] > 100]
    assert sum(s["n"] for s in sched) == pytest.approx(6 * 0.25 * sched[0]["ctx"], abs=64)      # 6 of 8 played
    for _ in range(30):
        q = [x for p in posts for x in json.loads(p).get("qos", []) if x["sid"] == sid]
        if q:
            break
        pg.wait_for_timeout(200)
    assert q and q[0]["bad"] == 2 and q[0]["sg"] >= 2, q
    assert not pg.errors, pg.errors


def test_an_end_that_comes_late_is_not_an_underrun_and_never_grows_the_lead(browser, site):  # noqa: F811
    """The resampler's last 3 ms go out with the stream's end; an end that comes 1.5 s after the last chunk (the audio long
    played out) drops them: no underrun in the qos, the source's lead as it was (a steady stream: one shrink step at most)."""
    from tests.live_fake_station import chunk as mk, stream as st
    air = Air()
    pg = open_console(browser, site, air)
    armed_and_wanting(pg, site)
    t = time.time()
    sid = f"FG1-{int(t * 1000)}"

    def run():
        for k in range(10):
            time.sleep(max(0.0, t + 0.25 * (k + 1) - time.time()))
            site.relay.ingest({"v": 1, "station": "st-test", "streams": [st(sid, "FG1", t, [mk(k, t + 0.25 * k, codec="pcm16_8k")])]})
        time.sleep(1.5)
        site.relay.ingest({"v": 1, "station": "st-test", "streams": [st(sid, "FG1", t, [], end={
            "outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 2.5}]})]})
    th = threading.Thread(target=run, daemon=True)
    th.start()
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    while th.is_alive():
        pg.wait_for_timeout(100)
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)
    t = qos_sum(pg, site, 1)
    assert (t["q_streams"], t["q_underruns"], t["q_gap_ms"]) == (1, 0, 0), t
    lead = pg.evaluate("() => JSON.parse(localStorage.getItem('sizeup.cad.listen.lead'))")["fm:FG1"]["lead"]
    assert 0.35 <= lead <= 0.4, lead
    assert not pg.errors, pg.errors


def test_a_join_of_a_long_ring_resamples_only_a_horizon_ahead(browser, site):  # noqa: F811
    """A ring of 15 s there at once (a join from 0): the player resamples and schedules at most HORIZON_S (3 s) ahead
    of what plays, never the whole ring in one go (seconds of main-thread work and ~23 MB on a slow device), and still
    plays all of it, back to back."""
    from tests.live_fake_station import chunk as mk, stream as st
    air = Air()
    pg = open_console(browser, site, air)
    pg.evaluate(SPY)
    armed_and_wanting(pg, site)
    t = time.time()
    sid = f"FG1-{int(t * 1000)}"
    site.relay.ingest({"v": 1, "station": "st-test", "streams": [st(sid, "FG1", t, [mk(k, t + 0.25 * k, codec="pcm16_8k")
                                                                                     for k in range(60)])]})
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    ahead = []
    for _ in range(12):
        pg.wait_for_timeout(250)
        ahead.append(pg.evaluate("""() => { const s = window.__sched.filter((b) => b.n > 100); if (!s.length) return 0;
                                     const l = s[s.length - 1]; return l.when + l.n / l.ctx - l.now; }"""))
    assert max(ahead) <= 3.0 + 0.3, ahead
    site.relay.ingest({"v": 1, "station": "st-test", "streams": [st(sid, "FG1", t, [], end={"outcome": "lost", "clips": []})]})
    wait(pg, "() => !LivePlayer.debug.playing", timeout=20000)
    sched = [s for s in pg.evaluate("() => window.__sched") if s["n"] > 100]
    ctx = sched[0]["ctx"]
    assert all(abs(b["when"] - (a["when"] + a["n"] / ctx)) < 0.5 / ctx for a, b in zip(sched, sched[1:]))
    assert sum(s["n"] for s in sched) == pytest.approx(15 * ctx, abs=64)
    assert not pg.errors, pg.errors
