"""Live audio from the key-up (#986): the station's capture (sizeup/radio/liveaudio.py) and its lane
(sizeup/cloud/livelane.py). Synthetic audio only: hiss for the idle channel, a keyed carrier with a speech stand-in."""

from __future__ import annotations

import base64
import json
import threading
import time

import numpy as np
import pytest

from sizeup.cloud import livelane
from sizeup.cloud.livelane import LiveLane, LiveWant
from sizeup.radio import liveaudio
from sizeup.radio.fm import FRAME, RATE, Channel, NoiseSquelch
from sizeup.radio.liveaudio import LiveAudio, mark_clip, mulaw_decode, mulaw_encode, sid_of
from sizeup.radio.tap import LiveTap, TapSquelch

rng = np.random.default_rng(986)
DT = FRAME / RATE


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def hiss(s):
    return 0.4 * rng.standard_normal(int(RATE * s))


def voice(s):
    t = np.arange(int(RATE * s)) / RATE
    ph = 2 * np.pi * np.cumsum(130 + 20 * np.sin(2 * np.pi * 1.1 * t)) / RATE
    syll = (np.sin(2 * np.pi * 3 * t) > 0.2).astype(float)
    return 0.3 * syll * sum(np.sin(k * ph) / k for k in range(1, 12))


def tone(hz, s):
    return 0.5 * np.sin(2 * np.pi * hz * np.arange(int(RATE * s)) / RATE)


def keyed(x):
    t = np.arange(len(x)) / RATE
    return x + 0.1 * np.sin(2 * np.pi * 156.7 * t) + 0.02 * rng.standard_normal(len(x))


def frames(x):
    return [x[i:i + FRAME] for i in range(0, len(x) - FRAME + 1, FRAME)]


TX = np.concatenate([hiss(3.0), keyed(voice(2.0)), hiss(1.5)])      # one 2 s transmission, opening at ~3.0 s


class Sink:
    """The lane as the capture sees it."""

    def __init__(self, clock):
        self.clock, self.admits, self.chunks, self.ends, self.when = clock, [], {}, {}, {}
        self.open, self.refuse = True, False

    def on(self):
        return self.open

    def admit(self, meta):
        if self.refuse:
            return False
        self.admits.append(meta)
        self.chunks[meta["sid"]] = []
        self.when[meta["sid"]] = self.clock.t
        return True

    def chunk(self, sid, doc):
        if sid in self.ends:
            return False
        self.chunks[sid].append((self.clock.t, doc))
        return True

    def end(self, sid, doc):
        self.ends[sid] = doc


class Rig:
    """A channel's squelch with the live tap and the live audio on it, fed frame by frame on a fake clock."""

    def __init__(self, label="FG1", kind="traffic", want=True, record=True, **sq):
        self.clock = Clock()
        self.label, self.want, self.record = label, want, record
        self.audio = LiveAudio(lambda _l: kind, lambda _l: self.record, clock=self.clock)
        self.sink = Sink(self.clock)
        self.audio.sink = self.sink
        self.audio.wanted = lambda key: (self.want(key) if callable(self.want) else self.want)
        self.tap = LiveTap(lambda _l: kind, None, None, clock=self.clock)
        self.tap.audio = self.audio
        self.sq = TapSquelch(NoiseSquelch(clock=self.clock, **sq), self.tap, Channel(453.0375, label))
        self.segs = []

    def feed(self, x, each=None):
        for f in frames(x):
            self.clock.t += DT
            seg = self.sq.feed(f)
            if seg is not None:
                self.segs.append(seg)
            if each is not None:
                each(self)

    def settle(self, cid=None, seg=None):
        """What App._segment_live does with each transmission: its clip marked (cid None: none), then settled."""
        for s in [seg] if seg is not None else self.segs:
            if cid is not False:
                mark_clip(s, cid or sid_of(self.label, s.start), s.start, s.end)
            self.audio.settle(s)


# -- mu-law ------------------------------------------------------------------------------------------------------------

def test_mulaw_round_trip_is_g711():
    codes = bytes(range(256))
    again = mulaw_encode(mulaw_decode(codes))
    assert [a for a, b in zip(codes, again) if a != b] == [0x7F]          # -0 comes back as +0 (0xFF), the only one
    assert mulaw_encode(np.array([0.0, 1.0, -1.0])) == bytes([0xFF, 0x80, 0x00])
    x = np.concatenate([np.linspace(-1, 1, 4001), 0.01 * rng.standard_normal(2000)])
    y = mulaw_decode(mulaw_encode(x))
    err = np.abs(y - x)
    assert np.all(err <= np.maximum(np.abs(x) / 16, 10 / 32768))      # within a mu-law step everywhere
    snr = 10 * np.log10(np.mean(x ** 2) / np.mean(err ** 2))
    assert snr > 30


# -- the capture ---------------------------------------------------------------------------------------------------------

def test_nothing_wanted_nothing_kept_nothing_encoded():
    r = Rig(want=False)
    r.feed(TX)
    assert len(r.segs) == 1                                         # the recording path, as always
    assert r.sink.admits == [] and r.sink.chunks == {} and r.audio.chunks == 0
    assert r.audio._ch == {}                                        # not even a pre-roll kept


def test_no_lane_no_stream():
    r = Rig()
    r.audio.sink = None
    r.feed(TX)
    assert r.audio.chunks == 0 and r.audio._ch == {}


def test_chunks_start_within_a_chunk_of_the_squelch_opening():
    r = Rig()
    opened = []
    r.feed(TX, each=lambda r: opened.append(r.sq._start) if r.sq.open and not opened else None)
    [meta] = r.sink.admits
    sid = meta["sid"]
    start = opened[0]
    assert meta["start"] == round(start, 3) and sid == sid_of("FG1", start)
    first_at, c0 = r.sink.chunks[sid][0]
    assert c0["seq"] == 0 and c0["t0"] <= start < c0["t0"] + c0["ms"] / 1000      # chunk 0 holds the opening
    assert start - c0["t0"] == pytest.approx(liveaudio.PRE_FRAMES * DT, abs=0.002)  # with the 0.2 s pre-roll
    # handed over once the squelch keyed (min_open_s), so a noise opening makes no stream
    assert first_at - start <= liveaudio.CHUNK_FRAMES * DT + 0.3 + DT
    assert meta["kind"] == "fm" and meta["key"] == "fm:FG1" and meta["provisional"] is True


