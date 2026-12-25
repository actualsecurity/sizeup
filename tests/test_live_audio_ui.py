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
from urllib.parse import unquote

import pytest

from sizeup import sourcekeys
from sizeup.cloud.liveaudio import Relay, Want
from tests.live_fake_station import FakeStation
from tests.test_live_player_ui import Air, listen_on, open_console, push
from tests.test_reminders_ui import browser  # noqa: F401  (fixture)


SHOTS = os.environ.get("SIZEUP_SHOTS", "")


@pytest.fixture(autouse=True)
def _pages_closed(request):
    """Every page a test opened is closed after it: left open (the module's browser), each kept its timers, its push
    stream and its heartbeat going, ~70 of them by the end of the file on a 2-CPU runner (main went red late in it)."""
    yield
    if "browser" in request.fixturenames:
        for c in list(request.getfixturevalue("browser").contexts):
            try:
                c.close()
            except Exception:  # noqa: BLE001 - one already gone
                pass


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
                            cad=CadApi(self.cad), live=self.relay)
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
    assert pw_until(pg, lambda: "fm:FG1" in site.wanted()), site.wanted()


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


def beats(site):
    """Every heartbeat's sources the hub takes from now on (a list, in order)."""
    got, real = [], site.relay.want.heartbeat
    def spy(lid, person, sources, *a, **kw):
        got.append(list(sources or []))
        return real(lid, person, sources, *a, **kw)
    site.relay.want.heartbeat = spy
    return got


def blip(pg, how):
    """One state push in which live audio looks off for a moment: its live_audio missing, or on: false."""
    pg.evaluate("""(how) => { const s = Object.assign({}, cad.state);
      if (how === "missing") delete s.live_audio; else s.live_audio = { on: false, streams: [] };
      cad.state = s; for (const f of cad.hooks) f(); }""", how)


@pytest.mark.parametrize("how", ["missing", "off"])
def test_a_push_that_says_live_is_off_for_a_moment_never_drops_the_want(browser, site, how):  # noqa: F811
    """#1184: a push with live_audio missing or off for one tick sent [] at once, taking the tab out of the set (a
    stream playing then ended lost once the grace ran out). Now nothing is sent: the lease covers it, the channel never
    leaves the set, and the next push (live on) goes on as before; a stream on the air meanwhile plays live."""
    air = Air()
    pg = open_console(browser, site, air)
    armed_and_wanting(pg, site)
    got = beats(site)
    blip(pg, how)
    assert pg.evaluate("() => LivePlayer.debug.wanted").count("fm:FG1") == 1
    end = time.time() + 2.5                          # (the real pushes come back with live on meanwhile)
    while time.time() < end:
        assert "fm:FG1" in site.wanted(), (site.wanted(), got)
        pg.wait_for_timeout(100)
    assert [] not in got, got
    s0 = time.time()
    sid = f"FG1-{int(s0 * 1000)}"
    fg1_stream(site, sid, s0, 2.0)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    site.station.join()
    assert [] not in got, got
    assert not pg.errors, pg.errors


def test_live_off_at_the_hub_lets_the_lease_lapse_and_on_again_wants_at_once(browser, site, monkeypatch):  # noqa: F811
    """#1184: the hub's live audio off for longer (the station offline): no [] from the tab, its want lapses at the end
    of its lease; on again, the tab is back in the set at the next push."""
    from sizeup.cloud import liveaudio
    monkeypatch.setattr(liveaudio, "LISTENER_LEASE_S", 2.0)
    air = Air()
    pg = open_console(browser, site, air)
    armed_and_wanting(pg, site)
    got = beats(site)
    site.relay.station_live = lambda: False
    assert pw_until(pg, lambda: site.wanted() == [], timeout=liveaudio.LISTENER_LEASE_S + 4), site.wanted()   # lapsed
    assert [] not in got, got
    site.relay.station_live = lambda: True
    assert pw_until(pg, lambda: "fm:FG1" in site.wanted(), timeout=3), site.wanted()
    assert not pg.errors, pg.errors


def test_the_channels_list_empty_for_a_moment_never_drops_the_want(browser, site):  # noqa: F811
    """#1184: the channels' list (GET /api/cad/comms/sources) answered empty once (the tree not there yet after a
    handover): nothing wanted would have been sent as [] at once. The lease covers it; the next list wants as before."""
    from tests.test_live_player_ui import SOURCES
    air = Air()
    pg = open_console(browser, site, air)
    armed_and_wanting(pg, site)
    got = beats(site)
    srcs = {"body": {**SOURCES, "sources": []}}
    pg.route(lambda url: "/api/cad/comms/sources" in url, lambda route: route.fulfill(
        status=200, body=json.dumps({**srcs["body"], "now": time.time()}), content_type="application/json"))
    def reload_sources():
        pg.evaluate("() => { cad.state = Object.assign({}, cad.state, { radio_main: 'm' + Math.random() }); for (const f of cad.hooks) f(); }")
    with pg.expect_response(lambda r: "/api/cad/comms/sources" in r.url):
        reload_sources()
    pg.wait_for_timeout(1500)
    assert "fm:FG1" in site.wanted(), (site.wanted(), got)
    assert [] not in got, got
    srcs["body"] = SOURCES
    with pg.expect_response(lambda r: "/api/cad/comms/sources" in r.url):
        reload_sources()
    assert pw_until(pg, lambda: got and "fm:FG1" in got[-1], timeout=4), got
    assert [] not in got, got
    assert not pg.errors, pg.errors


@pytest.mark.parametrize("act", ["live_off", "listen_off", "pause"])
def test_a_stop_chosen_while_live_looks_off_still_leaves_the_set_at_once(browser, site, act):  # noqa: F811
    """#1184: while the hub's live audio looks off (the tab sends nothing then), Live off, Listen off or Pause still
    send [] at once: the channel leaves the set well before the lease would run out."""
    air = Air()
    pg = open_console(browser, site, air)
    armed_and_wanting(pg, site)
    got = beats(site)
    site.relay.station_live = lambda: False
    blip(pg, "off")
    pg.click({"live_off": "#lp-live", "listen_off": "#lp-off", "pause": "#lp-pp"}[act])
    # (pw_until: the page's routes hold its requests, the [] one too, while the test only sleeps)
    assert pw_until(pg, lambda: site.wanted() == [], timeout=3), site.wanted()
    assert [] in got, got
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
    # (the channel's own sid prefix: "2222" alone is also in another stream's millisecond id whenever the clock has it)
    assert any(fg in u for u in gets) and not any("p25:westchester:2222:" in unquote(u) for u in gets), gets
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
    assert pw_until(pg, lambda: "p25:westchester:2222" in site.wanted()), site.wanted()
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


def test_a_clip_queued_before_its_stream_plays_once_and_the_stream_never_late(browser, site):  # noqa: F811
    """Its stream starts while another one plays (the player busy at its level): the clip, already queued, plays once,
    whole; the stream is never played late from the ring (LIVE_ONLY_WHEN_FREE)."""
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
    fg1_stream(site, sid, s0, 3.0, clip=sid)                                     # ... then its stream, still on air
    #                                                                              when the clip's turn comes
    wait(pg, f"() => LivePlayer.debug.playing === '{sid}'", timeout=10000)
    never(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'", seconds=2.0)
    site.station.join()
    wait(pg, "() => !LivePlayer.debug.playing", timeout=10000)
    assert len([u for u in fetched if sid in u]) == 1, fetched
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
    air.heard(f"FG1-{int(s0 * 1000)}", "fm:FG1", "fire", True, 0.1, "FG1", start=s0)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === 'FG1-{int(s0 * 1000)}'", timeout=15000)
    # (live only while the player is free, #1051: the reply keys up once the clip has played, as on air. Headless
    # Chromium under load may hold a played-out <audio> for many seconds before its `ended`: once it has played to
    # its end it is skipped (]), as the person would; it still counts as played just before)
    wait(pg, "() => LivePlayer.debug.t >= 0.09", timeout=20000)
    if pg.evaluate("() => !!LivePlayer.debug.playing"):
        pg.keyboard.press("]")
    wait(pg, "() => !LivePlayer.debug.playing", timeout=10000)
    s1 = max(s0 + 0.9, time.time())                               # (inside the old -1..+2 s window) ...
    if s1 - s0 > 2.0:                                             # ... unless the clip took this long to play here
        pytest.skip(f"the clip took {s1 - s0:.1f} s to play on this machine: the reply is no longer inside the window")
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
    assert pw_until(pg, lambda: "p25:westchester:2222" in site.wanted()), site.wanted()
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


# -- fix/live-lapse: overlapping transmissions, the want heartbeat in a hidden tab, a lapse, a hand play ------------------
def pw_until(pg, fn, timeout=10.0):
    """until(), waiting in Playwright's own loop: a plain sleep holds every routed request of the page meanwhile."""
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        pg.wait_for_timeout(100)
    return False


def overlap_console(browser, site, air, script=""):  # noqa: F811
    """FG1 and Fire Dispatch (p25 1111) Priority (Our calls); PD Main and HPN Tower Normal."""
    from tests.test_live_player_ui import SOURCES
    site.relay.ours_of = lambda row: row.get("source") in ("fm:FG1", "p25:westchester:1111")
    site.relay.service_of = lambda st: {"p25": "fire", "airband": "air"}.get(st.kind, "fire")
    air.prefs = {"signed_in": True, "id": 7, "prefs": {"listen": {"rules": {
        "view:ours": "priority", "src:p25:westchester:2222": "normal", "src:air:HPN Tower": "normal"}}}}
    pg = _console_without(browser, site, air, script) if script else open_console(browser, site, air)
    srcs = {**SOURCES, "sources": SOURCES["sources"] + [TOWER]}
    pg.route(lambda url: "/api/cad/comms/sources" in url, lambda route: route.fulfill(
        status=200, body=json.dumps({**srcs, "now": time.time()}), content_type="application/json"))
    listen_on(pg)
    wait(pg, "() => ['fm:FG1', 'p25:westchester:1111', 'p25:westchester:2222', 'air:HPN Tower']"
             ".every((k) => LivePlayer.debug.wanted.includes(k))")
    assert pw_until(pg, lambda: {"fm:FG1", "p25:westchester:1111", "p25:westchester:2222", "airband:HPN Tower"}
                 <= set(site.wanted())), site.wanted()
    return pg


def p25_stream(site, sid, tg, start, seconds, end=None):
    """A stream on a county talkgroup, its chunks posted whole now (on air until its end)."""
    from tests.live_fake_station import chunk
    name = {1111: "Fire Dispatch", 2222: "PD Main"}[tg]
    site.relay.ingest({"v": 1, "station": "", "streams": [dict(
        {"sid": sid, "kind": "p25", "key": f"p25:westchester:{tg}", "source": name, "system": "westchester",
         "channel": name, "talkgroup": tg, "start": start, "provisional": False,
         "chunks": [chunk(k, start + k * 0.25) for k in range(int(seconds / 0.25))]}, **({"end": end} if end else {}))]})


def test_two_priority_streams_overlapping_the_second_plays_its_clip_whole_after_the_first(browser, site):  # noqa: F811
    """The admin (2026-12-02): two transmissions of one level overlapping on different sources wait, one at a time,
    in air-time order, and "the second should play the recorded/posted/finished audio clip not the live"."""
    air = Air()
    fetched = []
    pg = overlap_console(browser, site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    s0 = time.time()
    first = f"FG1-{int(s0 * 1000)}"
    fg1_stream(site, first, s0, 4.0, clip=first)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{first}'")
    s1 = time.time()
    second = f"p25:westchester:1111:{int(s1 * 1000)}"
    p25_stream(site, second, 1111, s1, 1.5)                                     # on air while the first plays ...
    wait(pg, f"() => (cad.state.live_audio.streams || []).some((s) => s.sid === '{second}')")
    site.station.join()
    air.heard(first, "fm:FG1", "fire", True, 4, "FG1", start=s0)
    push(pg)
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)                    # ... and still when it ends
    never(pg, f"() => LivePlayer.debug.playing === 'live:{second}'", seconds=1.5)
    p25_stream(site, second, 1111, s1, 0, end={"outcome": "clip", "clips": [{"id": second, "offset_s": 0.0, "dur_s": 1.5}]})
    air.heard(second, "p25:westchester:1111", "fire", True, 1.5, "Fire Dispatch", talkgroup=1111, start=s1)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === '{second}'", timeout=10000)
    assert pg.evaluate("() => LivePlayer.debug.t") < 1.0                         # whole: from its start
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)
    got = [unquote(u) for u in fetched]
    assert len([u for u in got if second in u]) == 1 and not any(first in u for u in got), got
    assert not pg.errors, pg.errors


