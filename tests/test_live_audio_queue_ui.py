"""Live streams in the console's player beside others (tests/test_live_audio_ui.py, whose helpers these use): overlaps,
the want lease, the queue, streams that stall, Live off."""

from __future__ import annotations

import json
import threading
import time
from urllib.parse import unquote

import pytest

from tests.test_live_audio_ui import (
    TOWER,
    _console_without,
    armed_and_wanting,
    fg1_stream,
    never,
    overlap_console,
    p25_stream,
    pd_stream,
    police_console,
    pw_until,
    qos_sum,
    until,
    wait,
)
from tests.test_live_audio_ui import _pages_closed, site  # noqa: F401  (fixtures)
from tests.test_live_player_ui import Air, listen_on, open_console, push
from tests.test_reminders_ui import browser  # noqa: F401  (fixtures)


# -- fix/live-lapse: overlapping transmissions, the want heartbeat in a hidden tab, a lapse, a hand play ------------------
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