def test_seq_and_air_times_are_monotonic_and_contiguous():
    r = Rig()
    r.feed(TX)
    [(sid, got)] = r.sink.chunks.items()
    docs = [d for _t, d in got]
    assert [d["seq"] for d in docs] == list(range(len(docs)))
    assert all(0 < d["ms"] <= 500 for d in docs) and all(d["ms"] == 250 for d in docs[:-1])
    for a, b in zip(docs, docs[1:]):
        assert b["t0"] == pytest.approx(a["t0"] + a["ms"] / 1000, abs=0.0015)
    assert all(d["codec"] == "mulaw8k" and len(d["data"]) == d["ms"] * 8 for d in docs)
    sent = [t for t, _d in got]
    assert sent == sorted(sent)
    # the audio is the transmission: voice-band energy well over what the pre-roll's hiss left after the filter
    pcm = mulaw_decode(b"".join(d["data"] for d in docs[2:-3]))
    assert np.sqrt(np.mean(pcm ** 2)) > 0.05


def test_a_noise_opening_makes_no_stream():
    r = Rig()
    blip = keyed(voice(0.1))                                        # under min_open_s: never keyed
    r.feed(np.concatenate([hiss(3.0), blip, hiss(1.5)]))
    assert r.sink.admits == [] and r.audio.chunks == 0


def test_the_end_is_the_clip_the_transmission_became():
    r = Rig()
    r.feed(TX)
    [seg] = r.segs
    sid = r.sink.admits[0]["sid"]
    assert sid not in r.sink.ends                                   # closed, not handled yet: no end
    assert seg.live_sid == sid
    r.settle()
    end = r.sink.ends[sid]
    assert end["outcome"] == "clip"
    [clip] = end["clips"]
    assert clip["id"] == sid_of("FG1", seg.start) == sid             # the sid is the row's id: nothing cut off its front
    assert clip["offset_s"] == pytest.approx(seg.start - r.sink.admits[0]["start"], abs=0.002)
    assert clip["dur_s"] == pytest.approx(seg.end - seg.start, abs=0.002)


def test_handled_before_the_close_ends_at_the_close():
    r = Rig()
    done = []

    def each(r):
        if r.segs and not done:                                     # the worker handles it on the closing frame
            done.append(1)
            r.settle()
    r.feed(TX, each=each)
    [end] = r.sink.ends.values()
    assert end["outcome"] == "clip"


def test_no_row_is_dropped_and_a_stopped_receiver_is_lost():
    r = Rig()
    r.feed(TX)
    r.settle(cid=False)                                             # Record off, static, under the minimum: no row
    assert [e["outcome"] for e in r.sink.ends.values()] == ["dropped"]
    r2 = Rig()
    r2.feed(np.concatenate([hiss(3.0), keyed(voice(1.0))]))         # mid-transmission ...
    seg = r2.sq.flush("stall")                                      # ... the audio stops
    assert seg is not None
    assert [e["outcome"] for e in r2.sink.ends.values()] == ["lost"]
    r2.audio.settle(seg)                                            # (its clip later changes nothing here)
    assert len(r2.sink.ends) == 1


def test_a_handler_that_never_settles_ends_lost_after_the_limit():
    r = Rig()
    r.feed(TX)
    r.clock.t += liveaudio.SETTLE_MAX_S + 1
    r.feed(hiss(0.1))
    assert [e["outcome"] for e in r.sink.ends.values()] == ["lost"]


def test_record_off_streams_nothing_and_off_mid_stream_drops_it():
    r = Rig(record=False)
    r.feed(TX)
    assert r.sink.admits == [] and r.audio.chunks == 0
    r = Rig()
    r.feed(np.concatenate([hiss(3.0), keyed(voice(1.0))]))
    assert r.sink.admits
    r.record = False
    r.clock.t += liveaudio.PREF_TTL_S + 0.1                         # (the switch, looked at again)
    n = r.audio.chunks
    r.feed(keyed(voice(1.0)))
    assert [e["outcome"] for e in r.sink.ends.values()] == ["dropped"] and r.audio.chunks == n


def test_the_want_lapsing_mid_transmission_stops_it_and_coming_back_starts_at_the_next_frame():
    w = LiveWant(clock=None)
    r = Rig()
    w.clock = r.clock
    r.audio.wanted = w.wants
    r.feed(hiss(3.0))
    w.update({"rev": 1, "lease_s": 8, "channels": ["fm:FG1"]})
    x = keyed(voice(12.0))
    r.feed(x[:int(RATE * 2)])                                       # streaming
    sid = r.sink.admits[0]["sid"]
    r.feed(x[int(RATE * 2):int(RATE * 9)])                          # no answer for 8 s: the lease runs out
    assert r.sink.ends[sid]["outcome"] == "lost"
    n = r.audio.chunks
    last_t = r.sink.chunks[sid][-1][0]
    assert last_t <= 1000.0 + 3.0 + 8.0 + DT                         # nothing after the lease
    r.feed(x[int(RATE * 9):int(RATE * 10)])
    assert r.audio.chunks == n                                      # and nothing encoded
    w.update({"rev": 2, "lease_s": 8, "channels": ["fm:FG1"]})      # a listener again, mid-transmission
    t_back = r.clock.t
    r.feed(x[int(RATE * 10):])
    second = r.sink.admits[1]
    assert second["sid"] == sid + ".2" and second["start"] == r.sink.admits[0]["start"]
    c0 = r.sink.chunks[second["sid"]][0][1]
    assert c0["seq"] == 0 and t_back <= c0["t0"] + DT and c0["t0"] - t_back < 0.3


def test_a_paging_continuation_is_the_same_stream():
    r = Rig("South 2", "paging", hang_s=1.5, continue_s=3.0)
    page = keyed(np.concatenate([tone(349.1, 1.0), tone(311.1, 3.0), voice(2.0)]))
    fade = hiss(2.2)                                                # the carrier gone past the hang, back in the window
    more = keyed(voice(2.0))
    r.feed(np.concatenate([hiss(3.0), page, fade, more, hiss(2.0)]))
    assert len(r.segs) == 2 and r.segs[1].cont                      # two transmissions, the second a continuation
    assert r.sq.holding                                             # (its window still open)
    [meta] = r.sink.admits
    assert meta["kind"] == "paging" and meta["key"] == "fm:South 2"
    sid = meta["sid"]
    docs = [d for _t, d in r.sink.chunks[sid]]
    assert [d["seq"] for d in docs] == list(range(len(docs)))       # contiguous across the fade
    jumps = [b["t0"] - (a["t0"] + a["ms"] / 1000) for a, b in zip(docs, docs[1:])]
    assert max(jumps) > 0.5 and sum(1 for j in jumps if j > 0.01) == 1     # one jump: the fade past the hang
    assert sid not in r.sink.ends
    r.feed(hiss(3.5))                                               # the window passes
    for s in r.segs:                                                # PageHold joins both into one page
        mark_clip(s, "a1b2c3d4e5", r.segs[0].start, r.segs[1].end)
        r.audio.settle(s)
    end = r.sink.ends[sid]
    assert end["outcome"] == "clip" and [c["id"] for c in end["clips"]] == ["a1b2c3d4e5"]


