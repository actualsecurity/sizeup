"""How a P25 live stream begins (#1494) and how loud it is (#1495): the start it left out with nothing said in it
(`quiet_s`, station -> hub -> player and app; anything else says nothing, so its clip plays), why one started late (the
station's line), its gain (P25Voice, GainBook) and its A/B against the clip. Datagrams as the patch writes them
(tests/test_livep25.py); the audio is made up."""

from __future__ import annotations

import json
import time

import numpy as np
import pytest

from sizeup import sourcekeys
from sizeup.cloud.liveaudio import Relay, Want
from sizeup.radio import livep25
from sizeup.radio.liveab import LiveAB, speech_dbfs
from sizeup.radio.liveaudio import CODEC_PCM16, GainBook, Voice, pcm16_decode
from sizeup.radio.livep25 import ClipHandoff, P25Voice
from sizeup.stt import radio_voice_gain
from tests.test_live_audio import FakeClient
from tests.test_live_player import run as node
from tests.test_livep25 import A_HI, COUNTY, STEM, T0_MS, blocks, d_audio, d_end, d_start, rig, sent
from tests.test_livep25 import feed as feed_only
from tests.test_livep25 import run_dir  # noqa: F401 (fixture)
from tests.test_p25_systems import two  # noqa: F401 (fixture)

KEY = sourcekeys.p25(COUNTY, 101)
SID, S = f"{STEM}-t0", A_HI | 1
P = "p25:westchester:101"


def feed(rx, dgs):
    """... and the want thread's turn at the log lines, as in the station."""
    feed_only(rx, dgs)
    rx._flush_notes()


def post(ln, client) -> bool:
    """One POST, then the station's state thread writing the lane's lines."""
    ok = ln.send_once(client)
    ln.flush_log()
    return ok


def talk(secs: float, dbfs: float = -38.0, seed: int = 1) -> np.ndarray:
    """Syllables (4 a second, gaps between) of a harmonic voice at this speech level, int16 at 8 kHz."""
    rng, n = np.random.default_rng(seed), int(secs * 8000)
    t = np.arange(n) / 8000.0
    x = sum(np.sin(2 * np.pi * 140 * k * t + rng.uniform(0, 6)) / k for k in range(2, 20))
    amp = np.repeat(rng.uniform(0.5, 1.0, int(secs * 4) + 1), 2000)[:n]
    x = x * amp * np.clip(np.sin(2 * np.pi * 4 * t) + 0.6, 0, 1)
    return np.round(x * 10 ** ((dbfs - speech_dbfs(x)) / 20) * 32768).astype("<i2")


def quiet(secs: float, amp: float = 0.0) -> np.ndarray:
    return np.round(np.random.default_rng(3).standard_normal(int(secs * 8000)) * amp).astype("<i2")


def meta(ln, sid=SID) -> dict:
    return ln._streams[sid].meta


def test_a_start_left_out_with_nothing_said_in_it_is_told_in_every_post(run_dir):  # noqa: F811
    from tests import contracts as k
    rx, ln, *_ = rig(run_dir, want=[KEY])
    x = np.concatenate([quiet(3.0, 4), talk(2.0)])                     # a near-silent start, then the talker
    d, c = blocks(S, x), FakeClient()
    for part in ([d_start(), *d[:19]], d[19:24], [*d[24:], d_end(S, len(x))]):     # (the lane queues 8 chunks)
        feed(rx, part)
        assert ln.send_once(c)
    first, last = c.bodies[0]["streams"][0], c.bodies[-1]["streams"][0]
    assert first["chunks"][0]["seq"] == 0
    assert first["quiet_s"] == last["quiet_s"] == round(first["chunks"][0]["t0"] - T0_MS / 1000, 3) > 1.9
    for b in c.bodies:
        assert k.errors("station-live", b) == [] and k.undeclared("station-live", b) == []


def test_a_start_within_what_is_held_says_nothing(run_dir):  # noqa: F811
    rx, ln, *_ = rig(run_dir, want=[KEY])
    feed(rx, [d_start(), *blocks(S, np.concatenate([quiet(0.5), talk(0.5)]))])
    assert sent(ln, SID)[0]["t0"] == round(T0_MS / 1000, 3) and "quiet_s" not in meta(ln)


def test_speech_left_out_a_gap_or_a_late_want_is_never_called_quiet(run_dir):  # noqa: F811
    x = np.concatenate([quiet(3.0), talk(2.0)])
    dgs = blocks(S, x)
    cases = {
        # a talker under the faintest level announced (-56 dBFS) for 3 s, then nearer: the clip plays it as loud as the rest
        "faint": [d_start(), *blocks(S, np.concatenate([talk(3.0, -66.0), talk(2.0, -38.0)]))],
        "gap": [d_start(), *dgs[:4], *dgs[5:]],                         # a datagram lost in the part left out
        "first lost": [d_start(), *dgs[1:]],
        "late want": [d_start(offset=8000), *blocks(S, x, at=8000)],
    }
    for name, d in cases.items():
        rx, ln, *_ = rig(run_dir, want=[KEY])
        feed(rx, d)
        assert sent(ln, SID)[0]["t0"] > T0_MS / 1000 + 1.0, name        # it starts late ...
        assert "quiet_s" not in meta(ln), name                          # ... and says nothing about it


def test_an_error_that_lost_the_held_audio_is_never_called_quiet(run_dir):  # noqa: F811
    """The lane raising once in admit() loses what was held, speech in it: the next datagram announces the stream."""
    rx, ln, *_ = rig(run_dir, want=[KEY])
    real, n = ln.admit, []

    def admit(m):
        n.append(m)
        if len(n) == 1:
            raise RuntimeError("once")
        return real(m)
    ln.admit = admit
    feed(rx, [d_start(), *blocks(S, np.concatenate([quiet(3.0), talk(3.0)]))])
    assert "quiet_s" in n[0] and "quiet_s" not in meta(ln)


def test_a_refused_stream_offered_again_and_a_second_stream_say_nothing(run_dir):  # noqa: F811
    x = np.concatenate([quiet(3.0), talk(4.0)])
    rx, ln, w, mono, _ = rig(run_dir)
    w.set([KEY], 60.0, phone=[KEY])
    ln._slow = True                                                     # refused as the phones': a slow uplink
    ln._streams["x"] = type("X", (), {"silent": False, "q": [1], "end": None, "meta": {}, "tier": 0, "since": 0.0})()
    feed(rx, [d_start(), *blocks(S, x[:32000])])
    assert rx.counts["refused"] == 1 and SID not in ln._streams
    del ln._streams["x"]
    ln._slow = False
    w.set([KEY], 60.0)                                                  # a console takes the channel up
    mono.t += 1.0
    feed(rx, blocks(S, x[32000:], at=32000))
    assert sent(ln, SID) and "quiet_s" not in meta(ln)
    # ... the same transmission streamed once more (its want gone and back at its very start): ".2"
    rx2, ln2, *_ = rig(run_dir, want=[KEY])
    feed(rx2, [d_start(), *blocks(S, x[:32000]), d_end(S, 32000, 2)])
    feed(rx2, [d_start(sid=A_HI | 2), *blocks(A_HI | 2, x[:32000])])
    assert "quiet_s" in meta(ln2) and "quiet_s" not in meta(ln2, f"{SID}.2")


# -- through the real hub, to the player's decision ---------------------------------------------------------------------