def test_two_normal_streams_overlapping_the_second_waits_for_its_clip_never_its_stream(browser, site):  # noqa: F811
    """Normal behind Normal the same; its clip not in yet when the first ends (the second still on air): the player
    waits for the clip, never plays the stream late, and then plays the clip whole."""
    air = Air()
    fetched = []
    pg = overlap_console(browser, site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    s0 = time.time()
    first = f"p25:westchester:2222:{int(s0 * 1000)}"
    p25_stream(site, first, 2222, s0, 1.5)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{first}'")
    p25_stream(site, first, 2222, s0, 0, end={"outcome": "clip", "clips": [{"id": first, "offset_s": 0.0, "dur_s": 1.5}]})
    t = time.time()
    second = f"HPNTower-{int(t * 1000)}"
    site.station.key_up(second, "HPN Tower", 4.0, kind="airband", start=t, end={
        "outcome": "clip", "clips": [{"id": second, "offset_s": 0.0, "dur_s": 4.0}]})
    wait(pg, f"() => (cad.state.live_audio.streams || []).some((s) => s.sid === '{second}')")
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)                    # the first done; the second on air
    never(pg, f"() => LivePlayer.debug.playing === 'live:{second}'", seconds=2.0)
    site.station.join()
    air.heard(second, "air:HPN Tower", "air", False, 4, "HPN Tower", system="airband", mhz=118.575, start=t)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === '{second}'", timeout=8000)
    assert pg.evaluate("() => LivePlayer.debug.t") < 1.0
    # "playing" comes before the clip's GET has left the browser: its audio running means it has
    wait(pg, f"() => LivePlayer.debug.playing === '{second}' && LivePlayer.debug.t > 0.3")
    assert len([u for u in fetched if second in u]) == 1, fetched
    assert not pg.errors, pg.errors


# A window hidden or covered (macOS Chrome counts an occluded window as hidden): the page's own timers clamped (to 60 s
# here: Chrome's intensive throttling allows 1/min) and the state stream silent, as when it fell back to polling on
# those clamped timers. A Worker's timers run on.
THROTTLE = """(() => {
  // every page timer goes through these from the start, so hiding clamps the ones already running too (as Chrome does)
  window.__throttle = false;
  const ST = window.setTimeout.bind(window), SI = window.setInterval.bind(window);
  const CT = window.clearTimeout.bind(window), CI = window.clearInterval.bind(window);
  const MIN = 60000, ids = new Map();
  let next = 1;
  const call = (f, a) => (typeof f === "function" ? f(...a) : (0, eval)(String(f)));
  window.setTimeout = function (f, ms, ...a) {
    const id = next++, t0 = Date.now();
    const run = () => {
      if (window.__throttle && Date.now() - t0 < MIN) { ids.set(id, ST(run, 200)); return; }
      ids.delete(id);
      call(f, a);
    };
    ids.set(id, ST(run, ms));
    return id;
  };
  window.clearTimeout = function (id) { if (ids.has(id)) { CT(ids.get(id)); ids.delete(id); } else CT(id); };
  window.setInterval = function (f, ms, ...a) {
    let last = Date.now();
    return SI(() => {
      const now = Date.now();
      if (window.__throttle && now - last < MIN) return;
      last = now;
      call(f, a);
    }, ms);
  };
  window.clearInterval = CI;
  const ES = window.EventSource;
  window.EventSource = function (u, o) {
    const es = new ES(u, o);
    let h = null;
    Object.defineProperty(es, "onmessage", { set(f) { h = f; }, get() { return h; } });
    es.addEventListener("message", (ev) => { if (!window.__throttle && h) h(ev); });
    return es;
  };
  window.EventSource.prototype = ES.prototype;
  Object.defineProperty(document, "visibilityState", { get: () => (window.__throttle ? "hidden" : "visible") });
  Object.defineProperty(document, "hidden", { get: () => !!window.__throttle });
})();"""


def hide(pg, on=True):
    pg.evaluate(f"() => {{ window.__throttle = {'true' if on else 'false'}; document.dispatchEvent(new Event('visibilitychange')); }}")


def live_push(pg, site):
    """One state push with the relay's live_audio now (the throttled poll that finally comes)."""
    pg.evaluate("(la) => { cad.state = Object.assign({}, cad.state, { live_audio: la }); for (const f of cad.hooks) f(); }",
                site.relay.state())


def test_the_want_lease_holds_while_the_tab_is_hidden_with_no_audio(browser, site):  # noqa: F811
    """22:27Z report: the heartbeat must not depend on the page's own timers or the push. Hidden, no audio, timers
    clamped, no push: the listener stays in the want set past its lease."""
    from sizeup.cloud import liveaudio
    air = Air()
    pg = _console_without(browser, site, air, THROTTLE)
    armed_and_wanting(pg, site)
    hide(pg)
    end = time.time() + liveaudio.LISTENER_LEASE_S + 3
    while time.time() < end:
        assert "fm:FG1" in site.wanted(), "the lease lapsed while hidden"
        pg.wait_for_timeout(250)
    assert not pg.errors, pg.errors


def test_after_a_lapse_the_next_stream_plays_live(browser, site):  # noqa: F811
    """The want lapsed (its POSTs failed for longer than the lease) in a hidden tab: once they go through again the
    want is back by itself, so the next stream is relayed and plays live from the first push that announces it."""
    from sizeup.cloud import liveaudio
    air = Air()
    pg = _console_without(browser, site, air, THROTTLE)
    armed_and_wanting(pg, site)
    hide(pg)
    pg.route(lambda url: url.endswith("/api/live/want"), lambda route: route.abort())
    assert pw_until(pg, lambda: site.wanted() == [], timeout=liveaudio.LISTENER_LEASE_S + 3), site.wanted()   # lapsed
    pg.unroute(lambda url: url.endswith("/api/live/want"))
    pg.unroute_all()
    pg.route(lambda url: "/api/cad/comms?" in url, air.comms)
    pg.route(lambda url: "/api/audio/" in url, air.audio)
    assert pw_until(pg, lambda: "fm:FG1" in site.wanted(), timeout=4), "the want never came back while hidden"
    s0 = time.time()
    sid = f"FG1-{int(s0 * 1000)}"
    fg1_stream(site, sid, s0, 2.0, clip=sid)
    assert pw_until(pg, lambda: sid in site.relay.streams, timeout=3)
    live_push(pg, site)
    hide(pg, False)                                                               # (sound playing: not throttled)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'", timeout=5000)
    site.station.join()
    assert not pg.errors, pg.errors


def test_a_lapse_mid_stream_is_counted_and_its_clip_plays_from_where_live_stopped(browser, site):  # noqa: F811
    air = Air()
    fetched = []
    pg = open_console(browser, site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    armed_and_wanting(pg, site)
    s0 = time.time()
    sid = f"FG1-{int(s0 * 1000)}"
    fg1_stream(site, sid, s0, 8.0)                                                # no end: cut by the lapse
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}' && LivePlayer.debug.t > 1.0")
    pg.route(lambda url: url.endswith("/api/live/want"), lambda route: route.abort())
    w = site.relay.want
    with w._lock:                                                                 # its lease runs out now
        for k, v in list(w._listeners.items()):
            w._listeners[k] = (v[0], v[1], 0.0)
    assert site.wanted() == []
    wait(pg, f"() => LivePlayer.debug.playing !== 'live:{sid}'", timeout=12000)   # the hub ended it lost
    assert sum(t["want_lapsed"] for t in site.relay.stats.totals().values()) == 1
    site.station.join()
    air.heard(sid, "fm:FG1", "fire", True, 8, "FG1", start=s0)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === '{sid}' && LivePlayer.debug.t > 0.2", timeout=8000)
    t = pg.evaluate("() => LivePlayer.debug.t")
    assert 1.0 < t < 7.0, t                                                       # from where live stopped
    assert len([u for u in fetched if sid in u]) == 1
    assert not pg.errors, pg.errors


def test_a_closed_tab_still_releases_the_want_at_once(browser, site):  # noqa: F811
    """The Worker's timer never outlives its page: closing the tab takes it out of the set now, not at its lease."""
    air = Air()
    pg = open_console(browser, site, air)
    armed_and_wanting(pg, site)
    pg.close()
    assert until(lambda: site.wanted() == [], timeout=3), site.wanted()


def test_a_stream_cut_by_a_hand_play_plays_its_clip_from_where_live_stopped_once(browser, site):  # noqa: F811
    """A clip played by hand (any row's ▶) holds the live one and drops this tab's want (the admin, #986 option b): the
    stream ends lost at the hub; after the hand play its clip plays from where live stopped, once."""
    air = Air()
    fetched = []
    pg = open_console(browser, site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    armed_and_wanting(pg, site)
    s0 = time.time()
    sid = f"FG1-{int(s0 * 1000)}"
    fg1_stream(site, sid, s0, 9.0)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}' && LivePlayer.debug.t > 1.0")
    air.secs["hand-1"] = 5.0
    pg.evaluate("() => window.play('/api/audio/hand-1.wav')")
    assert pw_until(pg, lambda: site.wanted() == [], timeout=2), site.wanted()           # held: no live demand
    wait(pg, f"() => (cad.state.live_audio.streams || []).some((s) => s.sid === '{sid}' && s.ended && s.ended.outcome === 'lost')",
         timeout=10000)
    site.station.join()
    wait(pg, "() => !LivePlayer.debug.held", timeout=10000)                       # the hand play is over
    air.heard(sid, "fm:FG1", "fire", True, 9, "FG1", start=s0)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === '{sid}' && LivePlayer.debug.t > 0.2", timeout=12000)
    t = pg.evaluate("() => LivePlayer.debug.t")
    assert 0.8 < t < 8.0, t                                                       # from where live stopped
    wait(pg, "() => !LivePlayer.debug.playing", timeout=12000)
    assert len([u for u in fetched if sid in u]) == 1, fetched
    assert not pg.errors, pg.errors