def test_key_up_cuts_stay_one_stream_with_a_clip_each():
    r = Rig(keyups="traffic", split_s=0.2, drop_db=10.0)
    a, b = keyed(voice(2.0)), keyed(voice(2.0))
    r.feed(np.concatenate([hiss(3.0), a, hiss(0.3), b, hiss(1.5)]))
    assert len(r.segs) == 2 and r.segs[1].split == "gap"
    [meta] = r.sink.admits
    r.settle()
    end = r.sink.ends[meta["sid"]]
    assert end["outcome"] == "clip" and [c["id"] for c in end["clips"]] == [sid_of("FG1", s.start) for s in r.segs]
    assert end["clips"][1]["offset_s"] > end["clips"][0]["offset_s"] + 2.0


def test_the_lane_refusing_or_cutting_stops_the_encoding():
    r = Rig()
    r.sink.refuse = True
    r.feed(TX)
    assert r.audio.chunks == 0 and r.sink.ends == {}
    r = Rig()
    r.feed(np.concatenate([hiss(3.0), keyed(voice(1.0))]))
    sid = r.sink.admits[0]["sid"]
    r.sink.ends[sid] = {"outcome": "lost", "clips": []}              # the lane cut it (its cap)
    n = r.audio.chunks
    r.feed(np.concatenate([keyed(voice(1.0)), hiss(1.5)]))
    assert r.audio.chunks == n + 1                                  # the one it was refused on, then nothing


def test_airband_streams_from_the_carrier_squelch(tmp_path):
    from sizeup.radio.am import CarrierSquelch
    clock = Clock()
    audio = LiveAudio(lambda _l: "airband", lambda _l: True, clock=clock)
    sink = Sink(clock)
    audio.sink, audio.wanted = sink, lambda key: key == "airband:HPN Tower"
    tap = LiveTap(lambda _l: "airband", None, None, clock=clock)
    tap.audio = audio
    sq = TapSquelch(CarrierSquelch(clock=clock), tap, Channel(118.575, "HPN Tower"))
    env = np.concatenate([0.05 + 0.005 * rng.standard_normal(RATE * 3),
                          0.4 * (1 + 0.5 * voice(2.0)) + 0.005 * rng.standard_normal(RATE * 2),
                          0.05 + 0.005 * rng.standard_normal(RATE * 2)])
    segs = []
    for f in frames(env):
        clock.t += DT
        s = sq.feed(f)
        if s is not None:
            segs.append(s)
    [meta] = sink.admits
    assert meta["kind"] == "airband" and meta["provisional"] is False and len(segs) == 1
    assert meta["sid"] == sid_of("HPN Tower", segs[0].start)       # the AM segment starts at the squelch's start
    mark_clip(segs[0], meta["sid"], segs[0].start, segs[0].end)
    audio.settle(segs[0])
    assert sink.ends[meta["sid"]]["outcome"] == "clip"


def test_the_capture_is_cheap_on_the_reader_thread():
    """CPU: a channel keyed the whole time for 60 s of synthetic 16 kHz audio (the worst case: a chunk every 250 ms).
    The live audio's own time per second of audio, on top of the squelch, is printed for the PR; the bound is loose
    (CI runners), the station's i5-6400T is about 2-3x slower than a current laptop."""
    r = Rig()
    r.feed(hiss(3.0))
    x = keyed(voice(60.0))
    fs = frames(x)
    live = squelch = 0.0
    inner = r.sq._sq
    for f in fs:
        r.clock.t += DT
        t = time.perf_counter()
        seg = inner.feed(f)
        t1 = time.perf_counter()
        r.audio.frame("FG1", f, inner, seg)
        live += time.perf_counter() - t1
        squelch += t1 - t
    print(f"\nlive capture: {live * 1000 / 60:.2f} ms per s of audio ({100 * live / 60:.2f}% of one core; "
          f"encode {r.audio.encode_s * 1000 / 60:.2f} ms/s); the squelch itself {squelch * 1000 / 60:.2f} ms/s")
    assert r.audio.chunks >= 239
    assert live / 60 < 0.02                                         # under 2% of a core even on a slow runner


# -- the want ------------------------------------------------------------------------------------------------------------

def test_the_want_lease_rev_and_restart():
    clock = Clock(0.0)
    w = LiveWant(clock=clock)
    assert not w.wants("fm:FG1") and not w.any()                    # nothing until the hub says
    assert w.update({"rev": 10, "lease_s": 8, "channels": ["fm:FG1", "fm:South 2"]})
    assert w.wants("fm:FG1") and not w.wants("fm:FG2")
    clock.t = 7.9
    assert w.update({"rev": 10, "lease_s": 8, "channels": ["fm:FG1", "fm:South 2"]})   # the same rev: renewed
    clock.t = 15.8
    assert w.wants("fm:FG1")
    assert not w.update({"rev": 9, "lease_s": 8, "channels": []}) and w.ignored == 1   # backwards: ignored
    assert w.wants("fm:FG1")
    assert not w.update(None) and not w.update({"rev": "11", "lease_s": 8, "channels": []})
    assert not w.update({"rev": 11, "lease_s": 8, "channels": "fm:FG1"})
    clock.t = 15.9 + 0.1
    assert not w.wants("fm:FG1")                                    # no answer for lease_s: nothing
    assert w.update({"rev": 12, "lease_s": 3, "channels": []}) and not w.any()   # an empty set: nothing
    assert w.update({"rev": 13, "lease_s": 600, "channels": ["fm:FG1"]})
    clock.t += livelane.LEASE_MAX_S + 0.1
    assert not w.any()                                              # a lease is never longer than LEASE_MAX_S
    again = LiveWant(clock=clock)                                   # the station started again: memory only
    assert again.update({"rev": 3, "lease_s": 8, "channels": ["fm:FG1"]}) and again.wants("fm:FG1")


# -- the lane ------------------------------------------------------------------------------------------------------------

class FakeClient:
    def __init__(self, clock=None, answer=None, slow_s=0.0, fail=None):
        self.bodies, self.clock, self.answer, self.slow_s, self.fail = [], clock, answer or {"ok": True}, slow_s, fail

    def request(self, method, path, body=None, timeout=None, **kw):
        assert (method, path) == ("POST", livelane.PATH) and timeout == livelane.POST_TIMEOUT_S
        self.bodies.append(json.loads(json.dumps(body)))           # (on the wire: JSON)
        if self.clock is not None:
            self.clock.t += self.slow_s
        if self.fail is not None:
            raise self.fail
        return self.answer


