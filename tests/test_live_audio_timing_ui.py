"""How a live stream is scheduled and what a reload carries (tests/test_live_audio_ui.py, whose helpers these use): the
lead, underruns, the idle suspend, reloads."""

from __future__ import annotations

import json
import threading
import time

import pytest

from tests.test_live_audio_ui import (
    _console_without,
    armed_and_wanting,
    closed_pd,
    never,
    overlap_console,
    p25_stream,
    police_console,
    qos_sum,
    until,
    wait,
)
from tests.test_live_audio_ui import _pages_closed, site  # noqa: F401  (fixtures)
from tests.test_live_player_ui import Air, listen_on, open_console, push
from tests.test_reminders_ui import browser  # noqa: F401  (fixtures)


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


# Each chunk's arrival, as the player takes it: the player reads Date.now() a decode after parsing the line, so the clock
# stands still from the parse to the end of that turn. Read twice, the two differ by the decode, and on a busy machine
# that puts one side over the 50 ms that counts a chunk as the ring's backlog and the other under it (9 ms against 208).
ARRIVALS = """() => { window.__arr = []; const jp = JSON.parse, clock = Date.now;
  JSON.parse = function (t) { const m = jp.apply(this, arguments);
    if (m && m.codec && m.seq !== undefined) { const at = clock.call(Date);
      Date.now = () => at; queueMicrotask(() => { Date.now = clock; });
      window.__arr.push([at / 1000, +m.t0]); }
    return m; }; }"""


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
    context is suspended once idle (CTX_IDLE_MS), and the next stream on the channel resumes it and is heard live, all
    of it from its first sample, scheduled ahead of the clock (not stuck on the dropped one).

    Its chunks are all there at once: whether one comes late is the runner's pace, not the suspend's (a chunk later
    than the lead is a short silence and then plays whole: the underrun tests above)."""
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
    t = time.time()
    sid2 = f"FG1-{int(t * 1000) + 1}"
    site.relay.ingest({"v": 1, "station": "", "streams": [stream(sid2, "FG1", t, [chunk(k, t + 0.25 * k, codec="pcm16_8k")
                                                                                 for k in range(10)])]})
    wait(pg, "() => window.__sched.length > 0", timeout=15000)   # (not "playing it now": it may have played by the look)
    site.relay.ingest({"v": 1, "station": "", "streams": [stream(sid2, "FG1", t, [], end={
        "outcome": "clip", "clips": [{"id": sid2, "offset_s": 0.0, "dur_s": 2.5}]})]})
    wait(pg, "() => !LivePlayer.debug.playing", timeout=30000)
    sched = [s for s in pg.evaluate("() => window.__sched") if s["n"] > 100]
    assert sched, sched
    assert sched[0]["state"] == "running"                       # resumed before its first sample
    assert sched[0]["when"] - sched[0]["now"] > 0.1             # its start ahead of the clock: none of it in the past
    ctx = sched[0]["ctx"]
    assert all(abs(b["when"] - (a["when"] + a["n"] / ctx)) < 0.5 / ctx for a, b in zip(sched, sched[1:]))   # one piece
    # all of it, heard (less the resampler's last 3 ms, dropped when the end comes after the audio ran out)
    assert sum(s["n"] for s in sched) == pytest.approx(10 * 0.25 * ctx, abs=0.004 * ctx)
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