def heard(run_dir, dgs, clip_s: float, old_station=False, old_hub=False, end="clip") -> dict:
    """The stream through the real lane and relay; what the player makes of its clip (its own functions, in node)."""
    r = Relay(Want(clock=time.time), clock=time.time, log=lambda m: None)
    r.want.heartbeat("tab-a", "who:a@x", [P], True)
    rx, ln, w, mono, _ = rig(run_dir, want=[KEY])
    h = ClipHandoff(rx)

    class Hub:
        def request(self, method, path, body=None, timeout=None, **kw):
            for s in body["streams"]:
                if old_station:
                    s.pop("quiet_s", None)
            return r.ingest(json.loads(json.dumps(body)), "")
    for d in dgs:
        feed(rx, [d])
        ln.send_once(Hub())
    assert h is not None
    if end == "clip":
        rx.closed_ended(SID, {"outcome": "clip", "clips": [{"id": SID, "offset_s": 0.0, "dur_s": clip_s}]})
    elif end == "lost":                                                 # its end datagram never came
        mono.t += livep25.IDLE_S + 1
        rx.sweep()
    ln.send_once(Hub())
    lines = [json.loads(x) for x in b"".join(r.listen(SID, 0, wait=False)).splitlines() if x.strip()]
    if old_hub:
        lines[0].pop("quiet_s", None)
    return node(f"""const M = {json.dumps(lines)}, head = M[0], ch = M.filter((m) => m.seq !== undefined);
        const e = (M.find((m) => m.end) || {{}}).end;
        const seqs = ch.every((m, i) => m.seq === i), last = ch[ch.length - 1];
        const hole = ch.findIndex((m, i) => m.seq !== i);
        const L = {{ sid: head.sid, started: true, done: e.outcome !== "lost", gap: !seqs || e.outcome === "lost",
                    firstOff: C.missedTo(ch[0].t0 - head.start, head.quiet_s), played: last.t0 + last.ms / 1000 - head.start,
                    hole: hole < 0 ? undefined : ch[hole - 1].t0 + ch[hole - 1].ms / 1000 - head.start,
                    row: {{ kind: "p25", source: "{P}", start: head.start }} }};
        const h = C.handoff(L, e);
        const losts = [{{ sid: L.sid, source: "{P}", start: head.start, played: C.joinedLate(L) ? 0 : C.heardTo(L) }}];
        out({{ quiet: head.quiet_s, late: C.joinedLate(L), heard: h.heard.length === 1, resume: h.resume[L.sid],
              lostAt: C.lostAt({{ id: L.sid, source: "{P}", start: head.start }}, losts) }});""")


X = np.concatenate([quiet(3.0, 4), talk(3.0)])


def test_a_quiet_start_heard_live_is_heard_and_missed_speech_still_plays(run_dir):  # noqa: F811
    got = heard(run_dir, [d_start(), *blocks(S, X), d_end(S, len(X))], 6.0)
    assert got["quiet"] > 1.9 and got["heard"] and not got["late"]
    faint = np.concatenate([talk(3.0, -66.0), talk(3.0)])               # said, but under the announce level: missed
    got = heard(run_dir, [d_start(), *blocks(S, faint), d_end(S, len(faint))], 6.0)
    assert got["late"] and not got["heard"] and "quiet" not in got and got["lostAt"] == 0
    got = heard(run_dir, [d_start(offset=16000), *blocks(S, X[16000:], at=16000), d_end(S, len(X))], 6.0)      # a late want
    assert got["late"] and not got["heard"]


def test_a_quiet_start_then_a_hole_or_a_lost_end_plays_the_rest_of_its_clip(run_dir):  # noqa: F811
    d = blocks(S, X)
    got = heard(run_dir, [d_start(), *d[:25], *d[26:], d_end(S, len(X))], 6.0)
    assert not got["heard"] and got["resume"] == pytest.approx(25 * 0.18 - 0.5, abs=0.01)      # from the hole
    got = heard(run_dir, [d_start(), *d[:28]], 6.0, end="lost")
    assert not got["late"] and got["lostAt"] == pytest.approx(28 * 0.18 - 0.5, abs=0.01)       # from where live stopped


def test_an_old_station_or_an_old_hub_replays_the_clip_as_before(run_dir):  # noqa: F811
    d = [d_start(), *blocks(S, X), d_end(S, len(X))]
    for kw in ({"old_station": True}, {"old_hub": True}):
        got = heard(run_dir, d, 6.0, **kw)
        assert got["late"] and not got["heard"] and "quiet" not in got, kw


def said_in(x: np.ndarray, at: float, ms: int, dbfs: float) -> np.ndarray:
    """x with a sound of this length and level laid over it."""
    x = x.astype(np.float64)
    i, n = int(at * 8000), ms * 8
    x[i:i + n] += 10 ** (dbfs / 20) * 32768 * np.sqrt(2) * np.sin(2 * np.pi * 440 * np.arange(n) / 8000)
    return np.clip(np.round(x), -32768, 32767).astype("<i2")


LEAD = np.concatenate([quiet(3.0, 2), talk(3.0)])
MISSED = {
    "the review's word": said_in(np.concatenate([quiet(2.94), talk(3.0)]), 0.3, 140, -30.0),
    "the review's bump": said_in(np.concatenate([talk(2.5, -66.0), talk(3.0)]), 2.5, 20, -10.0),
    **{f"{ms} ms at {db} dBFS, {at} s in": said_in(LEAD, at, ms, db)
       for ms, db, at in ((60, -30, 0.0), (60, -45, 0.71), (80, -60, 1.0), (120, -20, 1.503), (200, -45, 0.33), (200, -70, 1.2))},
    "short sounds": said_in(said_in(said_in(LEAD, 0.2, 30, -35), 0.8, 30, -35), 1.4, 30, -35),
    **{f"faint at {db}": said_in(np.concatenate([talk(2.5, db), quiet(0.5), talk(3.0, -38)]), 3.01, 20, -8.0) for db in (-62, -66, -70)},
}


@pytest.mark.parametrize("name", MISSED)
def test_anything_said_in_what_was_left_out_plays_whole_after(run_dir, name):  # noqa: F811
    x = MISSED[name]
    got = heard(run_dir, [d_start(), *blocks(S, x), d_end(S, len(x))], len(x) / 8000)
    assert got["late"] and not got["heard"] and "quiet" not in got and got["lostAt"] == 0


def test_a_click_in_a_quiet_start_is_still_quiet(run_dir):  # noqa: F811
    x = said_in(LEAD, 0.4, 20, -30)                                     # (push to talk)
    got = heard(run_dir, [d_start(), *blocks(S, x), d_end(S, len(x))], 6.0)
    assert got["heard"] and got["quiet"] > 1.9