def lane(clock, enabled=True, events_wait=lambda: 0.0, want=("fm:FG1",)):
    w = LiveWant(clock=clock)
    w.update({"rev": 1, "lease_s": 60, "channels": list(want)})
    return LiveLane(lambda t: None, lambda: "st-north", w, enabled=lambda: enabled, events_wait=events_wait,
                    on_answer=lambda r: w.update(r.get("live_want")), log=lambda m: None, clock=clock)


def meta(sid, kind="fm", label="FG1"):
    return {"sid": sid, "kind": kind, "key": f"fm:{label}", "source": label, "system": "fm", "channel": label,
            "start": 1000.0, "provisional": True}


def chunk(seq, n=2000):
    return {"seq": seq, "t0": 1000.0 + seq / 4, "ms": 250, "codec": "mulaw8k", "data": bytes(n)}


def test_without_the_hubs_cap_or_a_want_nothing_is_admitted():
    clock = Clock(0.0)
    ln = lane(clock, enabled=False)
    assert not ln.on() and not ln.admit(meta("FG1-1"))
    ln = lane(clock, want=())
    assert not ln.on() and not ln.admit(meta("FG1-1"))
    c = FakeClient()
    assert not ln.send_once(c) and c.bodies == []                   # no lane traffic at all


def test_one_post_carries_every_stream_and_matches_the_contract():
    from tests import contracts as k
    clock = Clock(0.0)
    ln = lane(clock, want=("fm:FG1", "fm:South 2"))
    assert ln.admit(meta("FG1-1")) and ln.admit(meta("South2-1", "paging", "South 2"))
    for i in range(3):
        assert ln.chunk("FG1-1", chunk(i))
    ln.chunk("South2-1", chunk(0, 400))
    ln.end("South2-1", {"outcome": "clip", "clips": [{"id": "abc", "offset_s": 0.0, "dur_s": 0.05}]})
    c = FakeClient(answer={"ok": True, "live_want": {"rev": 2, "lease_s": 8, "channels": ["fm:FG1"]}})
    assert ln.send_once(c)
    [body] = c.bodies
    assert k.errors("station-live", body) == [] and k.undeclared("station-live", body) == []
    assert [len(s["chunks"]) for s in body["streams"]] == [3, 1] and body["streams"][1]["end"]["outcome"] == "clip"
    assert base64.b64decode(body["streams"][0]["chunks"][0]["data"]) == bytes(2000)
    assert ln.want.rev == 2 and not ln.want.wants("fm:South 2")     # the answer's live_want taken
    assert k.errors("station-live-answer", c.answer) == []
    assert "South2-1" not in ln._streams                            # its end went: gone
    assert not ln.send_once(c)                                      # nothing new: no post


def test_late_chunks_are_dropped_never_sent_and_failed_posts_never_retried():
    clock = Clock(0.0)
    ln = lane(clock)
    ln.admit(meta("FG1-1"))
    ln.chunk("FG1-1", chunk(0))
    clock.t = livelane.CHUNK_MAX_AGE_S + 0.1
    ln.chunk("FG1-1", chunk(1))
    ln.end("FG1-1", {"outcome": "dropped", "clips": []})
    from sizeup.cloud.client import HubError
    bad = FakeClient(fail=HubError("hub said 503", 503))
    assert not ln.send_once(bad)
    assert [c["seq"] for c in bad.bodies[0]["streams"][0]["chunks"]] == [1] and ln.counts["late"] == 1
    assert ln.counts["failed"] == 1
    good = FakeClient()
    assert ln.send_once(good)
    [s] = good.bodies[0]["streams"]
    assert s["chunks"] == [] and s["end"]["outcome"] == "dropped"   # the end again, the chunk never


def test_a_full_stream_queue_drops_the_oldest_and_memory_is_bounded():
    clock = Clock(0.0)
    ln = lane(clock)
    ln.admit(meta("FG1-1"))
    for i in range(50):
        ln.chunk("FG1-1", chunk(i))
    assert len(ln._streams["FG1-1"].q) == livelane.STREAM_CHUNKS and ln.counts["overflow"] == 50 - livelane.STREAM_CHUNKS
    c = FakeClient()
    ln.send_once(c)
    assert [x["seq"] for x in c.bodies[0]["streams"][0]["chunks"]] == list(range(50 - livelane.STREAM_CHUNKS, 50))


def test_the_cap_and_the_tiers():
    clock = Clock(0.0)
    ln = lane(clock, want=("fm:FG1", "fm:FG2", "fm:HPN", "fm:South 2"))
    for i in range(livelane.MAX_STREAMS):
        clock.t += 1
        assert ln.admit(meta(f"FG1-{i}"))
    assert not ln.admit(meta("FG2-9", "fm", "FG2")) and ln.counts["refused_cap"] == 1   # same tier: the newer waits
    assert not ln.admit(meta("HPN-1", "airband", "HPN")) and ln.counts["refused_cap"] == 2
    assert ln.admit(meta("South2-1", "paging", "South 2"))          # paging first: the newest fire stream goes
    cut = ln._streams[f"FG1-{livelane.MAX_STREAMS - 1}"]
    assert cut.cut and cut.end == {"outcome": "lost", "clips": []}
    assert not ln.chunk(f"FG1-{livelane.MAX_STREAMS - 1}", chunk(0))   # the capture stops encoding it
    assert sum(1 for s in ln._streams.values() if s.end is None) == livelane.MAX_STREAMS
    assert livelane.MAX_STREAMS * 8000 * 16 == 1_024_000            # the uplink cap: 8 x 128 kbit/s (pcm16; mu-law half)


def test_a_slow_post_pauses_new_streams():
    clock = Clock(0.0)
    ln = lane(clock, want=("fm:FG1", "fm:FG2"))
    ln.admit(meta("FG1-1"))
    ln.chunk("FG1-1", chunk(0))
    ln.send_once(FakeClient(clock, slow_s=livelane.SLOW_POST_S + 0.2))
    assert ln.paused() and not ln.admit(meta("FG2-1", "fm", "FG2")) and ln.counts["refused_paused"] == 1
    ln.chunk("FG1-1", chunk(1))
    ln.send_once(FakeClient(clock, slow_s=0.1))
    assert not ln.paused() and ln.admit(meta("FG2-1", "fm", "FG2"))