def test_a_normal_stream_behind_a_normal_backlog_plays_its_clip_in_order(browser, site):  # noqa: F811
    """The admin: live "if its normal it goes in order until the queue is caught up": a Normal stream that starts while
    Normal clips wait is never live; its clip plays after them, in air-time order."""
    air = Air()
    order = []
    pg = overlap_console(browser, site, air)
    pg.on("request", lambda r: order.append(unquote(r.url).rsplit("/", 1)[-1]) if "/api/audio/" in r.url else None)
    t0 = time.time()
    for k, rid in enumerate(("PD-a", "PD-b", "PD-c")):                         # a backlog: one playing, two waiting
        air.heard(rid, "p25:westchester:2222", "fire", False, 1.5, "PD Main", talkgroup=2222, start=t0 - 6 + k)
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'PD-a' && LivePlayer.debug.normal === 2")
    t = time.time()
    sid = f"HPNTower-{int(t * 1000)}"
    site.station.key_up(sid, "HPN Tower", 7.0, kind="airband", start=t, end={         # on air past the backlog
        "outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 7.0}]})
    wait(pg, f"() => (cad.state.live_audio.streams || []).some((s) => s.sid === '{sid}')")
    wait(pg, "() => LivePlayer.debug.playing === 'PD-c'", timeout=8000)
    never(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'", seconds=2.5)
    site.station.join()
    air.heard(sid, "air:HPN Tower", "air", False, 7, "HPN Tower", system="airband", mhz=118.575, start=t)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === '{sid}'", timeout=15000)
    for _ in range(30):                      # (its request event may come just after the player took the clip)
        if len(order) >= 4:
            break
        pg.wait_for_timeout(100)
    assert order == ["PD-a.wav", "PD-b.wav", "PD-c.wav", f"{sid}.wav"], order
    assert not pg.errors, pg.errors


def test_a_priority_stream_goes_live_at_once_over_a_normal_backlog(browser, site):  # noqa: F811
    """The admin: "live jumps the line, if its prioritized traffic ahead of the line"."""
    air = Air()
    pg = overlap_console(browser, site, air)
    t0 = time.time()
    for k, rid in enumerate(("PD-a", "PD-b", "PD-c")):
        air.heard(rid, "p25:westchester:2222", "fire", False, 3, "PD Main", talkgroup=2222, start=t0 - 6 + k)
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'PD-a' && LivePlayer.debug.normal === 2")
    s0 = time.time()
    sid = f"FG1-{int(s0 * 1000)}"
    fg1_stream(site, sid, s0, 2.0, clip=sid)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'", timeout=5000)
    assert pg.evaluate("() => LivePlayer.debug.paused") == "PD-a"                  # interrupted, resumes after
    site.station.join()
    assert not pg.errors, pg.errors



def test_a_clip_still_on_its_way_is_waited_for_and_a_later_stream_is_not_live(browser, site):  # noqa: F811
    """Review of #1051: Normal A live; B keys up during A (clip-only); both end; C keys up before B's clip is in: C is
    not live (B's clip is still on its way, ahead of it in air time); B's clip plays when it comes, then C's."""
    air = Air()
    order = []
    pg = overlap_console(browser, site, air)
    pg.on("request", lambda r: order.append(unquote(r.url).rsplit("/", 1)[-1]) if "/api/audio/" in r.url else None)
    s0 = time.time()
    a = f"p25:westchester:2222:{int(s0 * 1000)}"
    p25_stream(site, a, 2222, s0, 1.5)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{a}'")
    tb = time.time()
    b = f"HPNTower-{int(tb * 1000)}"
    site.station.key_up(b, "HPN Tower", 1.0, kind="airband", start=tb, end={
        "outcome": "clip", "clips": [{"id": b, "offset_s": 0.0, "dur_s": 1.0}]})
    wait(pg, "() => LivePlayer.debug.pending === 1")
    p25_stream(site, a, 2222, s0, 0, end={"outcome": "clip", "clips": [{"id": a, "offset_s": 0.0, "dur_s": 1.5}]})
    site.station.join()
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)                    # A and B over; B's clip not in
    tc = time.time()
    c = f"p25:westchester:2222:{int(tc * 1000)}"
    p25_stream(site, c, 2222, tc, 1.0)
    wait(pg, f"() => (cad.state.live_audio.streams || []).some((s) => s.sid === '{c}')")
    never(pg, f"() => LivePlayer.debug.playing === 'live:{c}'", seconds=1.5)
    p25_stream(site, c, 2222, tc, 0, end={"outcome": "clip", "clips": [{"id": c, "offset_s": 0.0, "dur_s": 1.0}]})
    air.heard(b, "air:HPN Tower", "air", False, 1, "HPN Tower", system="airband", mhz=118.575, start=tb)
    air.heard(c, "p25:westchester:2222", "fire", False, 1, "PD Main", talkgroup=2222, start=tc)
    push(pg)
    wait(pg, f"() => LivePlayer.seen('{c}') && !LivePlayer.debug.playing && !LivePlayer.debug.normal", timeout=10000)
    assert [x for x in order if x in (f"{b}.wav", f"{c}.wav")] == [f"{b}.wav", f"{c}.wav"], order
    assert pg.evaluate("() => LivePlayer.debug.pending") == 0 and not pg.errors, pg.errors


def test_a_stream_keyed_up_while_a_clip_is_on_its_way_never_goes_live_late(browser, site):  # noqa: F811
    """Review of #1051: Normal A live; B keys up during A (clip-only); C keys up after both ended but before B's clip is
    in, and is still on air when B's clip has played: C is not played live late (the placeholder made it clip-only
    when it keyed up), its clip plays whole after B's."""
    air = Air()
    order = []
    pg = overlap_console(browser, site, air)
    pg.on("request", lambda r: order.append(unquote(r.url).rsplit("/", 1)[-1]) if "/api/audio/" in r.url else None)
    s0 = time.time()
    a = f"p25:westchester:2222:{int(s0 * 1000)}"
    p25_stream(site, a, 2222, s0, 1.5)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{a}'")
    tb = time.time()
    b = f"HPNTower-{int(tb * 1000)}"
    site.station.key_up(b, "HPN Tower", 1.0, kind="airband", start=tb, end={
        "outcome": "clip", "clips": [{"id": b, "offset_s": 0.0, "dur_s": 1.0}]})
    wait(pg, "() => LivePlayer.debug.pending === 1")
    p25_stream(site, a, 2222, s0, 0, end={"outcome": "clip", "clips": [{"id": a, "offset_s": 0.0, "dur_s": 1.5}]})
    site.station.join()
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)
    tc = time.time()
    c = f"p25:westchester:2222:{int(tc * 1000)}"
    p25_stream(site, c, 2222, tc, 1.0)                                         # on air, no end yet
    wait(pg, f"() => (cad.state.live_audio.streams || []).some((s) => s.sid === '{c}')")
    pg.wait_for_timeout(500)
    air.heard(b, "air:HPN Tower", "air", False, 1, "HPN Tower", system="airband", mhz=118.575, start=tb)
    push(pg)
    wait(pg, f"() => LivePlayer.seen('{b}') && !LivePlayer.debug.playing", timeout=8000)
    never(pg, f"() => LivePlayer.debug.playing === 'live:{c}'", seconds=2.0)    # C still on air: not live, late
    p25_stream(site, c, 2222, tc, 0, end={"outcome": "clip", "clips": [{"id": c, "offset_s": 0.0, "dur_s": 1.0}]})
    air.heard(c, "p25:westchester:2222", "fire", False, 1, "PD Main", talkgroup=2222, start=tc)
    push(pg)
    wait(pg, f"() => LivePlayer.seen('{c}') && !LivePlayer.debug.playing", timeout=8000)
    assert [x for x in order if x in (f"{b}.wav", f"{c}.wav")] == [f"{b}.wav", f"{c}.wav"], order
    assert not pg.errors, pg.errors


def test_a_p25_clip_named_by_its_sid_lets_go_of_its_place_though_it_starts_outside_the_window(browser, site):  # noqa: F811
    """Review of #1051: a P25 clip is named by its stream's sid. A closed P25 stream (no end yet) whose clip starts
    outside clipFirst's -2.5/+1.3 s window still lets go of its place the moment the clip comes; else the queue at its
    level (all live, for a Priority one) waited for CLOSED_WAIT_S, about 3 min."""
    air = Air()
    order = []
    pg = overlap_console(browser, site, air)
    pg.on("request", lambda r: order.append(unquote(r.url).rsplit("/", 1)[-1]) if "/api/audio/" in r.url else None)
    s0 = time.time()
    a = f"p25:westchester:1111:{int(s0 * 1000)}"
    p25_stream(site, a, 1111, s0, 1.5)                                         # Priority, live
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{a}'")
    tb = time.time()
    b = f"p25:westchester:2222:{int(tb * 1000)}"
    p25_stream(site, b, 2222, tb, 1.0)                                         # Normal during it: clip-only, no end
    wait(pg, "() => LivePlayer.debug.pending === 1")
    p25_stream(site, a, 1111, s0, 0, end={"outcome": "clip", "clips": [{"id": a, "offset_s": 0.0, "dur_s": 1.5}]})
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)
    air.heard(b, "p25:westchester:2222", "fire", False, 1, "PD Main", talkgroup=2222, start=tb - 4.0)
    push(pg)
    wait(pg, "() => LivePlayer.debug.pending === 0", timeout=3000)
    wait(pg, f"() => LivePlayer.seen('{b}') && !LivePlayer.debug.playing", timeout=8000)
    assert f"{b}.wav" in order and pg.evaluate("() => LivePlayer.debug.clipsMissed") == 0
    tc = time.time()
    c = f"p25:westchester:2222:{int(tc * 1000)}"
    p25_stream(site, c, 2222, tc, 1.0)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{c}'", timeout=5000)   # nothing held: the next is live
    assert not pg.errors, pg.errors


def test_a_clip_that_never_comes_lets_go_of_its_place_counted_and_the_next_stream_plays_live(browser, site):  # noqa: F811
    air = Air()
    pg = overlap_console(browser, site, air, "window.SIZEUP_LIVE_HELD_MAX_S = 2;")
    s0 = time.time()
    a = f"p25:westchester:2222:{int(s0 * 1000)}"
    p25_stream(site, a, 2222, s0, 1.5)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{a}'")
    tb = time.time()
    b = f"HPNTower-{int(tb * 1000)}"
    site.station.key_up(b, "HPN Tower", 1.0, kind="airband", start=tb, end={                 # its clip never posted
        "outcome": "clip", "clips": [{"id": b, "offset_s": 0.0, "dur_s": 1.0}]})
    wait(pg, "() => LivePlayer.debug.pending === 1")
    p25_stream(site, a, 2222, s0, 0, end={"outcome": "clip", "clips": [{"id": a, "offset_s": 0.0, "dur_s": 1.5}]})
    site.station.join()
    wait(pg, "() => LivePlayer.debug.pending === 0 && LivePlayer.debug.clipsMissed === 1", timeout=10000)
    tc = time.time()
    c = f"p25:westchester:2222:{int(tc * 1000)}"
    p25_stream(site, c, 2222, tc, 1.0)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{c}'", timeout=5000)
    assert not pg.errors, pg.errors