def test_whatever_is_called_quiet_is_far_under_the_speech_in_the_clip(run_dir):  # noqa: F811
    """At random: where quiet_s is set, nothing left out is over CEILING in the clip's own level (its speech: -16 dBFS),
    but for a click's 40 ms; and it is set often enough for that to mean something."""
    CEILING, rng, told = -35.0, np.random.default_rng(1494), 0
    for n in range(250):
        x = quiet(rng.uniform(1.2, 4.0), 10 ** rng.uniform(-1, 1.6))
        for _ in range(rng.integers(0, 3)):
            x = said_in(x, rng.uniform(0, len(x) / 8000 - 0.3), int(rng.integers(5, 250)), rng.uniform(-85, -10))
        x = np.concatenate([x, talk(rng.uniform(0.5, 4.0), rng.uniform(-48, -15), seed=n),
                            talk(rng.uniform(0.5, 4.0), rng.uniform(-55, -15), seed=n + 999)])
        rx, ln, *_ = rig(run_dir, want=[KEY])
        feed(rx, [d_start(), *blocks(S, x, n=int(rng.integers(400, 2000)))])
        got = ln._streams.get(SID)
        if got is None or "quiet_s" not in got.meta:
            continue
        told += 1
        z = radio_voice_gain(np.repeat(x / 32768.0, 2), deemph=False)[0][::2][:round(got.meta["quiet_s"] * 8000)]
        e = 20 * np.log10(np.sqrt((z[:len(z) // 160 * 160].reshape(-1, 160) ** 2).mean(axis=1)) + 1e-9)
        assert np.sum(e > CEILING) <= 4, (n, e.max())                   # (a click's 40 ms, on another block grid)
    assert told >= 25


@pytest.mark.parametrize("bad", [0, -1, True, "2", None, float("inf"), float("nan")])
def test_the_hub_takes_only_a_real_quiet_s(bad):
    r = Relay(Want(clock=time.time), clock=time.time, log=lambda m: None)
    r.want.heartbeat("tab-a", "who:a@x", [P], True)
    s = {"sid": SID, "kind": "p25", "key": P, "start": 1000.0, "chunks": [
        {"seq": 0, "t0": 1002.0, "ms": 250, "codec": "mulaw8k", "data": "/w=="}]}
    r.ingest({"streams": [dict(s, quiet_s=bad)]}, "")
    assert "quiet_s" not in json.loads(next(iter(r.listen(SID, wait=False))))
    r.ingest({"streams": [dict(s, quiet_s=2.0)]}, "")                   # (never from a later post: what it had is known)
    assert "quiet_s" not in json.loads(next(iter(r.listen(SID, wait=False))))


# -- why a stream started late ------------------------------------------------------------------------------------------

def late(run_dir, dgs, clock=None, setup=None):
    rx, ln, w, mono, wall = rig(run_dir, want=[KEY])
    said = []
    rx.log = said.append
    rx.write_wanted()
    mono.t += 5.0
    if setup:
        setup(rx, ln)
    for i, d in enumerate(dgs):
        wall.t = T0_MS / 1000 + (i * 0.18 if clock is None else clock(i))
        feed(rx, [d])
    return rx, ln, mono, said


def test_a_late_start_says_its_reason_once_a_minute_and_counts_in_the_hour(run_dir):  # noqa: F811
    x = np.concatenate([quiet(3.0), talk(1.0)])
    rx, ln, mono, said = late(run_dir, [d_start(), *blocks(S, x)])
    assert len(said) == 1 and said[0].startswith("p25 live: a stream started 3.")
    assert "s late: a quiet start (3." in said[0] and said[0].endswith("; wanted for 5 s")
    _, _, _, s2 = late(run_dir, [d_start(offset=24000), *blocks(S, x[24000:], at=24000)])
    assert "the tap gave it late (3.0 s)" in s2[0]
    _, _, _, s3 = late(run_dir, [d_start(), *blocks(S, talk(1.0))], clock=lambda i: 2.5 + i * 0.18)
    assert "its audio came late (2.5 s)" in s3[0]
    _, _, _, s4 = late(run_dir, [d_start(), *blocks(S, np.concatenate([talk(3.0, -66.0), talk(1.0)]))])
    assert "a faint start, under the announce level (" in s4[0]
    _, _, _, s5 = late(run_dir, [d_start(), *blocks(S, talk(1.0))])
    assert s5 == []                                                     # on time: nothing
    for n in range(2, 5):                                               # more of them within the minute: counted
        feed(rx, [d_start(sid=A_HI | n, k=n), *blocks(A_HI | n, x)])
    assert len(said) == 1
    mono.t += livep25.LATE_LOG_S
    rx.want.set([KEY], 60.0)
    feed(rx, [d_start(sid=A_HI | 9, k=9), *blocks(A_HI | 9, x)])
    assert "(+3 more since the last line)" in said[1]
    rx.report()
    assert "; started over 1.5 s late: 5 a quiet start" in said[-1]
    for m in said:                                                      # seconds and reasons only
        assert "Fire A" not in m and "101" not in m and STEM not in m


def test_a_stream_refused_first_says_the_lanes_reason_and_for_how_long(run_dir):  # noqa: F811
    x = talk(5.0)

    def setup(rx, ln):
        real = ln.admit

        def admit(m):
            if len(ln.counts) and rx.mono() < 107.0:
                ln.last_refusal = "a slow uplink: new streams paused"
                return False
            return real(m)
        ln.admit, ln.blames_phones = admit, lambda: True
    rx, ln, w, mono, wall = rig(run_dir, want=[KEY])
    said, rx.log = [], lambda m: said.append(m)
    setup(rx, ln)
    said.clear()
    for i, d in enumerate([d_start(), *blocks(S, x)]):
        wall.t, mono.t = T0_MS / 1000 + i * 0.18, 104.0 + i * 0.18
        feed(rx, [d])
    assert len(said) == 1 and "the lane refused it first (2." in said[0]
    assert ": a slow uplink: new streams paused)" in said[0]


def test_a_slow_first_post_is_the_lanes_to_tell(run_dir):  # noqa: F811
    rx, ln, w, mono, wall = rig(run_dir, want=[KEY])
    said = []
    rx.log, ln.on_first_post = said.append, rx.first_post
    c = FakeClient()

    class Slow:
        def request(self, *a, **kw):
            mono.t += self.took
            return c.request(*a, **kw)
    slow = Slow()

    def one(n, took, idle):
        mono.t += idle
        w.set([KEY], 60.0)
        wall.t = T0_MS / 1000 + 0.6
        slow.took = took
        feed(rx, [d_start(sid=A_HI | n, k=n), *blocks(A_HI | n, talk(0.5))])
        assert ln.send_once(slow)
        feed(rx, [d_audio(A_HI | n, 4000, talk(0.1))])
        assert ln.send_once(slow)                                       # (its next POST says nothing)
        rx._flush_notes()
    one(1, 0.1, 0.0)
    assert said == []
    one(2, 1.8, 90.0)
    assert len(said) == 1 and "its first POST was slow or failed (1.8 s: it took 1.8 s after 90 s with none)" in said[0]
    assert rx.late["post"] == 1 and rx._posting == {}


def test_a_first_post_that_hangs_loses_the_streams_start_and_says_so(run_dir):  # noqa: F811
    """The first POST after an idle spell on a connection that died unseen: it hangs for POST_TIMEOUT_S and its chunks are
    never sent again, so the hub has the stream seconds late. The line says why; the clip plays whole."""
    r = Relay(Want(clock=time.time), clock=time.time, log=lambda m: None)
    r.want.heartbeat("tab-a", "who:a@x", [P], True)
    rx, ln, w, mono, wall = rig(run_dir, want=[KEY])
    said = []
    rx.log, ln.on_first_post = said.append, rx.first_post

    class Hub:
        dead = True

        def request(self, method, path, body=None, timeout=None, **kw):
            if self.dead:
                self.dead = False
                mono.t += 2.0
                raise TimeoutError
            return r.ingest(json.loads(json.dumps(body)), "")
    hub, d = Hub(), blocks(S, talk(5.0))
    wall.t = T0_MS / 1000 + 0.4
    feed(rx, [d_start(), *d[:3]])
    assert not ln.send_once(hub)                                        # (what is spoken meanwhile waits: 2 s at most)
    feed(rx, d[3:14])
    assert ln.send_once(hub)
    rx._flush_notes()
    assert len(said) == 1 and "first POST was slow or failed (2.0 s: it failed after 2.0 s)" in said[0]
    head, first = [json.loads(x) for x in b"".join(r.listen(SID, wait=False)).splitlines()[:2]]
    assert first["seq"] == head["first"] > 2 and first["t0"] - head["start"] > 1.0 and "quiet_s" not in head


# -- what the lane refused or dropped -------------------------------------------------------------------------------------

class Uplink:
    """The hub's side of a POST: each takes the next of `took` s (0.1 after them); over 2 s it hangs and fails."""

    def __init__(self, mono, took=()):
        self.mono, self.took = mono, list(took)

    def request(self, *a, **kw):
        t = self.took.pop(0) if self.took else 0.1
        self.mono.t += min(t, 2.0)
        if t > 2.0:
            raise TimeoutError
        return {"ok": True}


def lane_rig(run_dir, phone=(), console=()):
    rx, ln, w, mono, wall = rig(run_dir)
    w.set([*phone, *console], 60.0, phone=phone)
    said = []
    rx.log = ln.log = said.append
    wall.t = T0_MS / 1000 + 0.4
    return rx, ln, w, mono, said


K102 = sourcekeys.p25(COUNTY, 102)


@pytest.mark.parametrize("phone", [True, False], ids=["phones", "console"])
def test_a_stream_refused_for_a_moment_is_off_for_all_of_it_and_says_so(run_dir, phone):  # noqa: F811
    """As it is now: one POST over 1 s, a key-up in that moment refused, the pause over 0.6 s later, and nothing more of the
    transmission asked for (a phones' key; a console's too). The log says the reason and how short the pause was."""
    rx, ln, w, mono, said = lane_rig(run_dir, **{"phone" if phone else "console": [KEY, K102]})
    up = Uplink(mono, [1.2])
    feed(rx, [d_start(sid=A_HI | 5, k=5, tg=102), *blocks(A_HI | 5, talk(0.6))])
    post(ln, up)
    assert len(said) == 1 and said[0].startswith("live lane: slow uplink: a POST took 1.2 s (")
    assert said[0].endswith(" KB of audio, 1 streams)")
    x = blocks(S, talk(4.0))
    feed(rx, [d_start(), *x[:4]])                                       # refused, with voice
    feed(rx, [d_audio(A_HI | 5, 4800, talk(0.2))])
    mono.t += 0.5
    post(ln, up)                                                    # quick again: the pause is over
    for d in x[4:]:
        mono.t += 0.18
        feed(rx, [d])
    assert SID not in ln._streams and rx.counts["refused"] == 1         # ... and it was never offered again
    feed(rx, [d_end(S, 32000)])
    key = "a phones' key" if phone else "a console's key"
    assert said[1:] == ["live lane: slow uplink over after 1.8 s: 1 slow or failed POSTs, the longest 1.2 s; 1 refused, 0 cut",
                        "p25 live: a transmission of 4.0 s never went live: a slow uplink: new streams paused; "
                        f"{key}; 1 up; over 0.6 s later"]
    for m in said:
        assert STEM not in m and "101" not in m and "Fire" not in m
    rx.report()
    assert said[-1].endswith("; first sound 0.40 s after the key-up, slowest 0.40 s; 1 never live; the lane: refused 1 "
                             "(1 a slow uplink), 0 chunks dropped late, 0 let in and never live, 1 POSTs over 1 s, the longest 1.2 s")
    said.clear()
    rx.report()
    assert said == []                                                   # (an hour of nothing)


def test_a_spell_that_holds_the_phones_off_says_for_how_long_and_is_rate_limited(run_dir):  # noqa: F811
    from sizeup.cloud import livelane
    rx, ln, w, mono, said = lane_rig(run_dir, phone=[KEY], console=[K102])
    up = Uplink(mono, [3.0])
    feed(rx, [d_start(sid=A_HI | 5, k=5, tg=102), *blocks(A_HI | 5, talk(0.6))])
    post(ln, up)
    assert "a POST failed after 2.0 s" in said[0] and said[0].endswith("; phones' streams held off for 10 s")
    feed(rx, [d_audio(A_HI | 5, 4800, talk(0.2))])
    post(ln, up)
    feed(rx, [d_start(), *blocks(S, talk(1.0)), d_end(S, 8000)])
    assert said[1].endswith("phones' streams held off; a phones' key; 1 up; still so 0.0 s later") and len(said) == 2
    mono.t += 10.5
    post(ln, up)
    assert len(said) == 3 and "slow uplink over after 12." in said[2] and "1 refused, 0 cut" in said[2]
    at = 6400
    for _ in range(20):                                                 # a bad evening: SAY_BURST of a kind, the rest counted
        w.set([K102], 60.0)
        up.took = [1.5]
        for quick in range(2):
            feed(rx, [d_audio(A_HI | 5, at, talk(0.1))])
            at += 800
            post(ln, up)
            mono.t += 2.5
    assert sum("slow uplink: a POST" in m for m in said) == livelane.SAY_BURST
    assert ln._said["slow"][2] == 21 - livelane.SAY_BURST == 17
    mono.t += livelane.SAY_WINDOW_S
    ln._notes.append(("slow", "x"))
    ln.flush_log()
    assert said[-1] == f"live lane: x (+{21 - livelane.SAY_BURST} not said)"


def test_a_stream_let_in_whose_chunks_all_went_too_old_is_said(run_dir):  # noqa: F811
    rx, ln, w, mono, said = lane_rig(run_dir, phone=[KEY])
    ln.events_wait = lambda: 5.0                                        # an event waits in the outbox: live holds
    feed(rx, [d_start(), *blocks(S, talk(0.7)), d_end(S, 5600)])
    mono.t += 2.5
    assert not post(ln, Uplink(mono))
    ln.events_wait = lambda: 0.0
    assert post(ln, Uplink(mono))                                   # its end alone goes
    [m] = said
    assert m == "live lane: a stream let in never went live: its chunks were all dropped (4 too old); a phones' key; 0 streams up"
    assert "4 chunks dropped late, 1 let in and never live" in ln.hour() and ln.hour() == ""


def test_an_fm_streams_refusal_is_said_with_how_long_it_held(run_dir):  # noqa: F811
    from sizeup.radio.liveaudio import LiveAudio
    rx, ln, w, mono, said = lane_rig(run_dir, phone=["fm:FG1"])
    fm = LiveAudio(lambda _l: "traffic", lambda _l: True, clock=mono, log=said.append)
    fm.sink, fm.wanted = ln, w.wants
    ln._slow, ln._inflight = True, mono.t
    assert not ln.admit({"sid": "FG1-1", "kind": "fm", "key": "fm:FG1"})
    fm._missed("FG1", 1.0, "refused", ln.last_refused)
    mono.t += 0.7
    ln._slow, ln._inflight = False, None
    ln._look_slow()
    mono.t += 3.0
    fm._flush_miss("FG1")
    assert said == ["FG1: live wanted, no stream: the lane refused it (a slow uplink: new streams paused; a phones' key; 0 up; "
                    "over 0.7 s later)"]


def test_the_first_sound_goes_with_the_datagram_that_makes_016_s_of_voice(run_dir):  # noqa: F811
    """Nothing waits for the gain, a level or a reason: the first chunk is with the lane in the very datagram that brings the
    voice to ANNOUNCE_S, as before, and all that was held goes with it."""
    for lead in (0.0, 0.5, 2.0):
        x = np.concatenate([quiet(lead), talk(1.5)])
        rx, ln, *_ = rig(run_dir, want=[KEY])
        feed(rx, [d_start()])
        voice = 0
        for i, d in enumerate(blocks(S, x)):
            voice += livep25.voiced(x[i * 1440:(i + 1) * 1440])
            feed(rx, [d])
            got = sent(ln, SID)
            assert bool(got) == (voice >= livep25.ANNOUNCE_S * 8000), (lead, i)
            if got:
                break
        assert got[-1]["t0"] == round(T0_MS / 1000 + i * 0.18, 3)       # (up to this datagram's own audio)


# -- the level ------------------------------------------------------------------------------------------------------------

def level(rx, ln, n: int, x: np.ndarray) -> tuple[float, float]:
    """(live - clip, dB, of the whole; of its first second of speech) of one transmission through the receiver."""
    rx.codec = lambda: CODEC_PCM16
    got = []
    real = ln.chunk
    ln.chunk = lambda sid, doc: got.append(doc) or real(sid, doc)
    try:
        feed(rx, [d_start(sid=A_HI | n, k=n), *blocks(A_HI | n, x, n=1120), d_end(A_HI | n, len(x))])
    finally:
        ln.chunk = real
    ln._streams.clear()
    y = pcm16_decode(b"".join(d["data"] for d in got))
    up = np.interp(np.arange(2 * len(x)) / 2, np.arange(len(x)), x / 32768.0)      # (as read_wav_16k)
    z, g = radio_voice_gain(up, deemph=False)
    rx.learn(COUNTY, 101, f"c{n}", up, g)
    z = z[::2][len(x) - len(y):]
    return speech_dbfs(y) - speech_dbfs(z), speech_dbfs(y[:8000]) - speech_dbfs(z[:8000])


def test_live_is_as_loud_as_the_clip_seeded_from_the_talkgroups_clips(run_dir):  # noqa: F811
    rx, ln, *_ = rig(run_dir, want=[KEY])
    rng = np.random.default_rng(4)
    d = np.array([level(rx, ln, n, talk(3.0, -38 + rng.uniform(-4, 4), seed=n)) for n in range(1, 25)])[6:]
    assert abs(np.median(d[:, 0])) < 1.0 and abs(np.median(d[:, 1])) < 1.5
    assert np.mean(np.abs(d[:, 0]) > 3) <= 0.1
    assert rx.gains._h.keys() == {KEY}


def test_a_talker_10_db_off_the_others_is_right_within_the_first_second(run_dir):  # noqa: F811
    rx, ln, *_ = rig(run_dir, want=[KEY])
    for n in range(1, 9):
        level(rx, ln, n, talk(3.0, -38, seed=n))
    for n, db in ((20, -28), (21, -46)):
        x = talk(5.0, db, seed=n).astype(np.float64) / 32768
        v = P25Voice(*rx.gains.mean(KEY, "p25", livep25.SPREAD_DB))
        v.prime(x[:4000])
        y = np.concatenate([v(x[i:i + 1120]) for i in range(0, len(x), 1120)])
        clip = radio_voice_gain(np.repeat(x, 2), deemph=False)[0][::2]
        assert abs(speech_dbfs(y[12000:]) - speech_dbfs(clip[12000:])) < 3.0, db


@pytest.mark.parametrize("over", [10, 15, 20])
def test_a_much_louder_talker_after_agreeing_clips_comes_down_at_once(run_dir, over):  # noqa: F811
    rx, ln, *_ = rig(run_dir, want=[KEY])
    for n in range(16):
        rx.learn(COUNTY, 101, f"c{n}", np.repeat(talk(3.0, -38, seed=n) / 32768.0, 2), 10 ** (22 / 20))
    x = talk(4.0, -38 + over, seed=50).astype(np.float64) / 32768
    v = P25Voice(*rx.gains.mean(KEY, "p25", livep25.SPREAD_DB))
    v.prime(x[:1600])
    y = np.concatenate([v(x[i:i + 1120]) for i in range(0, len(x), 1120)])
    clip = radio_voice_gain(np.repeat(x, 2), deemph=False)[0][::2]
    assert speech_dbfs(y[4000:8000]) - speech_dbfs(clip[4000:8000]) < 3.0      # the second half second
    assert abs(speech_dbfs(y[8000:]) - speech_dbfs(clip[8000:])) < 2.0


def a_sound(kind: str, ms: int, dbfs: float) -> np.ndarray:
    n = ms * 8
    t = np.arange(n) / 8000
    x = {"tone": lambda: np.sin(2 * np.pi * 1000 * t),
         "dtmf": lambda: np.sin(2 * np.pi * 770 * t) + np.sin(2 * np.pi * 1336 * t),
         "noise": lambda: np.random.default_rng(7).standard_normal(n),
         "shout": lambda: sum(np.sin(2 * np.pi * 300 * k * t) / k for k in range(1, 9)),
         "siren": lambda: np.sin(2 * np.pi * np.cumsum(900 + 500 * np.sin(np.pi * t)) / 8000)}[kind]()
    return x * 10 ** (dbfs / 20) / np.sqrt(np.mean(x ** 2))


def played(rx, x: np.ndarray, held: int = 1600) -> tuple[np.ndarray, np.ndarray, list]:
    """(live, the clip, the gain per 20 ms) of one stream after 16 clips that agree at -38 dBFS."""
    for n in range(16):
        rx.learn(COUNTY, 101, f"c{n}", np.repeat(talk(3.0, -38, seed=n) / 32768.0, 2), 10 ** (22 / 20))
    v = P25Voice(*rx.gains.mean(KEY, "p25", livep25.SPREAD_DB))
    v.prime(x[:held])
    y, g = [], []
    for i in range(0, len(x), 160):
        y.append(v(x[i:i + 160]))
        g.append(v.gain_db)
    return np.concatenate(y), radio_voice_gain(np.repeat(x, 2), deemph=False)[0][::2], g


def off(y: np.ndarray, z: np.ndarray, a: float, b: float) -> float:
    a, b = int(a * 8000), int(b * 8000)
    return speech_dbfs(y[a:b]) - speech_dbfs(z[a:b])


@pytest.mark.parametrize("at", [0.0, 1.5])
@pytest.mark.parametrize("kind,ms,dbfs", [("tone", 80, -20), ("noise", 100, -20), ("tone", 300, -20), ("dtmf", 300, -20),
                                          ("shout", 300, -20), ("dtmf", 600, -20), ("siren", 2000, -22)])
def test_a_loud_sound_never_holds_the_speech_after_it_down(run_dir, kind, ms, dbfs, at):  # noqa: F811
    """The review's: an 80 ms tone left the rest of the transmission 12 dB under its clip."""
    rx, *_ = rig(run_dir, want=[KEY])
    s = talk(12.0, -38, seed=70) / 32768.0
    i = int(at * 8000)
    y, z, _ = played(rx, np.concatenate([s[:i], a_sound(kind, ms, dbfs), s[i:]]))
    e = at + ms / 1000
    if ms <= 300:
        # (a little over is right: the clip spreads the sound over a length not known yet)
        assert -3.0 < off(y, z, e, e + 1.5) < 4.5 and -3.0 < off(y, z, e + 1, e + 3) < 4.0
    assert abs(off(y, z, e + 5, e + 10)) < 2.5


def test_a_louder_talker_then_the_usual_one_comes_back_up(run_dir):  # noqa: F811
    rx, *_ = rig(run_dir, want=[KEY])
    y, z, _ = played(rx, np.concatenate([talk(2.0, -23, seed=71), talk(9.0, -38, seed=72)]) / 32768.0)
    assert -20.0 < speech_dbfs(y[8000:16000]) < -13.0                   # the loud one: at the usual loudness by itself
    assert off(y, z, 7.0, 11.0) > -4.0                                  # the usual one: as in the clip of the two, nearly


@pytest.mark.parametrize("over", [0, 4, 10, 15])
def test_the_gain_does_not_pump_on_speech(run_dir, over):  # noqa: F811
    """Syllables with stressed words 5 dB up, and a siren far behind them: after 1.5 s the gain keeps within 3 dB."""
    rx, *_ = rig(run_dir, want=[KEY])
    x = talk(8.0, -38 + over, seed=73) / 32768.0
    for i in range(8000, len(x), 16000):
        x[i:i + 2400] *= 10 ** (5 / 20)
    x += a_sound("siren", 8000, -58 + over)
    _y, _z, g = played(rx, np.clip(x, -1, 1))
    assert max(g[75:]) - min(g[75:]) < 3.0


def test_silence_noise_and_steady_levels_never_break_the_measure():
    """Every block level from none to full scale, in both states: a number each time (never a division by nothing)."""
    v = P25Voice(10.0, 0.0, 2.0)
    for db in [*range(-130, 1, 3), *range(0, -131, -3)]:
        y = v(np.full(480, 10 ** (db / 20)))
        assert np.isfinite(y).all() and np.isfinite(v.gain_db)


def test_a_log_that_stalls_holds_up_neither_the_reader_nor_a_post(run_dir):  # noqa: F811
    rx, ln, w, mono, _ = rig(run_dir, want=[KEY])

    def stalled(m):
        raise AssertionError("written on the reader's or the lane's thread")
    rx.log = ln.log = stalled
    ln.on_first_post = rx.first_post
    feed_only(rx, [d_start(), *blocks(S, X)])                           # (3 s late: a line)
    assert ln.send_once(Uplink(mono, [1.9]))                            # (a slow spell: a line)
    ln._look_slow()
    assert len(rx._notes) == 1 and len(ln._notes) == 1
    said = []
    rx.log = ln.log = said.append
    rx._report_at = mono.t + 60.0
    rx.tick()
    ln.flush_log()
    assert len(said) == 2


def test_a_book_with_a_number_that_is_none_leaves_that_clip_out(tmp_path):
    (tmp_path / "g.json").write_text('{"p25:westchester:101": {"a": [1800000000.0, NaN, 0.0], "b": [1800000000.0, 14.0, 0.5]},'
                                     ' "FG1": {"c": [1800000000.0, Infinity, 0.0]}}')
    book = GainBook(tmp_path / "g.json", clock=lambda: 1_800_000_100.0)
    assert book._h == {KEY: {"b": [1800000000.0, 14.0, 0.5]}, "FG1": {}}
    assert all(np.isfinite(book.mean(KEY, "p25", 5.0))) and book.seed("FG1", "fm")[0] == pytest.approx(10 ** (23 / 20))


def test_the_gain_is_the_streams_however_it_is_cut_and_slow_after_the_first_second():
    x = talk(8.0).astype(np.float64) / 32768

    def one(cuts):
        v = P25Voice(10.0, 0.5, 4.0)
        v.prime(x[:4000])
        g, real = [], Voice.gains
        for a, b in zip(cuts, cuts[1:]):
            g.append(real(v, x[a:b]).copy())
        return np.concatenate(g)
    a, b = one([0, 100, 1540, 9000, 33333, len(x)]), one(list(range(0, len(x), 1120)) + [len(x)])
    assert np.array_equal(a, b)
    db = 20 * np.log10(a[20000:])                                       # (2.5 s in: over 1 s of speech)
    assert np.abs(db[8000:] - db[:-8000]).max() <= 1.01                 # 1 dB/s


def test_steady_sound_with_no_floor_is_measured_and_silence_keeps_the_seed():
    x = talk(1.0) / 32768.0
    a, b = P25Voice(10.0), P25Voice(10.0)
    a.prime(x)                                                          # (all at once: as block by block)
    for i in range(0, 8000, 160):
        b._count(float(np.sqrt(np.mean(x[i:i + 160] ** 2))))
    assert np.array_equal(a._n, b._n) and np.allclose(a._e2, b._e2, rtol=1e-12) and a._blocks == b._blocks
    v = P25Voice(10.0, 0.0, 5.0)                                        # (seed: 20 dB)
    v.prime(0.1 * np.sin(2 * np.pi * 700 * np.arange(8000) / 8000))     # an alert tone at -23 dBFS
    assert 6.0 < v.gain_db < 9.0
    v = P25Voice(10.0, 0.0, 5.0)
    y = v(np.zeros(8000))
    assert not y.any() and v.gain_db == pytest.approx(20.0 - livep25.UNDER_DB, abs=0.1)
    assert v(np.zeros(0)).shape == (0,)


def test_learning_only_from_a_streamed_systems_speech_and_kept_like_the_others(run_dir, tmp_path):  # noqa: F811
    rx, *_ = rig(run_dir, want=[KEY])
    now = [1_800_000_000.0]
    rx.gains = book = GainBook(tmp_path / "g.json", clock=lambda: now[0])
    x = np.repeat(talk(3.0, -34) / 32768.0, 2)
    rx.learn("other", 101, "a", x, 10.0)                                # not streamed here
    rx.learn(COUNTY, 101, "b", np.zeros(48000), 10.0)
    rx.learn(COUNTY, 101, "c", x[:4000], 10.0)                          # (0.25 s)
    rx.learn(COUNTY, 101, "d", x, None)
    rx.learn(COUNTY, 101, "e", None, 10.0)                              # never raises
    assert book._h == {}
    assert book.mean(KEY, "p25", 5.0) == pytest.approx((10 ** (22 / 20), 0.0, 5.0))
    for i, g in enumerate((14.0, 14.0, 22.0, 22.0, 14.0, 22.0)):        # two talkers 8 dB apart: between them
        rx.learn(COUNTY, 101, f"t{i}", x, 10 ** (g / 20))
    gain, _off, spread = book.mean(KEY, "p25", 5.0)
    assert 20 * np.log10(gain) == pytest.approx(18.0, abs=0.1) and 3.9 < spread < 5.0
    book.flush()
    assert GainBook(tmp_path / "g.json", clock=lambda: now[0]).mean(KEY, "p25", 5.0) == book.mean(KEY, "p25", 5.0)


def test_the_app_teaches_it_from_parts_only_and_the_clip_is_as_before(two, run_dir):  # noqa: F811
    two = two[0]
    from sizeup.radio.p25 import Call, Turn
    from sizeup.stt import radio_voice
    from tests.test_livep25_clips import live
    rx, *_ = live(two, run_dir, [sourcekeys.p25(two.tg.county, 307)])
    x = np.repeat(talk(3.0) / 32768.0, 2).astype(np.float32)
    want = (np.clip(radio_voice(x, deemph=False), -1, 1) * 32767).astype(np.int16)
    for part, cid in ((None, "a-1790000000_1-call_1"), (0, "a-1790000009_1-call_2")):
        two._call(Call(cid, 307, "Fire/EMS 15", 1_790_000_000.0, 1_790_000_003.0, [], x,
                       turns=[Turn(0.0, "", at=1_790_000_000.0, length=3.0, tx=0)], part=part, part_tx=(0,) if part == 0 else ()))
        [got] = [v[0] for k, v in two.clips.items() if k.startswith(cid)]
        assert np.array_equal(got, want)
        assert len(rx.gains._h.get(sourcekeys.p25(two.tg.county, 307), {})) == (0 if part is None else 1)


# -- live vs clip in the log --------------------------------------------------------------------------------------------

def test_a_p25_stream_is_compared_with_its_clip_in_the_same_line(run_dir):  # noqa: F811
    rx, ln, w, mono, _ = rig(run_dir, want=[KEY])
    clips, said = {}, []
    rx.ab = LiveAB(clips.get, log=said.append, clock=mono, sync=True)
    x = np.concatenate([quiet(3.0), talk(4.0)])                         # (its first 2 s left out)
    clips[SID] = (radio_voice_gain(np.repeat(x / 32768.0, 2), deemph=False)[0] * 32767).astype(np.int16)
    for d in [d_start(), *blocks(S, x), d_end(S, len(x))]:
        feed(rx, [d])
        ln.send_once(FakeClient())
    assert rx.ab.held()[0] == 1
    rx._closed[SID] = (mono(), True)
    assert rx.closed_ended(SID, {"outcome": "clip", "clips": [{"id": SID, "offset_s": 0.0, "dur_s": 7.0}]})
    [line] = said
    assert line.startswith(f"live A/B Fire A {SID} p25 7.0 s lag ") and rx.ab.n["compared"] == 1
    assert float(line.split(" r ")[1].split(":")[0]) > 0.9
    # the next one within its 2 minutes isn't sampled; streams held at once are bounded; every other end lets go
    feed(rx, [d_start(sid=A_HI | 2, k=1), *blocks(A_HI | 2, talk(1.0))])
    assert rx.ab.held()[0] == 0 and rx.ab.n["skipped"] == 1
    for n in range(3, 8):
        mono.t += 121.0
        w.set([KEY], 60.0)
        feed(rx, [d_start(sid=A_HI | n, k=n), *blocks(A_HI | n, talk(1.0))])
    assert rx.ab.held()[0] == livep25.AB_HELD == len(rx._ab)
    rx.stop()
    assert rx.ab.held()[0] == 0 and rx._ab == {}


def test_the_p25_voice_costs_less_than_fms():
    """Relative to the FM lane's voice for the same air time, the two interleaved (a loaded runner slows both alike)."""
    x = talk(20.0).astype(np.float64) / 32768
    up = np.repeat(x, 2)
    p25, fm = [], []
    for _ in range(5):
        a, b = P25Voice(10.0), Voice(gain=10.0)
        t = time.thread_time()
        for i in range(0, len(x), 2000):
            a(x[i:i + 2000])
        u = time.thread_time()
        for i in range(0, len(up), 4000):
            b(up[i:i + 4000])
        p25.append(u - t)
        fm.append(time.thread_time() - u)
    assert min(p25) < 1.5 * min(fm)


# -- a talker whose radio comes in low (#1598) ----------------------------------------------------------------------------

def streamed(rx, ln, n: int, x: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
    """(live, its clip from there, s into it that its first sound went) of one transmission through the receiver."""
    got, at = [], []
    rx.codec, real = lambda: CODEC_PCM16, ln.chunk
    ln.chunk = lambda sid, doc: got.append(doc) or real(sid, doc)
    feed(rx, [d_start(sid=A_HI | n, k=n)])
    for i, d in enumerate(blocks(A_HI | n, x)):
        feed(rx, [d])
        if got and not at:
            at.append((i + 1) * 0.18)
    feed(rx, [d_end(A_HI | n, len(x))])
    ln.chunk = real
    y = pcm16_decode(b"".join(d["data"] for d in got))
    z = radio_voice_gain(np.repeat(x / 32768.0, 2), deemph=False)[0][::2]
    return y, z[len(x) - len(y):], at[0] if at else -1.0


def taught(rx, kind: str) -> None:
    """The talkgroup's gain by its last 16 clips."""
    rng = np.random.default_rng(9)
    for n in range(0 if kind == "empty" else 16):
        db = {"usual": -38.0, "loud": -28.0, "varied": -38.0 + rng.uniform(-8, 8)}[kind]
        x = np.repeat(talk(3.0, db, seed=n) / 32768.0, 2)
        rx.learn(COUNTY, 101, f"c{n}", x, radio_voice_gain(x, deemph=False)[1])


def rms_db(x: np.ndarray, a: float, b: float) -> float:
    return 20 * np.log10(np.sqrt(np.mean(x[int(a * 8000):int(b * 8000)] ** 2)) + 1e-9)


def loudest(x: np.ndarray) -> float:
    """The third loudest 20 ms, dBFS."""
    return float(np.sort(10 * np.log10((x[:len(x) // 160 * 160].reshape(-1, 160) ** 2).mean(axis=1) + 1e-12))[-3])


HISTORY = ("usual", "loud", "varied", "empty")


@pytest.mark.parametrize("history", HISTORY)
@pytest.mark.parametrize("db", [-50, -53, -56])
def test_a_low_talker_plays_live_from_the_first_word_as_loud_as_the_clip(run_dir, db, history):  # noqa: F811
    rx, ln, *_ = rig(run_dir, want=[KEY])
    taught(rx, history)
    x = talk(3.0, db, seed=80)
    y, z, at = streamed(rx, ln, 1, x)
    assert len(y) == len(x) and 0 < at < 1.0                            # nothing of it left out
    assert abs(off(y, z, 0, 1)) < 2.5 and abs(off(y, z, 1, 3)) < 2.5
    assert rx.counts["announced_faint"] == 1 and rx.counts["never_announced"] == 0


def faint_noise(secs: float, db: float, seed: int = 5) -> np.ndarray:
    return np.round(np.random.default_rng(seed).standard_normal(int(secs * 8000)) * 10 ** (db / 20) * 32768).astype("<i2")


@pytest.mark.parametrize("history", HISTORY)
@pytest.mark.parametrize("lead,db", [(-51, -38), (-55, -38), (-55, -28), (-51, -42), ("soft words", -38)])
def test_a_usual_talker_after_a_faint_noise_opens_with_no_blast(run_dir, lead, db, history):  # noqa: F811
    """The review's: the first 0.1 s was 9 to 13 dB over the clip, half of its samples past the knee."""
    rx, ln, *_ = rig(run_dir, want=[KEY])
    taught(rx, history)
    e = talk(0.7, -50, seed=6) if lead == "soft words" else faint_noise(0.7, lead)
    y, z, _at = streamed(rx, ln, 1, np.concatenate([e, talk(3.0, db, seed=81)]))
    assert rx.counts["announced_faint"] == 1 and len(y) == len(z)
    assert loudest(y) - loudest(z) < 3.0 and np.mean(np.abs(y[5600:7200]) > 0.6) < 0.12
    assert rms_db(y, 0.7, 0.9) - rms_db(z, 0.7, 0.9) < 8.0 and abs(rms_db(y, 1.7, 3.7) - rms_db(z, 1.7, 3.7)) < 3.0


@pytest.mark.parametrize("db", [-48, -51, -54])
def test_a_steady_noise_before_the_first_word_is_not_lifted(db):
    x = np.concatenate([faint_noise(1.0, db), talk(2.0, -38, seed=83)]) / 32768.0
    y, usual = (np.concatenate([v(x[i:i + 1440]) for i in range(0, len(x), 1440)])
                for v in (livep25.LowVoice(10 ** (22 / 20)), P25Voice(10 ** (22 / 20))))
    assert np.allclose(y[:7000], usual[:7000])


def test_a_low_talker_with_short_loud_blocks_is_capped_before_they_play():
    v = livep25.LowVoice(10 ** (22 / 20))
    x = np.concatenate([talk(1.0, -53, seed=84), a_sound("tone", 60, -20) * 32768.0, talk(1.0, -53, seed=85)]) / 32768.0
    v.prime(x[:4000])
    y = np.concatenate([v(x[i:i + 1440]) for i in range(0, len(x), 1440)])
    e = 10 * np.log10((y[:len(y) // 160 * 160].reshape(-1, 160) ** 2).mean(axis=1) + 1e-12)
    assert e.max() < livep25.TARGET_DB + livep25.PEAK_DB + 1.0


@pytest.mark.parametrize("word,gap", [(0.3, 0.7), (1.0, 2.0)])
def test_noise_in_a_pause_never_brings_the_lift_back(run_dir, word, gap):  # noqa: F811
    rx, ln, *_ = rig(run_dir, want=[KEY])
    taught(rx, "usual")
    x = np.concatenate([quiet(0.7), talk(word, -38, seed=7), quiet(gap), talk(2.0, -38, seed=57)])
    y, z, _at = streamed(rx, ln, 1, x + faint_noise(len(x) / 8000, -54)[:len(x)])
    p = 0.7 + word
    assert rx.counts["announced_faint"] == 1
    for a, b in ((p + 0.1, p + gap - 0.05), (p + gap, p + gap + 0.1), (p + gap, p + gap + 1.0)):
        assert rms_db(y, a, b) - rms_db(z, a, b) < 4.0, (a, b)


def test_a_stream_offered_again_in_a_silence_gets_no_lift():
    v = livep25.LowVoice(10 ** (22 / 20))
    v.prime(quiet(0.18) / 32768.0)
    x = np.concatenate([quiet(0.18), talk(1.0, -38, seed=8)]) / 32768.0
    y = np.concatenate([v(x[i:i + 1440]) for i in range(0, len(x), 1440)])
    u = P25Voice(10 ** (22 / 20))
    u.prime(x[:1440])
    w = np.concatenate([u(x[i:i + 1440]) for i in range(0, len(x), 1440)])
    assert loudest(y) - loudest(w) < 3.0


def swaying(secs: float, db: float, by: float, seed: int = 1) -> np.ndarray:
    """A sound whose 20 ms blocks sway by +-`by` dB: an even voice, an engine."""
    rng, n = np.random.default_rng(seed), int(secs * 50)
    lv = np.repeat(db + rng.uniform(-by, by, n), 160)
    return rng.standard_normal(len(lv)) * 10 ** (lv / 20)


def gain_steps(v, x: np.ndarray, n: int = 1440) -> np.ndarray:
    """The gain at each block's end, dB, less the one before."""
    v.prime(x[:4000])
    g = 20 * np.log10(np.concatenate([v.gains(x[i:i + n]) for i in range(0, len(x), n)]))
    return np.diff(g[159::160])


@pytest.mark.parametrize("gain_db", [22, 12])
@pytest.mark.parametrize("by", [1.0, 1.5, 2.0, 3.0, 4.0])
def test_the_lift_comes_up_in_small_steps_and_does_not_flip(by, gain_db):
    """The review's: an even voice or a fluttering engine switched it on and off, up to 25 dB in one block."""
    for seed in range(4):
        d = gain_steps(livep25.LowVoice(10 ** (gain_db / 20), 0.0, 3.0), swaying(12.0, -52, by, seed))
        assert d.max() < livep25.LIFT_DB + 0.5 and np.sum(np.abs(d) > 6.0) == 0 and np.sum(d > 2.5) < 12


def test_a_low_talker_with_an_even_voice_is_up_within_a_second_or_so():
    late = []
    for seed in range(8):
        x = swaying(3.0, -52, 2.0, seed)
        v = livep25.LowVoice(10 ** (12 / 20), 0.0, 3.0)
        v.prime(x[:4000])
        y = np.concatenate([v(x[i:i + 1440]) for i in range(0, len(x), 1440)])
        late.append(rms_db(y, 1.2, 2.0) - livep25.TARGET_DB)
    assert np.median(late) > -3.0, late


@pytest.mark.parametrize("n", [161, 320, 1111, 1440, 2000])
def test_a_low_talkers_gain_is_smooth_however_the_audio_is_cut(n):
    x = talk(4.0, -53, seed=86) / 32768.0
    d = gain_steps(livep25.LowVoice(10 ** (12 / 20), 0.0, 3.0), x, n)
    assert np.abs(d).max() < 3.5


def test_a_peak_in_a_leftover_of_a_few_samples_does_not_pull_the_gain_down():
    x = talk(2.0, -53, seed=88) / 32768.0
    g = []
    for peak in (0.0, 0.1):
        v = livep25.LowVoice(10 ** (12 / 20), 0.0, 3.0)
        v.prime(x[:4000])
        for i in range(0, 8000, 1600):
            v.gains(x[i:i + 1600])
        y = x[8000:8162].copy()
        y[-1] = peak                                                    # (two samples past the block)
        g.append(v.gains(y)[-1])
    assert abs(20 * np.log10(g[1] / g[0])) < 1.0


def test_the_lift_goes_to_the_talkgroups_own_level():
    x = talk(3.0, -53, seed=87) / 32768.0
    y = []
    for offset in (0.0, -5.0):
        v = livep25.LowVoice(10 ** (17 / 20), offset)
        v.prime(x[:4000])
        y.append(np.concatenate([v(x[i:i + 1440]) for i in range(0, len(x), 1440)]))
    assert rms_db(y[0], 1, 3) - rms_db(y[1], 1, 3) == pytest.approx(5.0, abs=1.0)


def test_a_murmur_under_the_faintest_level_gets_no_lift():
    """(a stream offered again in a pause: all it has is the room behind the microphone)"""
    x = talk(1.0, -72, seed=9) / 32768.0
    v = livep25.LowVoice(10 ** (22 / 20))
    v.prime(x[:1440])
    y = np.concatenate([v(x[i:i + 1440]) for i in range(0, len(x), 1440)])
    assert rms_db(y, 0, 1) - rms_db(x, 0, 1) < 24.0


def test_a_low_talker_teaches_the_talkgroup_nothing(run_dir):  # noqa: F811
    """(its usual talkers would open too loud)"""
    rx, *_ = rig(run_dir, want=[KEY])
    taught(rx, "usual")
    was = rx.gains.mean(KEY, "p25", livep25.SPREAD_DB)[0]
    for n in range(8):
        rx.learn(COUNTY, 101, f"low{n}", np.repeat(talk(3.0, -53, seed=n) / 32768.0, 2), 10 ** (37 / 20))
    assert rx.gains.mean(KEY, "p25", livep25.SPREAD_DB)[0] == pytest.approx(was, rel=0.01)


def test_a_faint_kerchunk_hiss_and_an_encrypted_call_still_start_nothing(run_dir):  # noqa: F811
    rx, ln, *_ = rig(run_dir, want=[KEY])
    for n, x in enumerate((said_in(quiet(1.0), 0.2, 280, -48.0), quiet(4.0, 32768 * 10 ** (-60 / 20)), quiet(4.0)), 1):
        feed(rx, [d_start(sid=A_HI | n, k=n), *blocks(A_HI | n, x), d_end(A_HI | n, len(x))])
    assert ln._streams == {} and rx.counts["never_announced"] == 3 and rx.counts["never_faint"] == 1


def test_a_usual_talker_never_opens_at_a_gain_of_its_own(run_dir, monkeypatch):  # noqa: F811
    rx, ln, *_ = rig(run_dir, want=[KEY])
    taught(rx, "usual")
    made = []
    monkeypatch.setattr(livep25, "LowVoice", lambda *a: made.append(a))
    feed(rx, [d_start(), *blocks(S, talk(2.0, -38, seed=82))])
    assert not made and rx.counts["announced"] == 1 and rx.counts["announced_faint"] == 0


def test_the_hourly_line_tells_faint_from_silent(run_dir):  # noqa: F811
    rx, ln, *_ = rig(run_dir, want=[KEY])
    said, rx.log = [], lambda m: said.append(m)
    for n, x in enumerate((talk(2.0, -52, seed=3), quiet(1.0), said_in(quiet(1.0), 0.2, 100, -48.0)), 1):
        feed(rx, [d_start(sid=A_HI | n, k=n), *blocks(A_HI | n, x), d_end(A_HI | n, len(x))])
    rx.report()
    assert "1 streams announced (1 on faint sound), 2 never announced (1 with a little sound, the rest silent)" in said[-1]


def test_a_transmission_not_announced_says_how_loud_it_was_and_how_much_of_it_came(run_dir):  # noqa: F811
    """#1598: one with clear voice in its recording never went live, and nothing told a faint one from lost audio."""
    clock = [1000.0]
    rx, ln, *_ = rig(run_dir, want=[KEY])
    rx.mono = lambda: clock[0]
    said, rx.log = [], lambda m: said.append(m)

    def one(n, x, keep=None):
        b = blocks(A_HI | n, x)
        feed(rx, [d_start(sid=A_HI | n, k=n), *(b if keep is None else b[:keep]), d_end(A_HI | n, len(x))])
        rx._flush_notes()
        clock[0] += livep25.LATE_LOG_S + 1
        out, said[:] = [m for m in said if "not announced" in m], []
        return out
    (faint,) = one(1, said_in(quiet(3.0), 0.5, 280, -48.0))
    assert "a transmission of 3.0 s not announced: 3.0 s of it came, loudest -4" in faint
    assert "0.00 s over -45" in faint and "s over -56" in faint and "0.00 s over -56" not in faint
    (lost,) = one(2, talk(3.0, -30, seed=5), keep=0)                # loud, but none of it arrived
    assert lost.endswith("3.0 s not announced: 0.0 s of it came")
    assert one(3, quiet(0.6)) == []                                 # a kerchunk: nothing to say
    assert one(4, talk(2.0, -38, seed=6)) == []                     # went live
    assert rx.counts["announced"] == 1
    # one the tap itself stopped sending (encrypted, not wanted any more): its audio wasn't lost
    for n, reason in ((5, 1), (6, 2)):
        feed(rx, [d_start(sid=A_HI | n, k=n), d_end(A_HI | n, 24000, reason)])
    # joined 5 s in: what came is measured against what could have come
    feed(rx, [d_start(sid=A_HI | 7, k=7, offset=40000), *blocks(A_HI | 7, quiet(1.5), at=40000), d_end(A_HI | 7, 52000)])
    rx._flush_notes()
    (joined,) = [m for m in said if "not announced" in m]
    assert "1.5 s not announced: 1.5 s of it came, silent" in joined
    assert rx.counts["never_announced"] == 6
    assert "307" not in faint + lost and str(KEY) not in faint + lost


def test_the_loudest_block_counts_a_short_last_one_and_the_level_judged():
    x = np.concatenate([quiet(0.18), np.full(80, 3277, "<i2")])
    assert livep25.loudest(x) == pytest.approx(0.1, rel=0.01) and livep25.loudest(x[:0]) == 0.0
    assert livep25.voiced(x[-80:]) == 80 and livep25.loudest(x[-80:]) >= livep25._VOICE