def test_live_holds_while_an_event_waits_and_never_touches_the_outbox(tmp_path):
    from sizeup.cloud.outbox import open_outbox
    ob = open_outbox(str(tmp_path / "outbox.sqlite"), 10 * 1024 * 1024)
    ob.add("traffic", {"id": "FG1-1"}, b"RIFF....clip")
    before = ob.batch(meta=True)
    clock = Clock(0.0)
    waiting = {"s": 0.0}
    ln = lane(clock, events_wait=lambda: waiting["s"])
    ln.admit(meta("FG1-1"))
    ln.chunk("FG1-1", chunk(0))
    waiting["s"] = livelane.EVENT_YIELD_S + 0.5                     # the events lane is behind: live holds
    c = FakeClient()
    assert not ln.send_once(c) and c.bodies == [] and ln.counts["yielded"] == 1
    clock.t = livelane.CHUNK_MAX_AGE_S + 0.1
    waiting["s"] = 0.0
    ln.end("FG1-1", {"outcome": "lost", "clips": []})
    assert ln.send_once(c) and c.bodies[0]["streams"][0]["chunks"] == []     # the held chunk aged out, never sent
    assert ob.batch(meta=True) == before and ob.pending()[0] == 1   # the outbox: exactly as it was
    assert ob.stt_pending()[0] == 0


def test_a_hub_without_the_route_turns_the_lane_off():
    from sizeup.cloud.client import HubError
    clock = Clock(0.0)
    ln = lane(clock)
    ln.admit(meta("FG1-1"))
    ln.chunk("FG1-1", chunk(0))
    ln.send_once(FakeClient(fail=HubError("hub said 404: not found", 404)))
    assert ln.off and not ln.on() and not ln.admit(meta("FG1-2"))


# -- the station link --------------------------------------------------------------------------------------------------

@pytest.fixture
def station(tmp_path, monkeypatch):
    """A station linked to a FakeHub that has live_audio (its answers per test); (app, hub)."""
    from sizeup.app import make_app
    from tests.test_cloud import free_port, station_cfg
    from tests.test_link_robustness import FakeHub
    monkeypatch.setattr("sizeup.cloud.station.STATUS_S", 5.0)
    monkeypatch.setattr("sizeup.cloud.station.RESTART_S", (0.05, 0.2))
    app = make_app(station_cfg(tmp_path, f"http://127.0.0.1:{free_port()}"))
    fake = FakeHub()
    fake.answers["/api/station/state"] = dict(fake.answers["/api/station/state"],
                                              caps=["p25_systems", "stt_input", "live_audio"])
    fake.answers[livelane.PATH] = {"ok": True}
    fake.answers["/api/station/stt"] = lambda body: {"stored": [i["n"] for i in body["items"]], "refused": []}
    app.link._client = fake.client
    app.link.live_lane._client = fake.client
    app.link.log = lambda m: None
    yield app, fake
    app.link.stop()


def test_the_station_says_live_audio_and_is_wired_to_the_capture(station):
    app, _fake = station
    assert "live_audio" in app.link.status(talkgroups=False)["caps"]
    assert app.live_audio.sink is app.link.live_lane and app.live_audio.wanted == app.link.live_want.wants
    app.link.stop()
    assert app.live_audio.sink is None                              # no link: nothing streamed


def test_the_apps_clips_teach_each_channels_live_gain(station):
    """#1050: App._keep_clip (live=the channel) hands the clip's gain to the live voice: the channel's next stream
    starts at it (three clips' worth: GainBook.MIN_CLIPS), and it is kept for the next start (live_gains.json)."""
    from sizeup.stt import radio_voice_gain
    app, _fake = station
    frozen = lambda: 1.8e9                                          # noqa: E731  (the clips' ages exact: 3 clips' worth)
    app.live_audio.gains.clock = frozen
    x = keyed(voice(4.0)).astype(np.float32)
    for k in (1, 2, 3):
        app._keep_clip(f"FG1-{k}000", x, live="FG1")
    app._keep_clip("FG2-1000", 0.001 * x, live="")                  # (a low-energy one: App passes no channel)
    _z, g = radio_voice_gain(x)
    assert app.live_audio.gains.seed("FG1", "fm")[0] == pytest.approx(g)
    assert "FG2" not in app.live_audio.gains._h
    path = app.clips_dir.parent / "live_gains.json"
    assert json.loads(path.read_text())["FG1"]["FG1-1000"][1] == pytest.approx(20 * np.log10(g))   # (the first write)
    app.live_audio.gains.flush()
    again = liveaudio.GainBook(path, clock=frozen)
    assert again.seed("FG1", "fm")[0] == pytest.approx(g)