@pytest.mark.parametrize("how", ["dropped", "gone"])
def test_a_stream_whose_get_stalls_mid_way_ends_here_and_the_player_moves_on(browser, site, how):  # noqa: F811
    """Production 2026-12-02 ~23:38Z: a page's stream joined 6 s late, its GET stalled part way (the connection went
    quiet), then the stream ended (dropped; or it was gone, a handover): the player sat on "Live · 0:11" for good. Now
    it moves on within a few seconds of the end, and a clip that comes later for that transmission plays from where
    live stopped."""
    from tests.live_fake_station import chunk, stream
    air = Air()
    pg = open_console(browser, site, air)
    armed_and_wanting(pg, site)
    t0 = time.time() - 6.0                                         # on air 6 s before this player joins
    sid = f"FG1-{int(t0 * 1000)}"
    released = threading.Event()
    orig = site.relay.listen

    def stalling(s, from_seq=0, wait=True, stop=lambda: False, max_s=60.0, **kw):
        n = 0
        for blob in orig(s, from_seq, wait, stop, max_s, **kw):
            for line in blob.splitlines(keepends=True):
                if s == sid and n >= 12:                           # the header and 11 chunks (2.75 s), then quiet
                    released.wait(30)
                    return
                n += 1
                yield line
    site.relay.listen = stalling
    site.relay.ingest({"v": 1, "station": "", "streams": [stream(sid, "FG1", t0, [chunk(k, t0 + k * 0.25) for k in range(40)])]})
    try:
        wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}' && LivePlayer.debug.t > 1.0")
        pg.wait_for_timeout(2500)                                  # played out what came; the GET stays open, quiet
        assert pg.evaluate("() => LivePlayer.debug.playing") == f"live:{sid}"
        if how == "dropped":
            site.relay.ingest({"v": 1, "station": "", "streams": [stream(sid, "FG1", t0, [], end={"outcome": "dropped",
                                                                                               "clips": []})]})
        else:
            site.relay._forget(sid)
            site.relay.on_change()
        ended_at = time.time()
        wait(pg, f"() => LivePlayer.debug.playing !== 'live:{sid}'", timeout=8000)
        assert time.time() - ended_at < 6.0
        air.heard(sid, "fm:FG1", "fire", True, 10, "FG1", start=t0)   # a clip of it after all
        push(pg)
        wait(pg, f"() => LivePlayer.debug.playing === '{sid}' && LivePlayer.debug.t > 0.2", timeout=8000)
        t = pg.evaluate("() => LivePlayer.debug.t")
        assert 1.5 < t < 9.0, t                                     # from where live stopped (about 2.75 s)
        # #1051's question, answered in the logs: gone from the push, it was ended by the end watch (counted); dropped,
        # by its end (no watchdog)
        q = qos_sum(pg, site, 1)
        gu = {k: sum(w[k] for w in site.relay.stats.window(300).values()) for k in ("q_gaveup", "q_gu_gone", "q_gu_end")}
        assert q["q_streams"] == 1 and gu == ({"q_gaveup": 1, "q_gu_gone": 1, "q_gu_end": 0} if how == "gone"
                                               else {"q_gaveup": 0, "q_gu_gone": 0, "q_gu_end": 0}), gu
        assert not pg.errors, pg.errors
    finally:
        released.set()
        site.relay.listen = orig


def test_a_get_that_goes_quiet_mid_stream_is_given_up_and_counted(browser, site):  # noqa: F811
    """A stream's GET brings 2.75 s, then nothing, and no end comes: GIVEUP_MS (2 s here) after it ran dry the player
    ends it (lost), and its qos says so: the hub's line shows gaveup=1(get=1)."""
    from tests.live_fake_station import chunk, stream
    air = Air()
    pg = _console_without(browser, site, air, "window.SIZEUP_LIVE_GIVEUP_MS = 2000;")
    armed_and_wanting(pg, site)
    t0 = time.time()
    sid = f"FG1-{int(t0 * 1000)}"
    released = threading.Event()
    orig = site.relay.listen

    def stalling(s, from_seq=0, wait=True, stop=lambda: False, max_s=60.0, **kw):
        n = 0
        for blob in orig(s, from_seq, wait, stop, max_s, **kw):
            for line in blob.splitlines(keepends=True):
                if s == sid and n >= 12:
                    released.wait(30)
                    return
                n += 1
                yield line
    site.relay.listen = stalling
    site.relay.ingest({"v": 1, "station": "", "streams": [stream(sid, "FG1", t0, [chunk(k, t0 + k * 0.25) for k in range(40)])]})
    try:
        wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
        wait(pg, f"() => LivePlayer.debug.playing !== 'live:{sid}'", timeout=30000)
        q = qos_sum(pg, site, 1)
        gu = {k: sum(w[k] for w in site.relay.stats.window(300).values()) for k in ("q_gaveup", "q_gu_get")}
        assert q["q_streams"] == 1 and gu == {"q_gaveup": 1, "q_gu_get": 1}, gu
        assert "gaveup=1(get=1)" in (site.relay.live_line(300) or "")
        assert not pg.errors, pg.errors
    finally:
        released.set()
        site.relay.listen = orig


