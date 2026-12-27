"""Live audio that was lost, had a hole or was muted, and its clip (tests/test_live_audio_ui.py, whose helpers these use)."""

from __future__ import annotations

import json
import time
from urllib.parse import unquote

import pytest

from tests.test_live_audio_ui import never, pd_stream, police_console, pw_until, wait
from tests.test_live_audio_ui import _pages_closed, site  # noqa: F401  (fixtures)
from tests.test_live_player_ui import Air, push
from tests.test_reminders_ui import browser  # noqa: F401  (fixtures)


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