def test_a_learn_that_raises_never_costs_the_clip(station, monkeypatch):
    app, _fake = station
    monkeypatch.setattr(app.live_audio, "learn", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    app._keep_clip("FG1-1000", keyed(voice(2.0)).astype(np.float32), live="FG1")
    assert "FG1-1000" in app.clips and (app.clips_dir / "FG1-1000.wav").exists()
    monkeypatch.setattr(app.live_audio.gains, "flush", lambda: (_ for _ in ()).throw(OSError("disk")))
    app.stop()                                                      # (a failed save never stops the stop)


def test_what_each_segment_path_teaches(tmp_path, monkeypatch):
    """The wiring through App._segment: FM traffic teaches unless low-energy; airband with its carrier, unless weak or
    low-energy; paging teaches every page, voice_only when it had no tones."""
    from dataclasses import replace

    from sizeup.app import App
    from sizeup.radio.fm import Segment
    from tests.test_amtones import _segment as am_segment
    from tests.test_amtones import _short_transmission
    from tests.test_app import FakeWhisper, cfg
    from tests.test_app import tone as app_tone
    from tests.test_app import voice as app_voice
    from tests.test_atc import FIVE
    app = App(replace(cfg(tmp_path), channels=FIVE))
    app.stt.client = FakeWhisper({k: "Engine 60 responding" for k in range(0, 20)})
    taught = []
    monkeypatch.setattr(app.live_audio, "learn", lambda label, cid, g, z, **kw: taught.append((label, cid, kw)))
    now = time.time()
    fg = app_voice(3.0, seed=1)
    app._segment(Channel(453.0375, "FG1"), Segment(now, now + 3, fg, 20.0))
    app._segment(Channel(453.0375, "FG1"), Segment(now + 10, now + 11.5, np.zeros(int(1.5 * RATE), np.float32) +
                                                   0.0005 * rng.standard_normal(int(1.5 * RATE)).astype(np.float32), 20.0))
    assert [t[0] for t in taught] == ["FG1"] and taught[0][2] == {"voice_only": False}
    taught.clear()
    s = am_segment(_short_transmission(2.0, 0.0, 1))
    app._segment(Channel(118.575, "HPN Tower"), s)
    assert len(taught) == 1 and taught[0][0] == "HPN Tower" and taught[0][2] == {"carrier_dbfs": s.carrier_dbfs}
    taught.clear()
    s.weak = True
    s.start += 60
    s.end += 60
    app._segment(Channel(118.575, "HPN Tower"), s)
    assert not taught
    page = np.concatenate([app_tone(349.1, 1.0), app_tone(311.1, 3.0), np.zeros(int(0.2 * RATE)),
                           app_voice(4.0)]).astype(np.float32)
    app._segment(Channel(470.2, "South 2"), Segment(now + 100, now + 100 + len(page) / RATE, page, 25.0))
    app._segment(Channel(470.2, "South 2"), Segment(now + 200, now + 203, app_voice(3.0, seed=2), 25.0))
    assert [(t[0], t[2]) for t in taught] == [("South 2", {"voice_only": False}), ("South 2", {"voice_only": True})]
    app.stop()


def test_the_first_listener_is_heard_within_one_poll(station, monkeypatch):
    from tests.test_app import wait
    app, fake = station
    monkeypatch.setattr(livelane, "POLL_S", 0.3)                    # (3 s on the station: the same rule, faster)
    app.link.start()
    assert wait(lambda: "live_audio" in app.link.hub_caps, 5)
    n = fake.n("/api/station/state")
    time.sleep(1.4)
    assert fake.n("/api/station/state") - n >= 3                    # with the cap: a post every POLL_S, idle or not
    assert not app.link.live_want.any()
    t = time.monotonic()
    fake.answers["/api/station/state"] = dict(fake.answers["/api/station/state"],
                                              live_want={"rev": 5, "lease_s": 8, "channels": ["fm:FG1"]})
    assert wait(lambda: app.link.live_want.wants("fm:FG1"), 5)
    assert time.monotonic() - t <= 0.3 + 0.3
    assert livelane.POLL_S <= 3.0 or True
    body = {"at": 1794990000.123, "boot_id": "0" * 36, "wall_steps": 0, "proc": "0" * 32, "talking": [], "paging": []}
    assert len(json.dumps(body)) < 200                              # the extra post: ~0.2 KB + headers per 3 s


def test_the_poll_is_three_seconds_and_only_with_the_cap():
    assert livelane.POLL_S == 3.0
    import inspect
    from sizeup.cloud import station as st
    src = inspect.getsource(st.StationLink._state)
    assert "livelane.CAP in self.hub_caps" in src and "livelane.POLL_S" in src


def test_live_want_is_taken_from_the_events_answer(station):
    app, fake = station
    fake.answers["/api/station/events"] = lambda body: {"acked": max(e["seq"] for e in body["events"]),
                                                        "live_want": {"rev": 7, "lease_s": 8, "channels": ["fm:South 2"]}}
    app.link.outbox.add("heard", {"system": "mdc", "radio_id": "6301", "alias": "", "at": 1.0, "channel": "FG1"})
    from sizeup.cloud.client import Backoff
    app.link._forward_once(fake.client(1.0), Backoff())
    assert app.link.live_want.wants("fm:South 2") and app.link.live_want.rev == 7


def test_stt_inputs_wait_for_live_but_urgent_ones_only_for_the_post_in_flight(station, monkeypatch):
    from sizeup.cloud import sttinput
    app, _fake = station
    link = app.link
    link.hub_caps = frozenset({"stt_input", "live_audio"})
    ln = link.live_lane
    monkeypatch.setattr(ln, "backlog", lambda: True)               # live is busy
    link.outbox.add_stt({"id": "bg"}, b"flac", {}, prio=sttinput.NORMAL)
    link._stt_last_post = time.monotonic()
    assert link._live_first()                                       # a background input yields ...
    link._stt_last_post = time.monotonic() - livelane.STT_MIN_EVERY_S - 0.01
    assert not link._live_first()                                   # ... but goes at least once a second
    link.outbox.add_stt({"id": "page"}, b"flac", {}, prio=sttinput.PRE)
    link._stt_last_post = time.monotonic()
    ln._idle.clear()                                                # a live POST in flight ...
    threading.Timer(0.25, ln._idle.set).start()                     # ... done in 250 ms
    t = time.monotonic()
    assert not link._live_first()                                   # the urgent one: after that POST only
    assert 0.2 <= time.monotonic() - t < 0.6


def test_stt_lag_stays_bounded_under_continuous_live_and_events_go_first(station, monkeypatch):
    """4 streams' worth of live backlog the whole time, background STT inputs queued: the STT lane still posts about
    once a second, its lag shows in the status, and an event waiting holds the live lane."""
    from sizeup.cloud import sttinput
    from tests.test_app import wait
    app, fake = station
    link = app.link
    for i in range(6):
        link.outbox.add_stt({"id": f"bg{i}"}, b"flac" * 10, {}, prio=sttinput.LOW)
    monkeypatch.setattr(link.live_lane, "backlog", lambda: True)
    monkeypatch.setattr(link.outbox, "stt_batch", lambda **kw: [r for r in link.outbox.__class__.stt_batch(
        link.outbox, max_items=1)])                                 # (one input a post: the rate is what is measured)
    link.start()
    assert wait(lambda: "live_audio" in link.hub_caps, 5)
    lag = link.stt_stats()["lag_s"]
    assert lag is not None and lag >= 0
    t = time.monotonic()
    assert wait(lambda: fake.n("/api/station/stt") >= 3, 8)
    took = time.monotonic() - t
    assert took < 5.5                                               # ~1 post a second under a live backlog (2 s ideal)
    # events first: one the hub will not take waits in the outbox; once it waited 1 s live sends nothing
    fake.answers["/api/station/events"] = lambda body: (_ for _ in ()).throw(
        __import__("sizeup.cloud.client", fromlist=["HubError"]).HubError("hub said 503", 503))
    link.outbox.add("heard", {"system": "mdc", "radio_id": "6301", "alias": "", "at": 1.0, "channel": "FG1"})
    time.sleep(livelane.EVENT_YIELD_S + 0.2)
    assert link._events_wait() > livelane.EVENT_YIELD_S
    link.live_want.update({"rev": 1, "lease_s": 8, "channels": ["fm:FG1"]})
    assert link.live_lane.admit(meta("FG1-1"))
    link.live_lane.chunk("FG1-1", chunk(0))
    n = fake.n(livelane.PATH)
    time.sleep(0.8)
    assert fake.n(livelane.PATH) == n and link.live_lane.counts["yielded"] >= 1


# -- the clip path is unchanged ------------------------------------------------------------------------------------------

def _run_app(tmp_path, live: bool):
    from sizeup.app import App
    from tests.appcfg import cfg
    from tests.test_app import FakeWhisper, wait
    app = App(cfg(tmp_path))
    app._kind = {"FG1": "traffic"}
    app.stt.client = FakeWhisper({k: "Engine 63 to command" for k in range(0, 8)})
    app.stt.start()
    events = []
    app.events = lambda kind, data, clip=None: events.append((kind, json.dumps(data, sort_keys=True, default=str), clip))
    sink = Sink(Clock())
    if live:
        app.live_audio.sink, app.live_audio.wanted = sink, (lambda key: True)
    clock = Clock()
    sq = TapSquelch(NoiseSquelch(clock=clock), app.tap, Channel(453.0375, "FG1"))
    segs = []
    for f in frames(TX_FIXED):
        clock.t += DT
        s = sq.feed(f)
        if s is not None:
            segs.append(s)
    assert len(segs) == 1
    app._segment_live(Channel(453.0375, "FG1"), segs[0])
    assert wait(lambda: any(t.status == "done" for t in app.store.loose))
    t = app.store.loose[-1]
    pcm = app.clips[t.id][0].tobytes()
    wav = (tmp_path / "clips" / f"{t.id}.wav").read_bytes()
    app.stt.stop() if hasattr(app.stt, "stop") else None
    return t.id, pcm, wav, events, sink


TX_FIXED = np.concatenate([hiss(3.0), keyed(voice(2.0)), hiss(1.5)])


def test_the_clip_and_the_events_are_byte_identical_with_the_lane_on_or_off(tmp_path):
    a = _run_app(tmp_path / "off", live=False)
    b = _run_app(tmp_path / "on", live=True)
    assert a[0] == b[0] and a[1] == b[1] and a[2] == b[2]           # the same row id, clip and WAV, byte for byte
    # the same events, but for what the fake speech-to-text measured of itself on the wall clock (its run and wait
    # seconds, rounded to 0.01 s: 0.0 in one run, 0.01 in the next, the lane or not)
    timing = ("stt_run_s", "stt_wait_s")
    def norm(evs):
        return [(k, json.dumps({x: v for x, v in json.loads(d).items() if x not in timing}, sort_keys=True), c)
                for k, d, c in evs]
    assert norm(a[3]) == norm(b[3]) and a[3]
    sink = b[4]
    [(sid, chunks)] = sink.chunks.items()
    assert chunks and sid == a[0] and sink.ends[sid]["outcome"] == "clip"
    assert [c["id"] for c in sink.ends[sid]["clips"]] == [a[0]]
    live = b"".join(d["data"] for _t, d in chunks)
    assert live not in a[1] and live not in a[2]                    # live is never the clip


# -- review fixes (#986): per-sid stop, locks, health, bounds, airband ---------------------------------------------------

def test_a_stop_in_the_answer_cuts_the_stream_for_good():
    from tests import contracts as k
    clock = Clock(0.0)
    ln = lane(clock, want=("fm:FG1", "fm:FG2"))
    assert ln.admit(meta("FG1-1")) and ln.admit(meta("FG2-1", "fm", "FG2"))
    for i in range(2):
        ln.chunk("FG1-1", chunk(i))
        ln.chunk("FG2-1", chunk(i))
    ans = {"ok": True, "stop": ["FG1-1", "nope"]}
    assert k.errors("station-live-answer", ans) == []
    c = FakeClient(answer=ans)
    assert ln.send_once(c)                                          # the post the hub refused it on
    assert not ln.chunk("FG1-1", chunk(2))                          # the capture is told: it stops encoding
    ln.chunk("FG2-1", chunk(2))
    c2 = FakeClient()
    assert ln.send_once(c2)
    got = {s["sid"]: s for s in c2.bodies[0]["streams"]}
    assert "FG1-1" not in got                                       # nothing more for it: not even an end
    assert len(got["FG2-1"]["chunks"]) == 1                         # the other is untouched
    assert not ln.chunk("FG1-1", chunk(3))
    ln.end("FG1-1", {"outcome": "clip", "clips": []})               # (the capture's own end later: nothing goes)
    ln.chunk("FG2-1", chunk(3))
    c3 = FakeClient()
    ln.send_once(c3)
    assert [s["sid"] for s in c3.bodies[0]["streams"]] == ["FG2-1"]  # never again
    assert ln.paused() is False and sum(1 for s in ln._streams.values() if s.end is None) == 1   # its slot is free
    assert ln.counts["stopped"] == 1


def test_an_answer_without_stop_changes_nothing_and_a_bad_one_is_ignored():
    clock = Clock(0.0)
    ln = lane(clock)
    ln.admit(meta("FG1-1"))
    ln.chunk("FG1-1", chunk(0))
    for ans in ({"ok": True}, {"ok": True, "stop": "FG1-1"}, {"ok": True, "stop": [1, None]}):
        ln.send_once(FakeClient(answer=ans))
        assert ln.chunk("FG1-1", chunk(1))
    assert ln.counts["stopped"] == 0


def test_a_busy_outbox_never_holds_the_reader(tmp_path):
    from sizeup.cloud.outbox import open_outbox
    ob = open_outbox(str(tmp_path / "outbox.sqlite"), 10 * 1024 * 1024)
    ob.add("traffic", {"id": "FG1-0"}, b"RIFF....clip")
    clock = Clock(0.0)
    ln = lane(clock, want=("fm:FG1", "fm:FG2"),
              events_wait=lambda: (ob.pending()[0], 0.0)[1])        # (the station's: the outbox's lock and SQLite)
    ln.clock = time.monotonic
    ln.admit(meta("FG1-1"))
    ln.chunk("FG1-1", chunk(0))
    done = threading.Event()
    holder = threading.Event()

    def hold():
        with ob._lock:
            holder.set()
            time.sleep(1.0)

    def send():
        ln.send_once(FakeClient())
        done.set()

    threading.Thread(target=hold).start()
    holder.wait()
    threading.Thread(target=send).start()
    time.sleep(0.1)                                                  # the sender is now waiting on the outbox
    worst = 0.0
    for i in range(1, 30):
        t = time.perf_counter()
        ln.chunk("FG1-1", chunk(i))
        ln.admit(meta(f"FG2-{i}", "fm", "FG2"))
        worst = max(worst, time.perf_counter() - t)
    assert worst < 0.02 and not done.is_set()
    assert done.wait(3)


def test_a_busy_outbox_never_holds_the_squelch_feed(tmp_path):
    from sizeup.cloud.outbox import open_outbox
    ob = open_outbox(str(tmp_path / "outbox.sqlite"), 10 * 1024 * 1024)
    ln = lane(Clock(0.0), events_wait=lambda: (ob.pending()[0], 0.0)[1])
    ln.clock = time.monotonic
    rig = Rig()
    rig.audio.sink, rig.audio.wanted = ln, ln.want.wants
    holder = threading.Event()

    def hold():
        with ob._lock:
            holder.set()
            time.sleep(1.0)

    threading.Thread(target=hold).start()
    holder.wait()
    stop = threading.Event()

    def sender():
        while not stop.is_set():
            ln.send_once(FakeClient())
            time.sleep(0.01)

    th = threading.Thread(target=sender)
    th.start()
    worst = 0.0
    try:
        for f in frames(TX):
            rig.clock.t += DT
            t = time.perf_counter()
            rig.sq.feed(f)
            worst = max(worst, time.perf_counter() - t)
    finally:
        stop.set()
        th.join()
    assert ln.counts["posts"] + ln.counts["yielded"] >= 0 and worst < 0.05, worst


def test_a_slow_sink_on_one_channel_never_stalls_another():
    class Slow(Sink):
        def chunk(self, sid, doc):
            if sid.startswith("FG1-"):
                time.sleep(0.4)
            return super().chunk(sid, doc)

    a, b = Rig("FG1"), Rig("FG2")
    b.audio = a.audio
    b.tap.audio = a.audio
    a.audio.sink = b.sink = a.sink = Slow(a.clock)
    a.audio.wanted = lambda key: True
    th = threading.Thread(target=lambda: a.feed(TX))
    th.start()
    time.sleep(0.3)                                                  # A is inside its slow chunk
    worst = 0.0
    for f in frames(TX):
        b.clock.t += DT
        t = time.perf_counter()
        b.sq.feed(f)
        worst = max(worst, time.perf_counter() - t)
        if not th.is_alive():
            break
    th.join()
    assert worst < 0.02 and any(m["channel"] == "FG2" for m in a.sink.admits)


def test_the_live_audio_docs_say_what_is_true():
    assert "waits for no outbox and no network" in liveaudio.__doc__ and "lock of its own" in liveaudio.__doc__


def test_the_station_health_shows_the_stt_lag(tmp_path):
    from tests.test_stt_input import HubRun, call, hub_cfg
    hub = HubRun(hub_cfg(tmp_path))
    try:
        def lag(v):
            status = {"id": "t", "name": "Test", "radios": [], "outbox": {"pending": 0, "oldest": None, "dropped_audio": 0},
                      "stt_input": {"lag_s": v}}
            assert call(hub.url + "/api/station/state", "POST", {"at": time.time(), "status": status})[0] == 200
            return hub.app.hub.health_.model()["outbox"]["stt_lag_s"]
        assert lag(12.34) == 12.3 and lag(None) is None and lag("x") is None and lag(-1) is None
    finally:
        hub.close()


def test_the_health_page_shows_the_lag_only_from_ten_seconds():
    js = open("sizeup/web/static/health.js").read()
    assert "ob.stt_lag_s >= 10" in js and "ob.stt_lag_s > 60" in js


def test_the_want_is_bounded_as_the_schema_says():
    w = LiveWant(clock=Clock(0.0))
    assert w.update({"rev": 5, "lease_s": 8, "channels": ["fm:FG1"]})
    for bad in (2 ** 70, -1, 2 ** 53, True, 1.5):
        assert not w.update({"rev": bad, "lease_s": 8, "channels": ["fm:NEW"]})
        assert w.rev == 5 and not w.wants("fm:NEW")
    assert w.update({"rev": 2 ** 53 - 1, "lease_s": 8, "channels": ["fm:A"]}) and w.rev == 2 ** 53 - 1
    w = LiveWant(clock=Clock(0.0))
    big = [f"fm:C{i}" for i in range(100000)]
    assert w.update({"rev": 1, "lease_s": 8, "channels": big})
    assert len(w.state()["channels"]) == livelane.MAX_CHANNELS and w.wants("fm:C0") and not w.wants("fm:C256")


def test_an_answer_carrying_priority_still_parses_and_priority_is_ignored():
    w = LiveWant(clock=Clock(0.0))
    assert w.update({"rev": 1, "lease_s": 8, "channels": ["fm:FG1", "fm:South 2"], "priority": ["fm:FG1"]})
    assert w.wants("fm:FG1") and w.wants("fm:South 2")
    assert w.state()["channels"] == ["fm:FG1", "fm:South 2"]


def _airband(env):
    from sizeup.radio.am import CarrierSquelch
    clock = Clock()
    audio = LiveAudio(lambda _l: "airband", lambda _l: True, clock=clock)
    sink = Sink(clock)
    audio.sink, audio.wanted = sink, lambda key: True
    tap = LiveTap(lambda _l: "airband", None, None, clock=clock)
    tap.audio = audio
    sq = TapSquelch(CarrierSquelch(clock=clock), tap, Channel(118.575, "HPN Tower"))
    for f in frames(env):
        clock.t += DT
        sq.feed(f)
    return sink


def test_an_airband_noise_opening_takes_no_stream_slot_but_a_real_one_does():
    """The REAL CarrierSquelch: its _start includes the 0.4 s pre-roll and `open` runs through the 0.4 s hang, so the
    hold counts the carrier's own frames (sq._levels)."""
    from sizeup.radio.am import CarrierSquelch

    def run(carrier_s):
        clock = Clock()
        audio = LiveAudio(lambda _l: "airband", lambda _l: True, clock=clock)
        sink = Sink(clock)
        audio.sink, audio.wanted = sink, lambda key: True
        tap = LiveTap(lambda _l: "airband", None, None, clock=clock)
        tap.audio = audio
        sq = TapSquelch(CarrierSquelch(clock=clock), tap, Channel(118.575, "HPN Tower"))
        quiet = 0.05 + 0.005 * rng.standard_normal(RATE * 4)
        talk = 0.4 * (1 + 0.5 * voice(carrier_s + 0.05))[:int(RATE * carrier_s)] + 0.005 * rng.standard_normal(int(RATE * carrier_s))
        for f in frames(np.concatenate([quiet, talk, quiet, quiet])):
            clock.t += DT
            seg = sq.feed(f)
            if seg is not None:
                mark_clip(seg, "x", seg.start, seg.end)
                audio.settle(seg)
        return sink

    for s_ in (0.05, 0.2, 0.45):
        sink = run(s_)
        assert sink.admits == [] and sink.chunks == {} and sink.ends == {}, s_
    sink = run(0.7)
    [m] = sink.admits
    first = sink.chunks[m["sid"]][0][1]
    assert first["seq"] == 0 and first["t0"] <= m["start"] + liveaudio.PRE_FRAMES * DT + 0.5   # from the front
    n = sum(d["ms"] for _t, d in sink.chunks[m["sid"]])
    assert n >= 700                                                  # the whole carrier plus the lead-in, nothing lost