def test_a_get_that_never_brings_a_chunk_is_given_up_and_the_clip_plays_whole(browser, site):  # noqa: F811
    air = Air()
    pg = _console_without(browser, site, air, "window.SIZEUP_LIVE_GIVEUP_MS = 2000;")
    armed_and_wanting(pg, site)
    held = []
    pg.route(lambda url: "/api/live/" in url and "/want" not in url, lambda route: held.append(route))   # never answered
    s0 = time.time()
    sid = f"FG1-{int(s0 * 1000)}"
    fg1_stream(site, sid, s0, 6.0, clip=sid)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    wait(pg, f"() => LivePlayer.debug.playing !== 'live:{sid}'", timeout=6000)
    site.station.join()
    air.heard(sid, "fm:FG1", "fire", True, 6, "FG1", start=s0)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === '{sid}' && LivePlayer.debug.t > 0.2", timeout=8000)
    assert pg.evaluate("() => LivePlayer.debug.t") < 1.0           # nothing was heard: whole
    for r in held:
        try:
            r.abort()
        except Exception:  # noqa: BLE001 - the page already let go of it
            pass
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
    window.__ctx = this.context;
    window.__sched.push({ when: when || 0, off: off || 0, now: this.context.currentTime, state: this.context.state, n: this.buffer.length, rate: this.buffer.sampleRate,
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
    # (every chunk and the end at once: what the player makes of them, never how a loaded runner paced them, #1106)
    from tests.live_fake_station import chunk as mk, stream as st
    t = time.time()
    sid = f"FG1-{int(t * 1000)}"
    site.relay.ingest({"v": 1, "station": "st-test", "streams": [st(sid, "FG1", t, [mk(k, t + 0.25 * k, codec="pcm16_8k")
                                                                                     for k in range(8)])]})
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}' && LivePlayer.debug.live")
    site.relay.ingest({"v": 1, "station": "st-test", "streams": [st(sid, "FG1", t, [], end={
        "outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 2.0}]})]})
    wait(pg, "() => !LivePlayer.debug.playing", timeout=30000)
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


def test_the_lead_starts_at_the_kinds_seed_a_late_chunk_costs_its_lateness_and_the_source_keeps_the_grown_lead(browser, site, monkeypatch):  # noqa: F811
    """A new FM source: its first sample 0.4 s (the seed) after its first chunk; ran dry (the uplink stalled), the next one
    plays REANCHOR_S (0.1 s) after it comes, not a whole lead after it (a second underrun in the stream, as a loaded
    machine may make one: at the lead grown a step, 0.5 s). The source's lead grows (a step at least, past what it
    measured, at most 0.8 s), and its next stream starts there; both go to the hub in the qos, the silence too."""
    air = Air()
    pg = dry_console(browser, site, air, monkeypatch)
    sched = fg1_key_up(pg, site, dry_before=(4,))                 # the uplink stalls before chunk 4: ran dry
    ctx = sched[0]["ctx"]
    assert sched[0]["when"] - sched[0]["now"] == pytest.approx(0.4, abs=0.03)
    jumps = [(a, b) for a, b in zip(sched, sched[1:]) if b["when"] - (a["when"] + a["n"] / ctx) > 0.01]
    assert len(jumps) >= 1, (fg1_key_up.waited, [(round(x["when"], 3), round(x["now"], 3), x["n"]) for x in sched])
    reanchor(jumps)
    # grown a step at least, past the stall it measured, at most the cap
    grown = pg.evaluate("() => JSON.parse(localStorage.getItem('sizeup.cad.listen.lead'))")["fm:FG1"]["lead"]
    assert 0.5 - 1e-9 <= grown <= 0.8 + 1e-9, grown
    gap = sum(b["when"] - (a["when"] + a["n"] / ctx) for a, b in jumps)      # the silence it put in, as scheduled
    sched2 = fg1_key_up(pg, site)                        # the source's next stream: at its grown lead
    assert sched2[0]["when"] - sched2[0]["now"] == pytest.approx(grown, abs=0.03)
    # (a loaded runner may starve this one too: its underruns are what its schedule shows, judged as the first's)
    jumps2 = [(a, b) for a, b in zip(sched2, sched2[1:]) if b["when"] - (a["when"] + a["n"] / ctx) > 0.01]
    reanchor(jumps2)
    gap += sum(b["when"] - (a["when"] + a["n"] / ctx) for a, b in jumps2)
    t = qos_sum(pg, site, 2)
    assert t["q_streams"] == 2 and t["q_underruns"] == len(jumps) + len(jumps2), t
    assert t["q_lead0_ms"] == pytest.approx(400 + grown * 1000, abs=2), t
    assert t["q_gap_ms"] == pytest.approx(gap * 1000, abs=30) and gap > 0.1, (t, gap)
    assert not pg.errors, pg.errors


def reanchor(jumps):
    """Each underrun's re-anchor, as scheduled (the buffer's `when` against the context's time at its start(): no wall
    clock in it): the first 0.1 s on (REANCHOR_S), the k-th at the lead grown k-1 steps (0.4 + 0.1 (k-1), at most 0.8)."""
    for k, (_, b) in enumerate(jumps):
        want = 0.1 if k == 0 else min(0.8, 0.4 + 0.1 * k)
        assert b["when"] - b["now"] == pytest.approx(want, abs=0.03), (k, b)


DRY = """() => { const s = window.__sched.filter((b) => b.n > 100), l = s[s.length - 1];
                  return !!l && window.__ctx.currentTime > l.when + l.n / l.ctx + 0.05; }"""


def fg1_key_up(pg, site, n=10, first_late_s=0.0, dry_before=()):
    """One FM transmission of n pcm16 chunks posted to the relay at 250 ms a chunk (chunk 0 first_late_s late);
    dry_before: the uplink stalls before each of these chunks until the player has played out all it had (judged on the
    AudioContext's own clock, so a loaded machine's slow audio clock never hides the underrun), then goes on. -> the
    player's scheduled buffers (SPY) once it has played it."""
    from tests.live_fake_station import chunk as mk, stream as st
    t = time.time()
    sid = f"FG1-{int(t * 1000)}"
    want_dry, dry = threading.Event(), threading.Event()

    def run():
        shift = 0.0                                      # (the stalls so far)
        for k in range(n):
            if k in dry_before:
                dry.clear()
                want_dry.set()
                fg1_key_up.waited = (dry.wait(120), round(time.time() - t, 2))
                want_dry.clear()
                shift = max(shift, time.time() - (t + 0.25 * (k + 1)))
            time.sleep(max(0.0, t + 0.25 * (k + 1) + shift + (first_late_s if k == 0 else 0.0) - time.time()))
            site.relay.ingest({"v": 1, "station": "st-test", "streams": [st(sid, "FG1", t, [mk(k, t + 0.25 * k, codec="pcm16_8k")])]})
        site.relay.ingest({"v": 1, "station": "st-test", "streams": [st(sid, "FG1", t, [], end={
            "outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": n * 0.25}]})]})
    th = threading.Thread(target=run, daemon=True)
    th.start()
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'", timeout=15000)
    while th.is_alive():
        if want_dry.is_set() and not dry.is_set() and pg.evaluate(DRY):
            dry.set()
        pg.wait_for_timeout(50)
    wait(pg, "() => !LivePlayer.debug.playing", timeout=120000)
    return [s for s in pg.evaluate("() => window.__sched.splice(0)") if s["n"] > 100]


def dry_console(browser, site, air, monkeypatch):  # noqa: F811
    """The console for the stalled-uplink tests: a loaded machine's headless audio clock may run at a tenth of real
    time, so the player's "ran dry" (judged on it) can come long after the wall clock's give-ups: the player's GET
    (GIVEUP_MS) and the hub's idle end (IDLE_LOST_S) wait long enough here."""
    from sizeup.cloud import liveaudio
    monkeypatch.setattr(liveaudio, "IDLE_LOST_S", 300.0)
    pg = _console_without(browser, site, air, "window.SIZEUP_LIVE_GIVEUP_MS = 300000;")
    pg.evaluate(SPY)
    armed_and_wanting(pg, site)
    return pg


def qos_sum(pg, site, n):
    """The relay's qos counts, every station, once n streams' reports came (the page's routes run only while
    Playwright is called: wait in it)."""
    for _ in range(40):
        if sum(w["q_streams"] for w in site.relay.stats.window(300).values()) >= n:
            break
        pg.wait_for_timeout(200)
    return {k: sum(w[k] for w in site.relay.stats.window(300).values())
            for k in ("q_streams", "q_underruns", "q_gap_ms", "q_lead0_ms", "q_spread_ms", "q_bad")}


def test_a_second_underrun_in_a_stream_plays_again_at_the_grown_lead_not_01_s(browser, site, monkeypatch):  # noqa: F811
    """After the first underrun only REANCHOR_S (0.1 s) is left for the rest of the stream; a second one builds again at
    the lead grown a step (0.4 + 0.1 s), so a third is less likely."""
    air = Air()
    pg = dry_console(browser, site, air, monkeypatch)
    sched = fg1_key_up(pg, site, n=12, dry_before=(3, 7))              # two stalls, each till it ran dry
    ctx = sched[0]["ctx"]
    jumps = [(a, b) for a, b in zip(sched, sched[1:]) if b["when"] - (a["when"] + a["n"] / ctx) > 0.01]
    assert len(jumps) >= 2, jumps                        # (a loaded machine may add more: each judged by its rank)
    reanchor(jumps)
    assert not pg.errors, pg.errors


ARRIVALS = """() => { window.__arr = []; const jp = JSON.parse;
  JSON.parse = function (t) { const m = jp.apply(this, arguments);
    if (m && m.codec && m.seq !== undefined) window.__arr.push([Date.now() / 1000, +m.t0]); return m; }; }"""


def spread_of(lags):
    """ListenCore.spreadOf, again: the reference for what the page saw."""
    if not lags:
        return 0.0
    k = 0
    while k + 1 < len(lags) and lags[k + 1][0] - lags[0][0] < 0.05:
        k += 1
    rel = [a - o for a, o in lags[k:]]
    return max(0.0, max(rel) - min(rel))


def test_the_spread_reported_is_the_one_the_chunks_arrival_made(browser, site):  # noqa: F811
    """The qos's spread is the spread of the chunks' lateness as this page saw them arrive (ListenCore.spreadOf, its own
    test in test_live_player.py: the most on-time chunk the baseline, never chunk 0): judged on the arrivals recorded in
    the page, whatever a loaded runner did to them (chunk 0 is sent 0.15 s late)."""
    air = Air()
    pg = open_console(browser, site, air)
    pg.evaluate(SPY)
    pg.evaluate(ARRIVALS)
    armed_and_wanting(pg, site)
    fg1_key_up(pg, site, first_late_s=0.15)
    t = qos_sum(pg, site, 1)
    arr = pg.evaluate("() => window.__arr")
    assert len(arr) == 10, arr
    want = spread_of(arr)
    assert t["q_spread_ms"] == pytest.approx(want * 1000, abs=3), (t, arr)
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
    """The resampler's last 3 ms go out with the stream's end; an end that comes after the audio played out (judged on
    the AudioContext's own clock) drops them: no underrun in the qos, the source's lead as it was (a steady stream:
    one shrink step at most). The chunks all come at once, so no runner's load can starve it before its end."""
    from tests.live_fake_station import chunk as mk, stream as st
    air = Air()
    pg = open_console(browser, site, air)
    pg.evaluate(SPY)
    armed_and_wanting(pg, site)
    t = time.time()
    sid = f"FG1-{int(t * 1000)}"
    site.relay.ingest({"v": 1, "station": "st-test", "streams": [st(sid, "FG1", t, [mk(k, t + 0.25 * k, codec="pcm16_8k")
                                                                                     for k in range(10)])]})
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    wait(pg, DRY, timeout=60000)                              # played out, on its own clock
    pg.wait_for_timeout(500)
    site.relay.ingest({"v": 1, "station": "st-test", "streams": [st(sid, "FG1", t, [], end={
        "outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 2.5}]})]})
    wait(pg, "() => !LivePlayer.debug.playing", timeout=15000)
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


def test_a_closed_stream_whose_get_starts_after_its_lost_end_is_not_replayed(browser, site):  # noqa: F811
    """#1045 review R1: the player's GET reaches the hub only after the stream closed and then ended lost: it hears it
    whole, then closed (never a gap), so its clip is heard and never fetched (no 0.5 s replay)."""
    air = Air()
    fetched, held = [], []
    pg = police_console(browser, site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    pg.route(lambda url: "/api/live/" in url and "/want" not in url, lambda route: held.append(route))
    s0 = time.time()
    sid = f"c{int(s0)}-t1"
    closed_pd(site, sid, s0)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    assert until(lambda: held, timeout=5)
    closed_pd(site, sid, s0, end={"outcome": "lost", "clips": []})      # its end, before the GET reaches the hub
    held[0].continue_()
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)
    air.heard(sid, "p25:westchester:2222", "police", False, 1.5, "PD Main", talkgroup=2222, start=s0)
    push(pg)
    wait(pg, f"() => LivePlayer.seen('{sid}') && LivePlayer.debug.waits === 0", timeout=8000)
    pg.wait_for_timeout(800)
    assert not fetched and not pg.evaluate("() => LivePlayer.debug.playing"), fetched
    assert not pg.errors, pg.errors


def test_a_closed_stream_joined_mid_transmission_that_ends_lost_plays_its_clip_whole_once(browser, site):  # noqa: F811
    """#1045 review R2: the stream's first sample is 2 s after its start (joined mid-transmission): played to its close,
    then lost. Its opening was never heard here, so its clip plays whole, once."""
    from tests.live_fake_station import chunk
    air = Air()
    fetched = []
    pg = police_console(browser, site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    s0 = time.time() - 2.0
    sid = f"c{int(s0)}-t1"
    base = {"sid": sid, "kind": "p25", "key": "p25:westchester:2222", "source": "PD Main", "system": "westchester",
            "channel": "PD Main", "talkgroup": 2222, "start": s0, "provisional": False}
    site.relay.ingest({"v": 1, "station": "", "streams": [dict(base, closed=True,
                                                               chunks=[chunk(k, s0 + 2.0 + k * 0.25) for k in range(6)])]})
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)
    air.heard(sid, "p25:westchester:2222", "police", False, 3.5, "PD Main", talkgroup=2222, start=s0)
    push(pg)
    wait(pg, "() => LivePlayer.debug.waits === 1")
    site.relay.ingest({"v": 1, "station": "", "streams": [dict(base, chunks=[], end={"outcome": "lost", "clips": []})]})
    push(pg)
    # whole, from its start: the first position seen (from where live stopped would be about 3 s into it; a loaded
    # runner's late look may see up to a second or so of it played)
    t = pg.wait_for_function(f"() => LivePlayer.debug.playing === '{sid}' && LivePlayer.debug.t > 0.05 && LivePlayer.debug.t",
                             timeout=8000).json_value()
    assert t < 2.0, t
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)
    pg.wait_for_timeout(500)
    assert len([u for u in fetched if sid in u]) == 1, fetched
    assert not pg.errors, pg.errors


# -- an idle console never keeps the audio engine running (the admin's Mac, 2026-12-03: coreaudiod at ~216 % CPU) --------
CTXS = """(() => { const O = window.AudioContext; if (!O) return; window.__ctxs = [];
  window.AudioContext = class extends O { constructor(...a) { super(...a);
    if (String(new Error().stack).includes("live-player.js")) window.__ctxs.push(this); } }; })();"""
# WebKit's suspend on the live player's context: its state reads "running" until suspend() settles
# (window.__suspendMs on; -1: it settles at the first sound scheduled while it is pending, so a stream that never asked
# for a resume is frozen under it, whatever the runner's timing); a resume meanwhile undoes it.
# window.__realSuspends: suspends that landed
WEBKIT = """(() => { window.__suspendMs = 0; window.__suspends = 0; window.__realSuspends = [];
  const O = window.AudioContext;
  window.AudioContext = class extends O {
    suspend() {
      if (!window.__ctxs.includes(this)) return super.suspend();
      window.__suspends++;
      const real = () => { window.__realSuspends.push(performance.now()); return super.suspend(); };
      if (!window.__suspendMs) return real();
      return new Promise((ok) => { this._pendOk = ok;
        this._land = () => { this._pend = 0; this._pendOk = null; this._land = null; real().then(ok); };
        this._pend = window.__suspendMs > 0 ? setTimeout(() => this._land(), window.__suspendMs) : -1; });
    }
    resume() {
      if (this._pend) { clearTimeout(this._pend); this._pend = 0; this._land = null; const ok = this._pendOk; this._pendOk = null; ok(); return Promise.resolve(); }
      return super.resume();
    }
  };
  const st = AudioBufferSourceNode.prototype.start;
  AudioBufferSourceNode.prototype.start = function () {
    const c = this.context;
    if (c._pend === -1 && c._land) c._land();                // (__suspendMs -1: it lands under the first sound)
    return st.apply(this, arguments);
  }; })();"""


def test_an_idle_player_suspends_its_context_and_a_stream_resumes_it_without_an_underrun(browser, site):  # noqa: F811
    """Listen on, nothing live: the AudioContext is suspended within a few seconds (CTX_IDLE_MS), the want heartbeat
    goes on (a suspended context still counts). A stream resumes it before scheduling: its first sample its lead after
    it (not eaten by the resume), no underrun; played out, the context is suspended again."""
    air = Air()
    pg = _console_without(browser, site, air, CTXS)
    pg.evaluate(SPY)
    armed_and_wanting(pg, site)
    wait(pg, "() => window.__ctxs.length === 1 && window.__ctxs[0].state === 'suspended'", timeout=6000)
    assert until(lambda: "fm:FG1" in site.wanted(), timeout=3)          # still asked for
    sched = fg1_key_up(pg, site)
    assert sched, sched
    ctx = sched[0]["ctx"]
    assert sched[0]["state"] == "running"                     # resumed before its first sample was scheduled
    assert sched[0]["when"] - sched[0]["now"] == pytest.approx(0.4, abs=0.03)
    # no underrun the resume made: back to back, or (a loaded runner's uplink thread posting a chunk past the 0.4 s
    # lead, main 2026-12-04) the player's own re-anchor after that late chunk, never a gap of any other size
    gaps = [(a, b) for a, b in zip(sched, sched[1:]) if abs(b["when"] - (a["when"] + a["n"] / ctx)) >= 0.5 / ctx]
    reanchor(gaps)
    assert sum(s["n"] for s in sched) == pytest.approx(10 * 0.25 * ctx, abs=64)
    wait(pg, "() => window.__ctxs[0].state === 'suspended'", timeout=6000)
    assert pg.evaluate("() => window.__ctxs.length") == 1
    assert not pg.errors, pg.errors



def test_a_stream_while_a_suspend_is_still_in_flight_is_heard_live_never_frozen(browser, site):  # noqa: F811
    """WebKit says "running" until suspend() settles: a stream that attaches in that window still asks for a resume
    (which undoes the suspend), so the context is never suspended under it and the stream is heard live to its end."""
    air = Air()
    pg = _console_without(browser, site, air, CTXS + WEBKIT)
    pg.evaluate(SPY)
    # in flight until the stream's first sound (it lands then unless the stream's resume undid it): event-driven,
    # never a race between a loaded runner and a timer (#1134's run: 'suspended' vs 'running')
    pg.evaluate("() => { window.__suspendMs = -1; }")
    armed_and_wanting(pg, site)
    wait(pg, "() => window.__suspends >= 1", timeout=8000)    # idle: a suspend in flight, the state still "running"
    assert pg.evaluate("() => window.__ctxs[0].state") == "running"
    t = pg.evaluate("() => performance.now()")
    sched = fg1_key_up(pg, site)
    ctx = sched[0]["ctx"]
    assert sum(s["n"] for s in sched) == pytest.approx(10 * 0.25 * ctx, abs=64)          # all of it, heard live
    done = pg.evaluate("() => performance.now()")
    assert not [x for x in pg.evaluate("() => window.__realSuspends") if t < x < done]   # never frozen under it
    assert not pg.errors, pg.errors


def test_a_reload_mid_stream_still_reports_how_it_played(browser, site):  # noqa: F811
    """A tab reloaded (or closed) while a stream plays: its qos goes with the pagehide's want (the stream ended there), so
    the hub still counts how it played (a live page cut by a manual reload once left no qos at all)."""
    from tests.live_fake_station import chunk as mk, stream as st
    air = Air()
    pg = open_console(browser, site, air)
    armed_and_wanting(pg, site)
    t = time.time()
    sid = f"FG1-{int(t * 1000)}"
    site.relay.ingest({"v": 1, "station": "st-test", "streams": [st(sid, "FG1", t, [mk(k, t + 0.25 * k, codec="pcm16_8k")
                                                                                     for k in range(40)])]})
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}' && LivePlayer.debug.t > 0.5")
    assert sum(w["q_streams"] for w in site.relay.stats.window(300).values()) == 0     # still playing: nothing sent yet
    pg.reload()
    assert until(lambda: sum(w["q_streams"] for w in site.relay.stats.window(300).values()) == 1, timeout=5)
    assert not pg.errors, pg.errors


def test_a_dropped_stream_then_a_new_one_after_the_idle_suspend_is_heard_live(browser, site):  # noqa: F811
    """A stream dropped while it plays (a receiver restart on a squelch save: outcome dropped) frees the player; the
    context is suspended once idle (CTX_IDLE_MS), and the next stream on the channel resumes it and is heard live from
    its lead, no underrun, the player playing it (not stuck on the dropped one)."""
    from tests.live_fake_station import chunk, stream
    air = Air()
    pg = _console_without(browser, site, air, CTXS)
    pg.evaluate(SPY)
    armed_and_wanting(pg, site)
    t0 = time.time()
    sid = f"FG1-{int(t0 * 1000)}"
    site.relay.ingest({"v": 1, "station": "", "streams": [stream(sid, "FG1", t0, [chunk(k, t0 - 0.2 + k * 0.25) for k in range(8)])]})
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}' && LivePlayer.debug.firstAudible['{sid}'] > 0")
    site.relay.ingest({"v": 1, "station": "", "streams": [stream(sid, "FG1", t0, [], end={"outcome": "dropped", "clips": []})]})
    wait(pg, "() => !LivePlayer.debug.playing && LivePlayer.debug.priority === 0 && LivePlayer.debug.normal === 0", timeout=6000)
    wait(pg, "() => window.__ctxs.length === 1 && window.__ctxs[0].state === 'suspended'", timeout=6000)
    pg.evaluate("() => { window.__sched = []; }")
    sched = fg1_key_up(pg, site)
    assert sched, sched
    assert sched[0]["state"] == "running"                       # resumed before its first sample
    ctx = sched[0]["ctx"]
    assert all(abs(b["when"] - (a["when"] + a["n"] / ctx)) < 0.5 / ctx for a, b in zip(sched, sched[1:]))   # no underrun
    assert sum(s["n"] for s in sched) == pytest.approx(10 * 0.25 * ctx, abs=64)       # all of it, heard
    assert not pg.errors, pg.errors


@pytest.mark.parametrize("came", ["before_tap", "after_tap"])
def test_a_stream_a_reload_cut_plays_its_clip_once_after_the_tap_from_where_live_stopped(browser, site, came):  # noqa: F811
    """2026-12-03: a page cut partway by a reload (the browser's, or a new build's, #1042). The reloaded page waits
    for one click (Tap for sound, pulsing) and then took only what was new: the clip of the cut stream, older than
    NEW_SLACK_S by then, never played. Now the tab carries what it owed over the reload: once armed, the clip plays from
    where live stopped, whether it was logged before the click (prime) or after (a push), never as too old, and once."""
    from tests.live_fake_station import chunk, stream
    air = Air()
    pg = open_console(browser, site, air)
    armed_and_wanting(pg, site)
    t0 = time.time()
    sid = f"FG1-{int(t0 * 1000)}"
    site.relay.ingest({"v": 1, "station": "", "streams": [stream(sid, "FG1", t0, [chunk(k, t0 - 0.2 + k * 0.25) for k in range(24)])]})
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}' && LivePlayer.debug.t > 1.2")
    pg.reload()
    pg.wait_for_function("typeof cad !== 'undefined' && cad.state && window.LivePlayer")
    assert pg.evaluate("() => LivePlayer.on && !LivePlayer.armed && LivePlayer.owed === 1")
    tap = pg.evaluate("() => { const b = document.getElementById('lp-on'); "
                      "return [b.classList.contains('blocked'), getComputedStyle(b).animationName, b.textContent.trim()]; }")
    assert tap == [True, "lptap", "Tap for sound"]
    # the transmission ends, its clip is logged; the click comes more than NEW_SLACK_S after it began
    site.relay.ingest({"v": 1, "station": "", "streams": [stream(sid, "FG1", t0, [], end={
        "outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 6.0}]})]})
    row = air.heard(sid, "fm:FG1", "fire", True, 6, "FG1", start=t0)
    if came == "before_tap":                                      # on the newest page when Listen gets its click
        air.pending.remove(row)
        air.rows.append(row)
    pg.wait_for_timeout(max(0.0, t0 + 11.5 - time.time()) * 1000)
    listen_on(pg)
    if came == "after_tap":
        push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === '{sid}' && LivePlayer.debug.t > 0", timeout=8000)
    first = pg.evaluate("() => LivePlayer.debug.t")
    assert 0.6 < first < 4.0, first                               # from where live stopped (1.2 s and more), not 0
    assert pg.evaluate("() => LivePlayer.owed") == 0
    wait(pg, "() => !LivePlayer.debug.playing", timeout=12000)
    push(pg)
    pg.wait_for_timeout(500)
    assert not pg.evaluate("() => LivePlayer.debug.playing")     # once
    pg.reload()                                                   # nothing owed now: nothing carried
    pg.wait_for_function("typeof cad !== 'undefined' && cad.state && window.LivePlayer")
    assert pg.evaluate("() => LivePlayer.owed") == 0
    assert not pg.errors, pg.errors


def test_a_reload_with_nothing_owed_carries_nothing_and_listen_off_forgets_it(browser, site):  # noqa: F811
    air = Air()
    pg = open_console(browser, site, air)
    armed_and_wanting(pg, site)
    pg.reload()
    pg.wait_for_function("typeof cad !== 'undefined' && cad.state && window.LivePlayer")
    assert pg.evaluate("() => [LivePlayer.on, LivePlayer.armed, LivePlayer.owed, sessionStorage.getItem('sizeup.cad.listen.carry')]") \
        == [True, False, 0, None]
    assert not pg.errors, pg.errors


def test_the_new_builds_reload_waits_while_a_stream_this_tab_hears_is_on_the_air(browser, site):  # noqa: F811
    """#1042's safe moment: not while a stream on a channel this tab hears is on the air (taken live here or not: its
    clip is owed), nor while one waits for its clip; one on a channel it doesn't hear, or ended, doesn't hold it."""
    air = Air()
    pg = open_console(browser, site, air)
    armed_and_wanting(pg, site)
    got = pg.evaluate("""() => {
      const was = cad.state, now = Date.now() / 1000;
      const on = (s) => { cad.state = Object.assign({}, was, { live_audio: { on: true, streams: [s] } });
                          const r = [LivePlayer.busy(), StaleTab.safe()]; cad.state = was; return r; };
      const fg1 = { sid: "FG1-x", source: "fm:FG1", channel: "FG1", kind: "fm", service: "fire", system: "analog", ours: 1, start: now };
      const pd = { sid: "PD-x", source: "p25:westchester:2222", talkgroup: 2222, system: "westchester", service: "police", ours: 0, start: now };
      return [LivePlayer.busy(), on(fg1), on(pd), on({ ...fg1, ended: { outcome: "clip", clips: [] } })];
    }""")
    assert got[0] is False
    assert got[1] == [True, False]
    assert got[2][0] is False
    assert got[3][0] is False
    assert not pg.errors, pg.errors


def _cut_by_a_reload(pg, site, seconds=6.0):
    """FG1 on the air (its chunks posted now, no end yet), played here partway, then the tab reloaded -> (sid, t0)."""
    from tests.live_fake_station import chunk, stream
    t0 = time.time()
    sid = f"FG1-{int(t0 * 1000)}"
    site.relay.ingest({"v": 1, "station": "", "streams": [stream(sid, "FG1", t0, [chunk(k, t0 - 0.2 + k * 0.25)
                                                                                for k in range(int(seconds / 0.25))])]})
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}' && LivePlayer.debug.t > 1.2")
    reload(pg)
    return sid, t0


def reload(pg):
    pg.reload()
    pg.wait_for_function("typeof cad !== 'undefined' && cad.state && window.LivePlayer")


def test_what_a_reload_cut_is_owed_for_carry_ms_from_the_first_reload_not_the_last(browser, site):  # noqa: F811
    """Review of #1127: a tab left on Tap for sound across reloads keeps each item's first time; CARRY_MS after it, the
    item is let go (shortened here: 15 s; reloads at 0 and 3 s, the click 15.5 s on: a loaded runner's slow reloads
    once ate a 6 s one before the second check)."""
    air = Air()
    pg = _console_without(browser, site, air, "window.SIZEUP_LISTEN_CARRY_MS = 15000;")
    armed_and_wanting(pg, site)
    sid, _ = _cut_by_a_reload(pg, site)
    first = time.time()
    assert pg.evaluate("() => LivePlayer.owed") == 1
    pg.wait_for_timeout(3000)
    reload(pg)
    assert pg.evaluate("() => [LivePlayer.armed, LivePlayer.owed]") == [False, 1]       # carried again, its time kept
    pg.wait_for_timeout(max(0.0, first + 15.5 - time.time()) * 1000)
    assert pg.evaluate("() => LivePlayer.owed") == 0
    listen_on(pg)
    assert pg.evaluate("() => LivePlayer.carry") is None
    assert not pg.errors, pg.errors


def test_an_owed_clip_pushed_off_the_newest_page_by_busy_traffic_still_plays(browser, site):  # noqa: F811
    """Review of #1127: prime reads only the newest 20 rows; 30 others logged after the owed clip and before the click
    push it off. The owed clip is asked for where it is (its source, around its start) and plays."""
    air = Air()
    pg = open_console(browser, site, air)
    armed_and_wanting(pg, site)
    sid, t0 = _cut_by_a_reload(pg, site)
    site.relay.ingest({"v": 1, "station": "", "streams": [{"sid": sid, "kind": "fm", "key": "fm:FG1", "source": "fm:FG1",
                       "system": "fm", "channel": "FG1", "start": t0, "chunks": [],
                       "end": {"outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 6.0}]}}]})
    row = air.heard(sid, "fm:FG1", "fire", True, 6, "FG1", start=t0)
    air.pending.remove(row)
    air.rows.append(row)
    for k in range(30):                                            # busy traffic after it, on another channel
        other = air.heard(f"o{k}", "p25:westchester:1111", "fire", True, 1, "Fire Dispatch", talkgroup=1111, start=t0 + 1 + k * 0.1)
        air.pending.remove(other)
        air.rows.append(other)
    listen_on(pg)
    wait(pg, f"() => LivePlayer.debug.playing === '{sid}'", timeout=8000)
    assert pg.evaluate("() => LivePlayer.owed") == 0
    assert not pg.errors, pg.errors


def test_a_clip_only_stream_whose_clip_came_is_not_carried_as_well(browser, site):  # noqa: F811
    """Review of #1127: B keys up while A plays (clip only); B's clip comes and waits in the queue; the tab reloads.
    Carried: A (cut partway) and B's clip, never B's stream too (its clip would play twice)."""
    air = Air()
    pg = overlap_console(browser, site, air)
    s0 = time.time()
    a = f"p25:westchester:2222:{int(s0 * 1000)}"
    p25_stream(site, a, 2222, s0, 8.0)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{a}'")
    tb = time.time()
    b = f"HPNTower-{int(tb * 1000)}"
    site.station.key_up(b, "HPN Tower", 1.0, kind="airband", start=tb)           # its end not here yet
    wait(pg, "() => LivePlayer.debug.pending === 1")
    assert pg.evaluate("() => LivePlayer.busy()")
    site.station.join()
    air.heard(b, "air:HPN Tower", "air", False, 1, "HPN Tower", system="airband", mhz=118.575, start=tb)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.pending === 0 && LivePlayer.debug.playing === 'live:{a}' && LivePlayer.debug.normal === 1")
    reload(pg)
    assert pg.evaluate("() => LivePlayer.carry") == {"streams": [{"sid": a, "whole": False}], "clips": [b]}
    assert not pg.errors, pg.errors


def test_a_closed_stream_heard_whole_before_a_reload_never_plays_its_clip(browser, site):  # noqa: F811
    """Review of #1127: a closed stream played to its end here, its end not come when the tab reloads: carried as heard
    whole; its clip, when it comes, is not played (not even its last half second), nor its stream again."""
    air = Air()
    fetched = []
    pg = police_console(browser, site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    s0 = time.time()
    sid = f"c{int(s0)}-t1"
    closed_pd(site, sid, s0)
    try:
        wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    except Exception:                    # (main went red on this, not reproduced locally: what the player and relay held)
        print("player", pg.evaluate("() => JSON.stringify(LivePlayer.debug)")[:3000])
        print("relay", site.wanted(), site.relay.state())
        raise
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)
    air.heard(sid, "p25:westchester:2222", "police", False, 1.5, "PD Main", talkgroup=2222, start=s0)
    push(pg)
    wait(pg, "() => LivePlayer.debug.waits === 1")
    assert pg.evaluate("() => LivePlayer.busy()")                  # a row waiting for its stream's end
    reload(pg)
    assert pg.evaluate("() => LivePlayer.carry") == {"streams": [{"sid": sid, "whole": True}], "clips": []}
    listen_on(pg)
    push(pg)
    wait(pg, f"() => LivePlayer.seen('{sid}')", timeout=8000)
    never(pg, "() => !!LivePlayer.debug.playing", seconds=1.5)
    assert not fetched, fetched
    assert pg.evaluate("() => LivePlayer.owed") == 0
    assert not pg.errors, pg.errors


def test_only_a_reload_of_the_page_takes_what_it_owed(browser, site):  # noqa: F811
    """Review of #1127: a navigation to the console (not a reload: a link, a tab reopened or duplicated, Back) never
    takes another page's carry."""
    air = Air()
    pg = open_console(browser, site, air)
    armed_and_wanting(pg, site)
    from tests.live_fake_station import chunk, stream
    t0 = time.time()
    sid = f"FG1-{int(t0 * 1000)}"
    site.relay.ingest({"v": 1, "station": "", "streams": [stream(sid, "FG1", t0, [chunk(k, t0 - 0.2 + k * 0.25) for k in range(24)])]})
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}' && LivePlayer.debug.t > 1.2")
    pg.goto(site.base + "/cad")
    pg.wait_for_function("typeof cad !== 'undefined' && cad.state && window.LivePlayer")
    assert pg.evaluate("() => [LivePlayer.on, LivePlayer.owed, sessionStorage.getItem('sizeup.cad.listen.carry')]") == [True, 0, None]
    assert not pg.errors, pg.errors


# -- a P25 part's stream that ends lost, then its own clip (id == sid) comes: judged as its clip end, never new -------
def _lost_p25(browser, site, seconds=2.0):
    air = Air()
    fetched = []
    pg = police_console(browser, site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    s0 = time.time()
    sid = f"9999-{s0:.3f}_770000000.0-call_{int(s0) % 1000}-t0"
    pd_stream(site, sid, s0, seconds)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    return air, fetched, pg, s0, sid


def _end_lost(pg, site, sid, s0):
    pd_stream(site, sid, s0, 0, end={"outcome": "lost", "clips": []})
    push(pg)
    wait(pg, f"() => (cad.state.live_audio.streams || []).some((s) => s.sid === '{sid}' && s.ended)")


def _clip(pg, air, cid, s0, seconds, after=0.0):
    air.heard(cid, "p25:westchester:2222", "police", False, seconds, "PD Main", talkgroup=2222, start=s0 + after,
              end=s0 + after + seconds)
    push(pg)


def test_a_p25_stream_heard_whole_that_ends_lost_never_plays_its_same_id_clip(browser, site):  # noqa: F811
    """Production 2026-12: a P25 transmission's stream (sid "<call>-t0") ended "lost" though its own part's clip, id ==
    sid, was made; heard live to its end, that clip then played again (from 0.5 s before where live stopped). It is
    that stream's clip: covered by what live played, so heard, never fetched."""
    air, fetched, pg, s0, sid = _lost_p25(browser, site)
    _end_lost(pg, site, sid, s0)                       # (its GET open: its end comes through it, lost)
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)
    _clip(pg, air, sid, s0, 2.0)
    wait(pg, f"() => LivePlayer.seen('{sid}')", timeout=8000)
    never(pg, f"() => LivePlayer.debug.playing === '{sid}'", seconds=2.0)
    assert not fetched, fetched
    assert not pg.errors, pg.errors


def test_a_p25_same_id_clip_before_its_lost_end_never_plays_twice(browser, site):  # noqa: F811
    """The order reversed: the clip (id == sid) comes while its stream is still open (heard to its last chunk, no end
    yet); it waits for the stream's end, which is lost: heard, never fetched."""
    air, fetched, pg, s0, sid = _lost_p25(browser, site)
    pg.wait_for_timeout(2500)                          # every chunk played; the stream still open (no end, not closed)
    _clip(pg, air, sid, s0, 2.0)
    wait(pg, "() => LivePlayer.debug.waits === 1")
    _end_lost(pg, site, sid, s0)
    wait(pg, f"() => LivePlayer.seen('{sid}') && LivePlayer.debug.waits === 0", timeout=8000)
    never(pg, f"() => LivePlayer.debug.playing === '{sid}'", seconds=2.0)
    assert not fetched, fetched
    assert not pg.errors, pg.errors


def test_a_p25_stream_heard_partly_that_ends_lost_continues_its_clip_from_there(browser, site):  # noqa: F811
    """Heard 2 s of a 4 s transmission (this player's GET ends there without an end), then the stream ends lost: its
    clip (id == sid) goes on from about where live stopped, never from its start."""
    air = Air()
    pg = police_console(browser, site, air)
    s0 = time.time()
    sid = f"9999-{s0:.3f}_770000000.0-call_{int(s0) % 1000}-t1"
    pd_stream(site, sid, s0, 4.0)
    cut = b"".join(site.relay.listen(sid, 0, wait=False)).splitlines()[:9]      # the header and 2 s of chunks
    pg.route(lambda url: "/api/live/" in url and "/want" not in url, lambda route: route.fulfill(
        status=200, body=b"\n".join(cut) + b"\n", content_type="application/x-ndjson"))
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    wait(pg, f"() => LivePlayer.debug.playing !== 'live:{sid}'", timeout=8000)
    _end_lost(pg, site, sid, s0)
    _clip(pg, air, sid, s0, 4.0)
    wait(pg, f"() => LivePlayer.debug.playing === '{sid}' && LivePlayer.debug.t > 0", timeout=8000)
    t = pg.evaluate("() => LivePlayer.debug.t")
    assert 1.0 <= t < 3.0, t                           # from where live stopped (about 1.5 s): no repeat
    assert not pg.errors, pg.errors


def test_a_lost_p25_stream_then_another_clip_id_plays_it(browser, site):  # noqa: F811
    """A clip that is not the lost stream's (another id, later on the talkgroup) plays as any other."""
    air, fetched, pg, s0, sid = _lost_p25(browser, site)
    _end_lost(pg, site, sid, s0)
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)
    other = f"9999-{s0 + 10:.3f}_770000000.0-call_{int(s0) % 1000 + 1}-t0"
    _clip(pg, air, other, s0, 1.5, after=10.0)
    wait(pg, f"() => LivePlayer.debug.playing === '{other}'", timeout=8000)
    for _ in range(30):
        if any(other in unquote(u) for u in fetched):
            break
        pg.wait_for_timeout(100)
    assert any(other in unquote(u) for u in fetched), fetched
    assert not any(sid in unquote(u) for u in fetched), fetched
    assert not pg.errors, pg.errors


# -- #1192: a chunk that never came mid-stream: what came after it is not "heard", its clip plays from the hole --------
def _gapped_stream(browser, site, end, drop):
    """A 4 s PD stream played live from a GET whose body (the header, the chunks, its end) leaves out chunk `drop`
    (None: none)."""
    air = Air()
    fetched = []
    pg = police_console(browser, site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    s0 = time.time()
    sid = f"9999-{s0:.3f}_770000000.0-call_{int(s0) % 1000}-t0"
    pd_stream(site, sid, s0, 4.0)
    lines = b"".join(site.relay.listen(sid, 0, wait=False)).splitlines()
    assert len(lines) == 1 + 16, len(lines)            # the header, 16 chunks of 0.25 s
    if drop is not None:
        del lines[1 + drop]
    lines.append(json.dumps({"end": end(sid)}).encode())
    pg.route(lambda url: "/api/live/" in url and "/want" not in url, lambda route: route.fulfill(
        status=200, body=b"\n".join(lines) + b"\n", content_type="application/x-ndjson"))
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    pd_stream(site, sid, s0, 0, end=end(sid))
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing !== 'live:{sid}'", timeout=10000)
    return air, fetched, pg, s0, sid


@pytest.mark.parametrize("drop", [None, 4, 0])
def test_a_chunk_lost_mid_stream_plays_its_clip_from_the_hole(browser, site, drop):  # noqa: F811
    """#1192: chunk 4 (1.0-1.25 s) never came: live went on from chunk 5, so `played` ran to 4 s past the hole. Its
    clip end (clip, offset 0, 4 s) must not count it heard: the clip plays from 0.5 s before the hole. None: every
    chunk came, heard whole, the clip never fetched. 0: the first chunk lost (a late start): the clip plays whole."""
    air, fetched, pg, s0, sid = _gapped_stream(
        browser, site, lambda sid: {"outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 4.0}]}, drop)
    if drop is None:
        wait(pg, f"() => LivePlayer.seen('{sid}')", timeout=8000)
    air.heard(sid, "p25:westchester:2222", "police", False, 4, "PD Main", talkgroup=2222, start=s0)
    push(pg)
    if drop is None:
        never(pg, f"() => LivePlayer.debug.playing === '{sid}'", seconds=2.0)
        assert not fetched, fetched
        assert pg.evaluate(f"() => LivePlayer.hole('{sid}')") is None
    else:
        wait(pg, f"() => LivePlayer.debug.playing === '{sid}' && LivePlayer.debug.t > 0", timeout=8000)
        t = pg.evaluate("() => LivePlayer.debug.t")
        if drop == 4:
            assert pg.evaluate(f"() => LivePlayer.hole('{sid}')") == pytest.approx(1.0, abs=0.01)   # chunk 4's start
            assert 0.4 <= t < 0.75, t                  # from the hole (1.0 s) less 0.5 s: never past it
        else:
            assert t < 0.6, t                          # whole
            assert pg.evaluate(f"() => LivePlayer.hole('{sid}')") == 0
    assert not pg.errors, pg.errors


def test_a_chunk_lost_mid_stream_then_a_lost_end_plays_its_same_id_clip_from_the_hole(browser, site):  # noqa: F811
    """#1192 with #1187's lostCovered: the stream (sid "<call>-t0") played to its last chunk, chunk 4 missing, then
    ended lost; its own clip (id == sid) is not covered by what live played: it plays from 0.5 s before the hole."""
    air, fetched, pg, s0, sid = _gapped_stream(browser, site, lambda sid: {"outcome": "lost", "clips": []}, 4)
    air.heard(sid, "p25:westchester:2222", "police", False, 4.0, "PD Main", talkgroup=2222, start=s0, end=s0 + 4.0)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === '{sid}' && LivePlayer.debug.t > 0", timeout=8000)
    t = pg.evaluate("() => LivePlayer.debug.t")
    assert 0.4 <= t < 0.75, t                          # lostAt from the hole, never "covered"
    assert pg.evaluate(f"() => LivePlayer.hole('{sid}')") == pytest.approx(1.0, abs=0.01)
    assert not pg.errors, pg.errors


@pytest.mark.parametrize("answers", ["at_once", "after_the_end"])
def test_a_resume_whose_ring_still_reaches_where_it_stopped_has_no_hole(browser, site, answers):  # noqa: F811
    """#1192: a stream sent back to the queue partway (the browser refused sound: requeued) resumes from the ring with
    a new GET from where it stopped. The ring's front was trimmed meanwhile (its header's `first` 2), but it still
    reaches that point: no chunk is missing from there, so no hole, and its clip (heard live to its end) never plays.
    after_the_end (#1250): the resumed GET answers only after the push said the stream ended, when the player has
    nothing buffered yet: it still plays to its end, never cut END_WAIT_MS after the push."""
    air = Air()
    fetched = []
    pg = police_console(browser, site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    gets, held, resumed = [], [], []

    def answer(route):
        gets.append(route.request.url)
        if len(gets) == 1:
            route.continue_()                          # the first GET: the hub's, live
        elif answers == "at_once":
            fulfill(route)
        else:
            held.append(route)

    def fulfill(route):
        route.fulfill(status=200, body=b"\n".join(resumed) + b"\n", content_type="application/x-ndjson")
    pg.route(lambda url: "/api/live/" in url and "/want" not in url, answer)
    s0 = time.time()
    sid = f"9999-{s0:.3f}_770000000.0-call_{int(s0) % 1000}-t0"
    pd_stream(site, sid, s0, 4.0)
    end = {"outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 4.0}]}
    lines = b"".join(site.relay.listen(sid, 0, wait=False)).splitlines()
    head = json.loads(lines[0])
    resumed += [json.dumps({**head, "first": 2}).encode(), *lines[3:], json.dumps({"end": end}).encode()]
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}' && LivePlayer.debug.t > 1.0")
    pg.evaluate("""() => { const real = HTMLMediaElement.prototype.play; let once = true;
        HTMLMediaElement.prototype.play = function () {
          if (once) { once = false; return Promise.reject(Object.assign(new Error("no"), { name: "NotAllowedError" })); }
          return real.call(this); }; }""")
    air.heard("fg-1", "fm:FG1", "fire", True, 1.0, "FG1")
    push(pg)
    wait(pg, f"() => !LivePlayer.armed && LivePlayer.debug.paused === 'live:{sid}'")
    pg.click("#lp-on")                                 # Tap for sound: FG1, then the stream resumes from the ring
    wait(pg, "() => LivePlayer.armed")
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'", timeout=10000)
    pd_stream(site, sid, s0, 0, end=end)
    push(pg)
    if answers == "after_the_end":
        assert pw_until(pg, lambda: held)
        pg.wait_for_timeout(1000)                      # the end known, nothing of the resumed GET here yet
        fulfill(held[0])
    wait(pg, f"() => LivePlayer.seen('{sid}') && !LivePlayer.debug.playing", timeout=10000)
    assert len(gets) == 2, gets
    assert pg.evaluate(f"() => LivePlayer.hole('{sid}')") is None
    air.heard(sid, "p25:westchester:2222", "police", False, 4, "PD Main", talkgroup=2222, start=s0)
    push(pg)
    never(pg, f"() => LivePlayer.debug.playing === '{sid}'", seconds=2.0)
    assert not any(sid in unquote(u) for u in fetched), fetched
    assert not pg.errors, pg.errors


def test_an_end_watch_set_before_a_resume_never_cuts_the_resumed_stream(browser, site):  # noqa: F811
    """#1250: the end came while the stream played (its watch set), then the browser refused sound and a tap resumed it
    with a new GET. The watch set for the GET before is not the new one's: still unanswered when it runs out, the
    resumed stream is not cut."""
    air = Air()
    pg = police_console(browser, site, air)
    gets, held = [], []

    def answer(route):
        gets.append(route.request.url)
        if len(gets) == 1:
            route.continue_()
        else:
            held.append(route)
    pg.route(lambda url: "/api/live/" in url and "/want" not in url, answer)
    s0 = time.time()
    sid = f"9999-{s0:.3f}_770000000.0-call_{int(s0) % 1000}-t0"
    pd_stream(site, sid, s0, 4.0)
    end = {"outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 4.0}]}
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}' && LivePlayer.debug.t > 1.0")
    pd_stream(site, sid, s0, 0, end=end)                # its watch: the ~3 s left to play, and END_WAIT_MS
    push(pg)
    ended_at = time.time()
    pg.evaluate("""() => { const real = HTMLMediaElement.prototype.play; let once = true;
        HTMLMediaElement.prototype.play = function () {
          if (once) { once = false; return Promise.reject(Object.assign(new Error("no"), { name: "NotAllowedError" })); }
          return real.call(this); }; }""")
    air.heard("fg-1", "fm:FG1", "fire", True, 1.0, "FG1")
    push(pg)
    wait(pg, f"() => !LivePlayer.armed && LivePlayer.debug.paused === 'live:{sid}'")
    pg.click("#lp-on")
    assert pw_until(pg, lambda: held)
    pg.wait_for_timeout(max(0, ended_at + 7.0 - time.time()) * 1000)          # past when that watch runs out
    lines = b"".join(site.relay.listen(sid, 0, wait=False))
    held[0].fulfill(status=200, body=lines, content_type="application/x-ndjson")
    wait(pg, f"() => LivePlayer.seen('{sid}') && !LivePlayer.debug.playing", timeout=10000)
    assert not pg.errors, pg.errors


# -- muted while live is not heard (2026-12-14): the player's mute or volume 0 while a stream plays ---------------------
def _silence(pg, how, on=True):
    if how == "mute":
        if (pg.get_attribute("#lp-mute", "aria-pressed") == "true") != on:
            pg.click("#lp-mute")
    else:                                              # the volume slider at 0 % (and back to 80 %)
        pg.evaluate("""(v) => { const s = document.getElementById("lp-vol"); s.value = String(v);
            s.dispatchEvent(new Event("input", { bubbles: true })); }""", 0 if on else 80)


def _muted_stream(browser, site, how, when, end):
    """A 4 s PD stream (sid "<call>-t0") played live; the player silenced (how: its mute or volume 0) when: "start"
    (before the stream came), "mid" (about 1.2 s in, then back on 0.6 s later) or "after" (all of its audio played,
    its end not here yet). Then its end."""
    air = Air()
    fetched = []
    pg = police_console(browser, site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    s0 = time.time()
    sid = f"9999-{s0:.3f}_770000000.0-call_{int(s0) % 1000}-t0"
    if when == "start":
        _silence(pg, how)
    pd_stream(site, sid, s0, 4.0)
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}'")
    if when == "mid":
        wait(pg, "() => LivePlayer.debug.t > 1.2")
        _silence(pg, how)
        pg.wait_for_timeout(600)
        _silence(pg, how, on=False)                    # unmuted again: what played muted stays unheard
    elif when == "after":
        wait(pg, "() => LivePlayer.debug.t > 3.95", timeout=8000)
        _silence(pg, how)
    pd_stream(site, sid, s0, 0, end=end(sid))
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing !== 'live:{sid}'", timeout=10000)
    if when == "start":
        _silence(pg, how, on=False)
    return air, fetched, pg, s0, sid


@pytest.mark.parametrize("how", ["mute", "volume"])
@pytest.mark.parametrize("when", ["mid", "start", "after"])
def test_a_stream_muted_while_live_plays_its_clip_from_the_mute(browser, site, how, when):  # noqa: F811
    """Muted (or volume 0) while live is not heard: muted mid-stream, its clip end (offset 0, 4 s) plays the clip from
    0.5 s before the mute, though unmuted again before the stream's end; muted from the start, the clip plays whole;
    muted only once all of its audio had played, it was heard: the clip is never fetched."""
    air, fetched, pg, s0, sid = _muted_stream(
        browser, site, how, when, lambda sid: {"outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 4.0}]})
    m = pg.evaluate(f"() => LivePlayer.muteAt('{sid}')")
    air.heard(sid, "p25:westchester:2222", "police", False, 4, "PD Main", talkgroup=2222, start=s0)
    push(pg)
    if when == "after":
        assert m is not None and m > 3.9, m
        wait(pg, f"() => LivePlayer.seen('{sid}')", timeout=8000)
        never(pg, f"() => LivePlayer.debug.playing === '{sid}'", seconds=2.0)
        assert not fetched, fetched
    else:
        wait(pg, f"() => LivePlayer.debug.playing === '{sid}' && LivePlayer.debug.t > 0", timeout=8000)
        t = pg.evaluate("() => LivePlayer.debug.t")
        if when == "mid":
            assert 1.2 <= m < 1.8, m
            assert m - 0.6 <= t < m - 0.2, (t, m)      # from the mute less 0.5 s, never from where live stopped (4 s)
        else:
            assert m == 0, m
            assert t < 0.6, t                          # whole
    assert not pg.errors, pg.errors


@pytest.mark.parametrize("how", ["mute", "volume"])
def test_a_stream_muted_mid_way_then_a_lost_end_plays_its_same_id_clip_from_the_mute(browser, site, how):  # noqa: F811
    """lostCovered (#1187) respects it: the stream (sid "<call>-t0") played to its end, muted partway, then ended lost;
    its own clip (id == sid) is not covered by what live played audibly: it plays from 0.5 s before the mute."""
    air, fetched, pg, s0, sid = _muted_stream(browser, site, how, "mid", lambda sid: {"outcome": "lost", "clips": []})
    m = pg.evaluate(f"() => LivePlayer.muteAt('{sid}')")
    assert 1.2 <= m < 1.8, m
    air.heard(sid, "p25:westchester:2222", "police", False, 4.0, "PD Main", talkgroup=2222, start=s0, end=s0 + 4.0)
    push(pg)
    wait(pg, f"() => LivePlayer.debug.playing === '{sid}' && LivePlayer.debug.t > 0", timeout=8000)
    t = pg.evaluate("() => LivePlayer.debug.t")
    assert m - 0.6 <= t < m - 0.2, (t, m)              # lostAt from the mute, never "covered"
    assert not pg.errors, pg.errors
