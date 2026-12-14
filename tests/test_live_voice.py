"""The live voice filter (sizeup/radio/liveaudio.py Voice, #1008) sounds like the clip (sizeup/stt.py radio_voice, as
App._keep_clip calls it: de-emphasis for FM traffic and paging, none for airband). Synthetic audio only.

#1008: the old 127-tap FIR at 16 kHz could not make the clip's 200-300 Hz edge (100 Hz only 15 dB under 1 kHz), so a
CTCSS tone buzzed under the live voice that the clip never has."""

from __future__ import annotations

import time

import numpy as np
import pytest

from sizeup.radio import liveaudio
from sizeup.radio.am import agc
from sizeup.radio.fm import FRAME, RATE
from sizeup.radio.liveaudio import OUT_RATE, Voice
from sizeup.stt import DEEMPH_TAU, TARGET_DBFS, radio_voice, radio_voice_gain

CHUNK = FRAME * liveaudio.CHUNK_FRAMES
FROZEN = lambda: 1.8e9      # noqa: E731  a GainBook's clock: every clip the same age, so its weighted median is exact
OCTAVES = ((250, 500), (500, 1000), (1000, 2000), (2000, 4000))


def speech(seconds=6.0, seed=1008):
    """Voice-like: a gliding pitch's harmonics in 300-3000 Hz, a syllabic envelope; peak 0.3."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * RATE)) / RATE
    f0 = 135 + 25 * np.sin(2 * np.pi * 0.7 * t) + 10 * np.sin(2 * np.pi * 2.3 * t)
    ph = 2 * np.pi * np.cumsum(f0) / RATE
    x = np.zeros(len(t))
    for k in range(1, 40):
        x += np.where((k * f0 >= 300) & (k * f0 <= 3000), 1.0, 0.0) / np.sqrt(k) * np.sin(k * ph + rng.uniform(0, 6.3))
    x *= np.clip(np.sin(2 * np.pi * 3.5 * t), 0, None) ** 0.7 * (0.6 + 0.4 * np.sin(2 * np.pi * 0.4 * t) ** 2)
    return 0.3 * x / np.abs(x).max()


def live(x, am=False, gain=None, offset=None, plain=None, voice=None):
    """As the lane runs it: one Voice per stream (gain, offsets: its seed; None: the kind's default), 250 ms at a time."""
    v = voice or Voice(am, gain, offset, plain)
    return np.concatenate([v(x[i:i + CHUNK]) for i in range(0, len(x), CHUNK)])


def am_clip(env):
    """An airband transmission's clip as App makes it: radio/am.py agc over the median carrier (its frames' means),
    then radio_voice without de-emphasis; (clip, its gain, the carrier in dBFS: what LiveAudio.learn is given)."""
    med = float(np.median([f.mean() for f in np.split(env[:len(env) // FRAME * FRAME], len(env) // FRAME)]))
    z, g = radio_voice_gain(agc(env, med), deemph=False)
    return z, g, 20 * np.log10(med)


def learnt(clips, kind="traffic", label="X"):
    """A LiveAudio that learnt these clips ((clip, gain, carrier dBFS or None)) as App does; its seed (gain, offset)."""
    a = liveaudio.LiveAudio(lambda _l: kind, lambda _l: True, clock=FROZEN)
    for i, (z, g, c) in enumerate(clips):
        a.learn(label, f"c{i}", g, z, carrier_dbfs=c)
    return a.gains.seed(label, liveaudio.KINDS[kind])


def lockin_db(y, hz, rate):
    """A steady tone's level in y, dB under y's RMS."""
    t = np.arange(len(y)) / rate
    amp = 2 * abs(np.mean(y * np.exp(-2j * np.pi * hz * t)))
    return 20 * np.log10(amp / np.sqrt(2) / np.sqrt(np.mean(y ** 2)) + 1e-15)


def octaves(y, rate):
    """Each octave's share of the 250-4000 Hz power, dB."""
    p = np.abs(np.fft.rfft(y)) ** 2
    f = np.fft.rfftfreq(len(y), 1 / rate)
    b = np.array([p[(f >= lo) & (f < hi)].sum() for lo, hi in OCTAVES])
    return 10 * np.log10(b / b.sum())


def speech_dbfs(y, rate):
    """radio_voice's loudness measure: RMS of the 20 ms blocks 8 dB over the floor."""
    blk = rate // 50
    n = len(y) // blk
    e = np.sqrt((y[:n * blk].reshape(n, blk) ** 2).mean(axis=1)) + 1e-12
    db = 20 * np.log10(e)
    return 20 * np.log10(np.sqrt(np.mean(e[db > np.percentile(db, 5) + 8] ** 2)))


def response_db(f, am, rate_in=RATE):
    """The live band's gain at f (a 1 s sine through Voice.band, settled), dB re 1 kHz."""
    def gain(hz):
        t = np.arange(rate_in) / rate_in
        y = Voice(am).band(np.sin(2 * np.pi * hz * t))[OUT_RATE // 4:]
        out = hz if hz <= OUT_RATE / 2 else OUT_RATE - hz            # (over 4 kHz: where it folds to)
        tt = np.arange(len(y)) / OUT_RATE
        return 2 * abs(np.mean(y * np.exp(-2j * np.pi * out * tt)))
    return 20 * np.log10(gain(f) / gain(1000.0) + 1e-15)


def clip_db(f, am):
    """radio_voice's gain at f (its band; FM: and the de-emphasis), dB re 1 kHz."""
    def g(hz):
        b = 0.0 if hz < 200 else 0.5 - 0.5 * np.cos(np.pi * (hz - 200) / 100) if hz < 300 else 1.0 if hz <= 3300 else \
            0.5 + 0.5 * np.cos(np.pi * (hz - 3300) / 400) if hz <= 3700 else 0.0
        return b if am else b / np.sqrt(1 + (2 * np.pi * hz * DEEMPH_TAU) ** 2)
    return 20 * np.log10(g(f) / g(1000.0) + 1e-15)


# -- the buzz (#1008) ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("hz", [67.0, 100.0, 123.0, 151.4, 192.8])
def test_a_ctcss_tone_is_gone_from_the_live_voice(hz):
    """A CTCSS tone at 12% of the voice's peak (a realistic deviation), through live (FM: traffic, paging) and the
    clip. The old live filter left it 10-32 dB under the voice (a buzz); the clip and the new one 80+."""
    x = speech()
    x = x + 0.12 * 0.3 * np.sin(2 * np.pi * hz * np.arange(len(x)) / RATE)
    y = live(x)[OUT_RATE // 2:]
    c = np.asarray(radio_voice(x.astype(np.float32)), float)[RATE // 2:]
    print(f"\n{hz} Hz CTCSS: live {lockin_db(y, hz, OUT_RATE):+.1f} dB, clip {lockin_db(c, hz, RATE):+.1f} dB re the voice")
    assert lockin_db(y, hz, OUT_RATE) < -30


@pytest.mark.parametrize("am", [False, True], ids=["fm", "airband"])
@pytest.mark.parametrize("sig", ["speech", "noise"])
def test_the_live_voice_has_the_clips_tilt(am, sig):
    """Per octave 250-4000 Hz the live voice's share of the power is the clip's within 2 dB (measured: 0.2), FM with
    the clip's de-emphasis, airband without (App._keep_clip)."""
    x = speech() if sig == "speech" else np.random.default_rng(3).normal(0, 0.05, 6 * RATE)
    if am:
        env = 0.4 * (1 + np.clip(x / 0.35, -0.95, 0.95))                 # an AM envelope: carrier + modulation
        c = radio_voice((env - env.mean()).astype(np.float32), deemph=False)
        y = live(env, am=True)
    else:
        c = radio_voice(x.astype(np.float32))
        y = live(x)
    d = octaves(y[OUT_RATE // 2:], OUT_RATE) - octaves(np.asarray(c, float)[RATE // 2:], RATE)
    print(f"\n{'airband' if am else 'FM'} {sig}: live - clip per octave {np.round(d, 2)} dB")
    assert np.all(np.abs(d) <= 2.0)


@pytest.mark.parametrize("am", [False, True], ids=["fm", "airband"])
def test_the_live_voice_is_as_loud_as_the_clip(am):
    """Seeded from the channel's clips (other transmissions of the same talker level), as the lane runs it."""
    def tx(seed):
        x = speech(8.0, seed)
        noise = 0.002 * np.random.default_rng(seed).standard_normal(len(x))     # (a receiver's floor: never silence)
        return 0.4 * (1 + x / 0.35) + noise if am else x + noise
    clips = [am_clip(tx(s)) if am else (*radio_voice_gain(tx(s).astype(np.float32)), None) for s in range(1, 9)]
    y = live(tx(1008), am, *learnt(clips, "airband" if am else "traffic"))[OUT_RATE // 2:]
    assert abs(speech_dbfs(y, OUT_RATE) - TARGET_DBFS) < 1.5


@pytest.mark.parametrize("am", [False, True], ids=["fm", "airband"])
def test_the_band(am):
    """The response, re 1 kHz: CTCSS (<= 200 Hz) 35+ dB down, 400-3000 Hz within 1 dB of the clip's, its -3 dB
    corner (the band alone: airband) at 250-300 Hz, and whatever is over 4 kHz folds back 40+ dB down."""
    for f in (67, 100, 150, 180, 200):
        assert response_db(f, am) < -35, f
    for f in (400, 600, 1000, 1500, 2000, 2500, 3000):
        assert abs(response_db(f, am) - clip_db(f, am)) < 1.0, f
    for f in (3300, 3500):
        assert abs(response_db(f, am) - clip_db(f, am)) < 1.5, f
    if am:
        assert response_db(250, am) < -3 < response_db(300, am)
    assert max(response_db(f, am) for f in range(4050, 8000, 50)) < -40


def test_each_kind_gets_the_clips_de_emphasis():
    """FM traffic and paging: de-emphasised like their clips (radio_voice's default); airband: not (deemph=False)."""
    tilt = {am: response_db(400, am) - response_db(3000, am) for am in (False, True)}
    assert abs(tilt[False] - (clip_db(400, False) - clip_db(3000, False))) < 1.0       # (16.5 dB)
    assert abs(tilt[True]) < 1.0
    made = []
    for kind in ("traffic", "paging", "airband"):
        a = liveaudio.LiveAudio(lambda _l, k=kind: k, lambda _l: True)
        a.sink, a.wanted = type("S", (), {"on": lambda s: True, "admit": lambda s, m: True,
                                          "chunk": lambda s, sid, d: True, "end": lambda s, sid, d: None})(), \
            lambda key: True

        class Sq:
            open, keyed, holding, _start, _frames = True, True, False, 1000.0, None
        a.frame("X", np.zeros(FRAME), Sq())
        made.append((kind, a._ch["X"].stream.voice.am))
    assert made == [("traffic", False), ("paging", False), ("airband", True)]


# -- streamed: no seams, cheap -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("am", [False, True], ids=["fm", "airband"])
def test_frame_by_frame_is_the_whole_signal(am):
    """The filter's state carries across frames and chunks: no click at an edge, whatever the split."""
    x = speech(3.0) + 0.05 * np.random.default_rng(1).standard_normal(3 * RATE)
    whole = Voice(am).band(x)
    v = Voice(am)
    by_frame = np.concatenate([v.band(x[i:i + FRAME]) for i in range(0, len(x), FRAME)])
    v = Voice(am)
    cuts = [0, 1600, 2400, 8000, 8800, 24000, len(x)]
    uneven = np.concatenate([v.band(x[a:b]) for a, b in zip(cuts, cuts[1:])])
    assert len(whole) == len(by_frame) == len(uneven) == len(x) // 2
    assert np.allclose(by_frame, whole, atol=1e-12) and np.allclose(uneven, whole, atol=1e-12)


@pytest.mark.parametrize("am", [False, True], ids=["fm", "airband"])
def test_the_gain_too_is_the_same_however_the_stream_is_cut(am):
    """The gain is the stream's (it moves per 20 ms block, from the blocks before): frame by frame, uneven pieces and
    250 ms chunks give the same voice, gain and drift included (6 s of speech: it drifts), to the last bit. (AM: the
    carrier is followed per piece, so only FM is bit-exact; airband within 0.1 dB.)"""
    x = speech(6.0) * 0.5 + 0.002 * np.random.default_rng(2).standard_normal(6 * RATE)     # (6 dB quiet: a drift)
    if am:
        x = 0.4 * (1 + x / 0.35)
    whole = Voice(am, 10 ** (20 / 20) if not am else 1.0)(x)
    v = Voice(am, 10 ** (20 / 20) if not am else 1.0)
    by_frame = np.concatenate([v(x[i:i + FRAME]) for i in range(0, len(x), FRAME)])
    assert abs(v.gain_db - v.seed_db) > 1.0                      # (it did drift)
    v = Voice(am, 10 ** (20 / 20) if not am else 1.0)
    cuts = [0, 1600, 2400, 8000, 8800, 24000, 50000, len(x)]
    uneven = np.concatenate([v(x[a:b]) for a, b in zip(cuts, cuts[1:])])
    if not am:
        assert np.allclose(by_frame, whole, atol=1e-12) and np.allclose(uneven, whole, atol=1e-12)
    else:
        r = lambda y: 20 * np.log10(np.sqrt(np.mean(y[OUT_RATE:] ** 2)))   # noqa: E731
        assert abs(r(by_frame) - r(whole)) < 0.1 and abs(r(uneven) - r(whole)) < 0.1


def test_an_am_fading_carrier_does_not_click_at_the_chunk_edges():
    """The carrier taken out (an AM stream) moves smoothly across a chunk, not in a step at its edge (which clicked
    4 times a second on a fading carrier)."""
    t = np.arange(4 * RATE) / RATE
    env = 0.4 * (1 + 0.3 * np.sin(2 * np.pi * 0.8 * t))         # no voice: a carrier fading 30%
    v = Voice(True, gain=1.0)
    y = np.concatenate([v(env[i:i + CHUNK]) for i in range(0, len(env), CHUNK)])[OUT_RATE // 4:]
    assert np.abs(y).max() < 10 ** (-40 / 20)                   # (a step per chunk: -26 dBFS)


def test_the_live_voice_is_cheap():
    """Per 50 ms frame (as the lane runs it: 250 ms chunks) under 0.3 ms; measured ~0.03 ms on the dev Mac."""
    x = speech(20.0)
    chunks = [x[i:i + CHUNK] for i in range(0, len(x), CHUNK)]
    best = {}
    for am in (False, True):
        b = 1e9
        for _ in range(5):
            v = Voice(am)
            t = time.perf_counter()
            for c in chunks:
                v(c)
            b = min(b, (time.perf_counter() - t) / (len(chunks) * liveaudio.CHUNK_FRAMES))
        best[am] = b
    print(f"\nlive voice: FM {best[False] * 1e3:.3f} ms, airband {best[True] * 1e3:.3f} ms per 50 ms frame")
    assert max(best.values()) < 0.3e-3


# -- one gain per stream (#1050) ----------------------------------------------------------------------------------------
# The clip (stt.radio_voice) sets ONE gain for a transmission. The live voice used to run an AGC (a P90 target, attack
# and release per chunk): at a South 2 page's key-up the gain fell ~11 dB over the first second as the tones came in (a
# compression turning on) and the voice played 3-4 dB louder than the clip. Now a stream starts at the gain its
# channel's clips were given (GainBook) and only drifts slowly, by the speech it hears.

def page_tx(seed=5):
    """An S2-like page (FM discriminator units, keyed: CTCSS and noise on it): tone A 1 s, tone B 3 s, voice 4 s."""
    t = lambda s: np.arange(int(s * RATE)) / RATE                       # noqa: E731
    return np.concatenate([0.3 * np.sin(2 * np.pi * 707 * t(1.0)), 0.3 * np.sin(2 * np.pi * 953 * t(3.0)),
                           speech(4.0, seed)])


def traced(monkeypatch):
    """Every Voice's per-sample gains, as they are applied (Voice -> list of arrays)."""
    got = {}
    real = Voice.gains

    def gains(self, y):
        g = real(self, y)
        got.setdefault(self, []).append(g.copy())
        return g
    monkeypatch.setattr(Voice, "gains", gains)
    return got


def db(x):
    return 20 * np.log10(np.sqrt(np.mean(np.asarray(x, float) ** 2)) + 1e-15)


def test_a_s2_page_plays_at_one_gain_from_the_key_up(monkeypatch):
    """The reference case, through the real squelch, tap and LiveAudio (paging) and the real radio_voice: 12 pages
    are clipped as App does (learn), then a 13th is streamed. From its first sample the gain is flat within 1 dB (no
    attack, no pumping through the tones; the pre-roll, hiss before the key-up the clip does not have, is held under
    the voice); tone A, tone B and the voice are each within 1.5 dB of the clip; tone A is not soft-clipped.
    main: 27.6 dB on the pre-roll, then down 11 dB over the first second (voice +3.7 dB over the clip); #1052: the
    same 11 dB, as a 5 ms step at 0.25 s."""
    from tests.test_live_audio import Rig, hiss, keyed
    teach = Rig("South 2", kind="paging", want=False)
    teach.feed(hiss(3.0))
    for s in range(10, 22):
        teach.feed(np.concatenate([keyed(page_tx(s)), hiss(1.5)]))
    assert len(teach.segs) == 12
    a = liveaudio.LiveAudio(lambda _l: "paging", lambda _l: True, clock=FROZEN)
    for seg in teach.segs:
        z, g = radio_voice_gain(seg.audio)                             # (App._keep_clip, the page's clip)
        a.learn("South 2", sid_of_seg(seg), g, z)
    seed_g, _off, _plain = a.gains.seed("South 2", "paging")

    got = traced(monkeypatch)
    r = Rig("South 2", kind="paging")
    r.audio.gains = a.gains
    r.feed(hiss(3.0))
    r.feed(np.concatenate([keyed(page_tx(5)), hiss(1.5)]))
    [seg] = r.segs
    [meta] = r.sink.admits
    chunks = [d for _t, d in r.sink.chunks[meta["sid"]]]
    y = np.concatenate([liveaudio.mulaw_decode(d["data"]) for d in chunks]).astype(float)
    [v] = got
    g = 20 * np.log10(np.concatenate(got[v]))
    assert abs(v.seed_db - 20 * np.log10(seed_g)) < 1e-9
    lead = v._lead + liveaudio.PRE_RAMP                                  # (the pre-roll and its 5 ms into the gain)
    print(f"\nseed {v.seed_db:.1f} dB; gain after the pre-roll {g[lead:].min():.2f}..{g[lead:].max():.2f} dB; "
          f"first 1.5 s every 50 ms: {' '.join(f'{x:.1f}' for x in g[:OUT_RATE * 3 // 2:OUT_RATE // 20])}")
    assert g[lead:].max() - g[lead:].min() < 1.0                         # flat from the key-up: no attack, no pumping
    assert np.all(g[:lead] <= v.seed_db + 1e-9)                          # (the pre-roll: never louder)
    assert lead <= OUT_RATE * 0.25                                       # (the 0.2 s pre-roll and the filters' delay)

    c = np.asarray(radio_voice(seg.audio), float)                        # its own clip
    t_live = chunks[0]["t0"] - liveaudio.DELAY / OUT_RATE               # (air time of y[0])
    parts = {"tone A": (0.15, 0.85), "tone B": (1.15, 3.85), "voice": (4.15, 7.85)}
    for name, (s0, s1) in parts.items():
        ly = y[int((seg.start + s0 - t_live) * OUT_RATE):int((seg.start + s1 - t_live) * OUT_RATE)]
        lc = c[int(s0 * RATE):int(s1 * RATE)]
        print(f"{name}: live {db(ly):+.1f} dBFS, clip {db(lc):+.1f}; live past the knee {np.mean(np.abs(ly) > 0.6):.2%}")
        assert abs(db(ly) - db(lc)) < 1.5, name
        if name == "tone A":
            assert np.mean(np.abs(ly) > liveaudio.KNEE) < 0.005


def sid_of_seg(seg):
    return liveaudio.sid_of("South 2", seg.start)


def test_airband_with_a_fading_carrier_plays_at_one_gain(monkeypatch):
    """HPN Tower: AM speech on a carrier fading +/-30% (an aircraft turning). Learnt from 8 clips as App does
    (radio/am.py agc, radio_voice, the gain x the median carrier: LiveAudio.learn carrier_dbfs), then streamed through
    the real carrier squelch: the gain's std over the transmission under 1 dB, the level within 1.5 dB of its clip."""
    from sizeup.radio.am import CarrierSquelch, finish
    from sizeup.radio.fm import Channel
    from sizeup.radio.tap import LiveTap, TapSquelch
    from tests.test_live_audio import Clock, Sink, frames
    rng = np.random.default_rng(233)

    def tx(seed, s=6.0):
        t = np.arange(int(s * RATE)) / RATE
        carrier = 0.4 * (1 + 0.3 * np.sin(2 * np.pi * 0.4 * t + seed))
        return carrier * (1 + speech(s, seed) / 0.35) + 0.004 * rng.standard_normal(len(t))

    def run(clock, sq, x):
        segs = []
        for f in frames(x):
            clock.t += FRAME / RATE
            s = sq.feed(f)
            if s is not None:
                segs.append(s if s.audio.size or not getattr(s, "pending", None) else finish(s))
        return segs

    quiet = lambda s: 0.05 + 0.004 * rng.standard_normal(int(s * RATE))   # noqa: E731
    clock = Clock()
    sq = CarrierSquelch(clock=clock)
    segs = run(clock, sq, np.concatenate([quiet(3.0)] + [np.concatenate([tx(s), quiet(1.5)]) for s in range(1, 9)]))
    assert len(segs) == 8
    a = liveaudio.LiveAudio(lambda _l: "airband", lambda _l: True, clock=clock)
    for seg in segs:
        z, g = radio_voice_gain(seg.audio, deemph=False)                 # (App._airband_segment)
        a.learn("HPN Tower", liveaudio.sid_of("HPN Tower", seg.start), g, z, carrier_dbfs=seg.carrier_dbfs)

    got = traced(monkeypatch)
    sink = Sink(clock)
    a.sink, a.wanted = sink, lambda key: True
    tap = LiveTap(lambda _l: "airband", None, None, clock=clock)
    tap.audio = a
    sq2 = TapSquelch(CarrierSquelch(clock=clock), tap, Channel(118.575, "HPN Tower"))
    [seg] = run(clock, sq2, np.concatenate([quiet(3.0), tx(1008, 8.0), quiet(1.5)]))
    [meta] = sink.admits
    y = np.concatenate([liveaudio.mulaw_decode(d["data"]) for _t, d in sink.chunks[meta["sid"]]]).astype(float)
    [v] = got
    g = 20 * np.log10(np.concatenate(got[v]))[v._lead:]
    c = np.asarray(radio_voice(seg.audio, deemph=False), float)
    print(f"\nairband: gain {g.mean():.1f} dB, std {g.std():.2f}; live {speech_dbfs(y, OUT_RATE):+.1f} dBFS, "
          f"clip {speech_dbfs(c, RATE):+.1f}")
    assert g.std() < 1.0
    assert abs(speech_dbfs(y, OUT_RATE) - speech_dbfs(c, RATE)) < 1.5


def test_with_no_history_the_kinds_default_then_a_slow_drift():
    """A channel with no clips (a fresh station): the kind's default from the first sample; then, after 1 s of speech,
    a drift toward the clip's level, at most 1 dB/s and at most DRIFT_DB (6 dB)."""
    x = 0.25 * speech(14.0)                                             # (12 dB under the default's talker)
    v = Voice(False, *liveaudio.GainBook().seed("FG1", "fm"))
    assert v.seed_db == liveaudio.SEED["fm"][0]
    trace = []
    for i in range(0, len(x), CHUNK):
        v(x[i:i + CHUNK])
        trace.append(v.gain_db)
    trace = np.array(trace)
    print(f"\nno history: {' '.join(f'{t:.2f}' for t in trace[::4])} dB (one a second)")
    assert np.all(trace[:4] == v.seed_db)                                # (1 s: no speech counted yet)
    step = liveaudio.DRIFT_DB_S * liveaudio.BLOCK / OUT_RATE            # (per 20 ms block: 0.02 dB)
    assert np.all(np.diff(trace) <= step * np.ceil(CHUNK / 2 / liveaudio.BLOCK) + 1e-9) and np.all(np.diff(trace) >= -1e-9)
    assert trace[-1] - trace[0] <= 1.0 * len(x) / RATE
    assert trace[-1] == pytest.approx(v.seed_db + liveaudio.DRIFT_DB)  # up, slowly, to its bound
    assert np.argmax(trace >= v.seed_db + 5.9) * CHUNK / RATE >= 6.0


def test_a_stale_history_decays_to_the_default():
    """Clips weigh half as much every 8 h, and the seed needs 3 clips' worth of weight to leave the kind's default
    (less: pulled toward it): a quiet day takes it back to the default; one new clip moves it a third of the way."""
    clock = type("C", (), {"t": 1e6, "__call__": lambda s: s.t})()
    book = liveaudio.GainBook(clock=clock)
    d = liveaudio.SEED["fm"][0]
    for i in range(10):
        book.add("FG1", f"c{i}", d - 8.0, 0.5)
    seed_db = lambda: 20 * np.log10(book.seed("FG1", "fm")[0])        # noqa: E731
    assert seed_db() == pytest.approx(d - 8.0) and book.seed("FG1", "fm")[1] == pytest.approx(0.5)
    clock.t += 8 * 3600
    assert seed_db() == pytest.approx(d - 8.0)                          # (10 clips at a half: 5, still them)
    clock.t += 8 * 3600
    assert seed_db() == pytest.approx(d - 8.0 * 2.5 / 3)                # (16 h: 2.5 clips' worth)
    clock.t += 16 * 3600
    assert abs(seed_db() - d) < 2.0                                     # (32 h: 0.6 of a clip, mostly the default)
    clock.t += 41 * 3600
    book.add("FG2", "x", 1.0, 0.0)
    assert "FG1" not in book._h                                         # (72 h: gone)
    assert book.seed("Other", "airband") == (1.0, 0.0, 0.0)


def test_one_clip_never_sets_the_seed_alone():
    """F2 (#1059 review): the first voiced clip of the morning (or a fresh install) is a third of the way from the
    default; under old real history it is one clip among them, not the median by itself."""
    clock = type("C", (), {"t": 1e6, "__call__": lambda s: s.t})()
    book = liveaudio.GainBook(clock=clock)
    d = liveaudio.SEED["airband"][0]
    seed_db = lambda: 20 * np.log10(book.seed("HPN", "airband")[0])   # noqa: E731
    book.add("HPN", "odd", d + 9.0, 0.0)                                # (a lightly modulated aircraft: 9 dB off)
    assert seed_db() == pytest.approx(d + 3.0)
    book = liveaudio.GainBook(clock=clock)
    for i in range(16):
        book.add("HPN", f"c{i}", d - 2.0, 0.0)
    clock.t += 24 * 3600                                                # (a quiet day: 16 x 1/8 = 2 clips' worth)
    book.add("HPN", "odd", d + 9.0, 0.0)
    assert seed_db() < d                                                # (the day-old real ones still outweigh it)


def test_the_history_is_kept_across_restarts(tmp_path):
    p = tmp_path / "live_gains.json"
    frozen = lambda: 1.8e9                                              # noqa: E731  (ages exact, both books)
    book = liveaudio.GainBook(p, clock=frozen)
    book.add("S2", "a", 12.0, -4.0)                                     # (written: the first in SAVE_S)
    book.add("S2", "b", 12.5, -4.2)
    book.add("S2", "v", 19.0, 0.0, voice_only=True)
    book.flush()
    again = liveaudio.GainBook(p, clock=frozen)
    assert again.seed("S2", "paging") == book.seed("S2", "paging")
    assert again._h == book._h
    p.write_text("{not json")
    assert liveaudio.GainBook(p).seed("S2", "paging")[0] == pytest.approx(10 ** (liveaudio.SEED["paging"][0] / 20))
    assert sorted(x.name for x in tmp_path.iterdir()) == ["live_gains.json"]     # (no temp file left)


def test_saves_racing_never_leave_a_broken_file(tmp_path):
    """Nit (#1059 review): add() and flush() on two threads, each writing its own temp file, one move at a time."""
    import json
    import threading
    p = tmp_path / "live_gains.json"
    clock = type("C", (), {"t": 1e6, "__call__": lambda s: s.t})()
    book = liveaudio.GainBook(p, clock=clock)
    stop = threading.Event()
    bad = []

    def reader():
        while not stop.is_set():
            try:
                if p.exists():
                    json.loads(p.read_text())
            except ValueError as e:
                bad.append(e)

    def writer(k):
        for i in range(200):
            clock.t += liveaudio.SAVE_S
            book.add(f"C{k}", f"x{i}", 10.0 + i % 5, 0.0)
            book.flush()
    r = threading.Thread(target=reader)
    r.start()
    ws = [threading.Thread(target=writer, args=(k,)) for k in range(3)]
    for w in ws:
        w.start()
    for w in ws:
        w.join()
    stop.set()
    r.join()
    assert not bad
    assert json.loads(p.read_text()) and [x.name for x in tmp_path.iterdir()] == ["live_gains.json"]


def test_a_clip_with_no_voice_teaches_nothing():
    """A tones-only page, a click: its gain is not the channel's speech gain."""
    a = liveaudio.LiveAudio(lambda _l: "paging", lambda _l: True, clock=FROZEN)
    t = np.arange(3 * RATE) / RATE
    z, g = radio_voice_gain(0.3 * np.sin(2 * np.pi * 1082 * t))
    a.learn("S2", "tones", g, z)
    z, g = radio_voice_gain(0.001 * np.random.default_rng(1).standard_normal(RATE))
    a.learn("S2", "click", g, z)
    assert not a.gains._h


def test_the_s2_weak_990_hz_tone_passes():
    """South 2's weak periodic 990 Hz tone (a real signal: the low "Page" dots) is neither gated nor notched: every
    burst plays, at the stream's gain (the band and de-emphasis at 990 Hz), none of them turned down or up."""
    t = np.arange(6 * RATE) / RATE
    on = np.sin(2 * np.pi * 2 * t) > 0
    x = 0.02 * np.sin(2 * np.pi * 990 * t) * on + 0.0005 * np.random.default_rng(9).standard_normal(len(t))
    v = Voice(False, *liveaudio.GainBook().seed("South 2", "paging"))
    y = live(x, voice=v)
    band = Voice(False).band(np.sin(2 * np.pi * 990 * t[:RATE]))[OUT_RATE // 4:]
    expect = 20 * np.log10(0.02) + db(band) + v.seed_db                 # (the tone x the band at 990 Hz x the gain)
    bursts = [db(y[int((k / 2 + 0.06) * OUT_RATE):int((k / 2 + 0.2) * OUT_RATE)]) for k in range(1, 12, 1) if k % 2 == 0]
    print(f"\n990 Hz bursts: {' '.join(f'{b:+.1f}' for b in bursts)} dBFS, expected {expect:+.1f}")
    assert max(bursts) - min(bursts) < 0.5                               # (none gated, none pumped)
    assert all(abs(b - expect) < 1.0 for b in bursts)                    # (none notched: the band's own response)
    assert abs(v.gain_db - v.seed_db) < 1e-9                             # (a tone never moves the gain)


# -- the #1059 review: mixed paging history (F1), a hot seed (F3), a noisy weak tone --------------------------------

def _s2_stream(a, monkeypatch=None):
    """A 13th S2-like page streamed through the real squelch, tap and LiveAudio `a`: (output, its clip, t0, seg)."""
    from tests.test_live_audio import Rig, hiss, keyed
    r = Rig("South 2", kind="paging")
    r.audio.gains = a.gains
    r.feed(hiss(3.0))
    r.feed(np.concatenate([keyed(page_tx(5)), hiss(1.5)]))
    [seg] = r.segs
    [meta] = r.sink.admits
    chunks = [d for _t, d in r.sink.chunks[meta["sid"]]]
    y = np.concatenate([liveaudio.mulaw_decode(d["data"]) for d in chunks]).astype(float)
    return y, np.asarray(radio_voice(seg.audio), float), chunks[0]["t0"] - liveaudio.DELAY / OUT_RATE, seg


def _part(y, c, t_live, seg, s0, s1):
    return (y[int((seg.start + s0 - t_live) * OUT_RATE):int((seg.start + s1 - t_live) * OUT_RATE)],
            c[int(s0 * RATE):int(s1 * RATE)])


@pytest.mark.parametrize("n_voice", [0, 4, 8, 12, 16])
def test_voice_only_paging_transmissions_never_make_a_page_loud(n_voice):
    """F1: a paging channel hears pages (tones, then voice) and voice-only transmissions (a unit keying up), whose
    clips are set ~7 dB louder. They teach apart (App: page.tones), so with any mix of them in the channel's last
    clips a page still starts at the pages' gain: tone A within 1.5 dB of its clip, under 0.5% past the knee. (On
    4ccb23d3, one window and two independent medians: 8 of 16 voice-only played tone A +3.4 dB, 12 of 16 +6.8 dB.)"""
    from tests.test_live_audio import Rig, hiss, keyed
    teach = Rig("South 2", kind="paging", want=False)
    teach.feed(hiss(3.0))
    kinds = [True] * 16 + [False] * n_voice                            # (the pages, then the key-ups after them)
    for k, tones in enumerate(kinds):
        teach.feed(np.concatenate([keyed(page_tx(10 + k) if tones else speech(4.0, 50 + k)), hiss(1.5)]))
    assert len(teach.segs) == len(kinds)
    a = liveaudio.LiveAudio(lambda _l: "paging", lambda _l: True, clock=FROZEN)
    for seg, tones in zip(teach.segs, kinds):
        z, g = radio_voice_gain(seg.audio)
        a.learn("South 2", sid_of_seg(seg), g, z, voice_only=not tones)
    y, c, t_live, seg = _s2_stream(a)
    ly, lc = _part(y, c, t_live, seg, 0.15, 0.85)
    print(f"\n{n_voice} voice-only: tone A live {db(ly):+.1f} dBFS, clip {db(lc):+.1f}; past the knee "
          f"{np.mean(np.abs(ly) > liveaudio.KNEE):.2%}")
    assert abs(db(ly) - db(lc)) < 1.5
    assert np.mean(np.abs(ly) > liveaudio.KNEE) <= 0.005


def _s2_seed():
    """An S2-like paging channel's seed (gain, offset, plain offset) from 8 pages and 8 voice-only key-ups, as App
    teaches them: the pages' clips are set by their tones, their voice ~9 dB under a voice-only clip's."""
    a = liveaudio.LiveAudio(lambda _l: "paging", lambda _l: True, clock=FROZEN)
    for k in range(8):
        z, g = radio_voice_gain(page_tx(10 + k).astype(np.float32))
        a.learn("S2", f"p{k}", g, z)
        z, g = radio_voice_gain(speech(4.0, 50 + k).astype(np.float32))
        a.learn("S2", f"v{k}", g, z, voice_only=True)
    return a.gains.seed("S2", "paging")


def _gains_db(monkeypatch, x, v):
    """Stream x through v as the lane does: (its output, the gain applied to each output sample, dB)."""
    got = traced(monkeypatch)
    y = live(x, voice=v)
    return y, 20 * np.log10(np.concatenate(got[v]))


def test_a_voice_only_paging_transmission_comes_up_to_its_clip(monkeypatch):
    """F1's other side, and the 2026-12-03 South 2 A/B (live 4-9 dB under the clip): a voice-only transmission on a
    paging channel (a unit keying up, or a stream joined after the tones) starts at the pages' gain, as a stream can't
    know at its key-up whether tones follow. Their clips put the voice ~9 dB under a voice-only clip's, more than the
    drift's DRIFT_DB: on main it stopped at seed + 6 dB, 2.8 dB under its clip (South 2's real pages: 9 dB, so 3 dB
    and more under, and the A/B's streams were shorter still). After VOICE_AFTER_S of speech with no tones its range
    moves to the voice-only seed and it comes up at VOICE_DB_S: within 1.5 dB of its clip by the end, and never faster
    than 2 dB/s (no audible step)."""
    gain, off, plain = _s2_seed()
    assert off < plain - 6                                              # (pages: much quieter)
    x = speech(12.0, 99)
    z, g_clip = radio_voice_gain(x.astype(np.float32))
    v = Voice(False, gain, off, plain)
    y, g = _gains_db(monkeypatch, x, v)
    clip = np.asarray(z, float)[::2]
    d = liveaudio.DELAY
    end_live, end_clip = speech_dbfs(y[-3 * OUT_RATE:], OUT_RATE), speech_dbfs(clip[-3 * OUT_RATE - d:-d], OUT_RATE)
    slope = np.diff(g) * OUT_RATE
    print(f"\nvoice-only on a paging channel: seed {v.seed_db:.1f} dB, voice-only seed {v.voice_db:.1f}, at the end "
          f"{v.gain_db:.1f}, its clip's {20 * np.log10(g_clip):.1f}; last 3 s live {end_live:.1f} dBFS, clip "
          f"{end_clip:.1f}; steepest {slope.max():+.2f} / {slope.min():+.2f} dB/s")
    assert v.voice and v.gain_db > v.seed_db + liveaudio.DRIFT_DB + 1   # (past main's cap)
    assert abs(v.gain_db - 20 * np.log10(g_clip)) < 1.5
    assert abs(end_live - end_clip) < 2.0
    assert slope.max() <= liveaudio.VOICE_DB_S + 0.01 and slope.min() >= -liveaudio.DRIFT_DB_S - 0.01
    assert np.all(g[:int(liveaudio.VOICE_AFTER_S * OUT_RATE)] <= v.seed_db + liveaudio.DRIFT_DB + 1e-9)


def test_a_tone_page_never_takes_the_voice_range(monkeypatch):
    """A page's tones come first: it is a page long before VOICE_AFTER_S of speech, so the voice-only seed never
    touches it. Played with the S2 seed and with no voice-only history at all (plain = the pages' offset: the
    voice-only seed is the seed), it is the same to the sample."""
    gain, off, plain = _s2_seed()
    x = page_tx(5)
    v = Voice(False, gain, off, plain)
    y, g = _gains_db(monkeypatch, x, v)
    w = Voice(False, gain, off, off)
    y0 = live(x, voice=w)
    assert v.page and not v.voice and v.voice_db > v.seed_db + 6
    assert np.array_equal(y, y0)
    assert g.max() - g.min() < 1.0


@pytest.mark.parametrize("amp", [0.3, 0.6])
def test_a_late_page_after_a_voice_never_clips_its_tones(monkeypatch, amp):
    """A voice that took the voice-only range (~9 dB over the pages'), then tones (a page after all): the tones would
    play ~9 dB hot, past the knee. A tone past the knee is brought under it at once (on the tone, never the voice),
    and once it is a page (TONE_RUN) the gain goes down to the pages' range at ESCAPE_HOT_DB_S: past the knee only in
    the tones' first 40 ms or so, under 1% of all their samples; at the pages' range within 0.5 s."""
    gain, off, plain = _s2_seed()
    t = lambda s: np.arange(int(s * RATE)) / RATE                       # noqa: E731
    x = np.concatenate([speech(12.0, 98), amp * np.sin(2 * np.pi * 707 * t(1.0)),
                        amp * np.sin(2 * np.pi * 953 * t(3.0)), speech(4.0, 97)])
    v = Voice(False, gain, off, plain)
    y, g = _gains_db(monkeypatch, x, v)
    d = liveaudio.DELAY
    at = 12 * OUT_RATE + d                                               # (the tones, out)
    tones = y[at:at + 4 * OUT_RATE]
    print(f"\nlate tones x{amp}: gain before {g[at - 1]:.1f} dB, 0.5 s in {g[at + OUT_RATE // 2]:.1f} (seed "
          f"{v.seed_db:.1f}); past the knee {np.mean(np.abs(tones) > liveaudio.KNEE):.2%}, first 0.1 s "
          f"{np.mean(np.abs(tones[:OUT_RATE // 10]) > liveaudio.KNEE):.1%}")
    assert g[at - 1] > v.seed_db + liveaudio.DRIFT_DB + 1               # (it was a voice: hot for tones)
    assert v.page and not v.voice
    assert np.mean(np.abs(tones) > liveaudio.KNEE) < 0.01
    assert np.mean(np.abs(tones[OUT_RATE // 10:]) > liveaudio.KNEE) == 0
    assert np.all(g[at + OUT_RATE // 2:] <= v.seed_db + liveaudio.DRIFT_DB + 1e-9)


def test_hiss_holding_the_squelch_never_takes_the_voice_range():
    """South 2, 2026-12-03 23:16Z: weak reception, the squelch held by hiss for 25 s before a page's tones. Steady
    hiss louder than the floor it started on is not a voice (its levels hardly spread): the gain stays in the pages'
    range."""
    gain, off, plain = _s2_seed()
    rng = np.random.default_rng(3)
    x = np.concatenate([0.003 * rng.standard_normal(RATE), 0.05 * rng.standard_normal(20 * RATE)])
    v = Voice(False, gain, off, plain)
    live(x, voice=v)
    assert not v.voice and v.gain_db <= v.seed_db + liveaudio.DRIFT_DB + 1e-9


@pytest.mark.parametrize("hot", [10.0, 20.0])
def test_a_hot_seed_comes_down_fast(hot):
    """F3: a seed `hot` dB over the clip's (a bad history) used to stay hot: +10 dB 18% past the knee, still 9%
    after 6.8 s; +20 dB 42%. While speech is being clipped (3% of the samples of its last 25 speech blocks) the gain
    falls 12 dB/s, 48 dB/s at 10%, past the drift's range, once it has lasted 0.5 s of speech (not a burst): under 1%
    past the knee after 1.5 s. Its ceiling comes back up only after 1.5 s without clipping, at the drift's 1 dB/s."""
    x = speech(6.0, 7)
    z, g = radio_voice_gain(x.astype(np.float32))
    v = Voice(False, g * 10 ** (hot / 20), 0.0)
    y = live(x, voice=v)
    late = y[int(1.5 * OUT_RATE):]
    clip_knee = np.mean(np.abs(np.asarray(z, float)) > liveaudio.KNEE)
    print(f"\n+{hot:.0f} dB seed: past the knee first 1.5 s {np.mean(np.abs(y[:int(1.5 * OUT_RATE)]) > 0.6):.1%}, "
          f"after {np.mean(np.abs(late) > 0.6):.2%} (the clip's {clip_knee:.2%}); gain {v.gain_db - v.seed_db:+.1f} dB")
    assert np.mean(np.abs(late) > liveaudio.KNEE) <= 0.01
    assert v.gain_db < v.seed_db - hot + 1.5 and v.ceiling_db <= v.seed_db + liveaudio.DRIFT_DB


def test_the_escape_is_never_upward_and_a_clip_level_seed_never_escapes():
    """The escape only turns the gain down; at the clip's own gain speech never trips it (the clip lets its loudest
    peaks past the knee)."""
    for seed in range(1, 6):
        x = speech(6.0, seed)
        z, g = radio_voice_gain(x.astype(np.float32))
        v = Voice(False, g, 0.0)
        live(x, voice=v)
        assert v.ceiling_db == v.seed_db + liveaudio.DRIFT_DB, seed     # (never escaped)
        assert abs(v.gain_db - v.seed_db) < 3.0


@pytest.mark.parametrize("snr_db", [6.0, 9.0, 12.0, 15.0])
def test_a_noisy_weak_990_hz_tone_moves_the_gain_at_most_1_db(snr_db):
    """Nit (#1059 review): South 2's weak 990 Hz tone in noise (in-band SNR under 13 dB is not 95% pure) is still a
    tone (steady pitch and level, block to block), so 6 s of it on and off moves the gain at most 1 dB."""
    t = np.arange(6 * RATE) / RATE
    on = np.sin(2 * np.pi * 2 * t) > 0
    noise = 0.01 * np.random.default_rng(int(snr_db)).standard_normal(len(t))
    tone_ = np.sin(2 * np.pi * 990 * t)
    n_band, t_band = db(Voice(False).band(noise)[OUT_RATE // 4:]), db(Voice(False).band(tone_)[OUT_RATE // 4:])
    amp = 10 ** ((snr_db + n_band - t_band) / 20)                       # (the in-band SNR asked for)
    v = Voice(False, *liveaudio.GainBook().seed("South 2", "paging"))
    live(amp * tone_ * on + noise, voice=v)
    print(f"\n990 Hz at {snr_db:.0f} dB in-band SNR: gain moved {v.gain_db - v.seed_db:+.2f} dB")
    assert abs(v.gain_db - v.seed_db) <= 1.0


def _frozen_radio_voice(audio, rate=16000, deemph=True, nr=True):
    """stt.radio_voice as it was before radio_voice_gain (main 771eabb5), frozen: the clip must not change."""
    from sizeup.stt import BAND_TOP, PEAK_LIMIT, notch_lines
    x = audio.astype(np.float64)
    if len(x) < 64:
        return x.astype(np.float32)
    X = np.fft.rfft(x - x.mean())
    f = np.fft.rfftfreq(len(x), 1 / rate)
    if deemph:
        X = X / (1 + 1j * 2 * np.pi * f * DEEMPH_TAU)
    if nr:
        X, _ = notch_lines(X, f)
    gain = np.ones_like(f)
    t0, t1 = BAND_TOP
    gain[f < 200] = 0.0
    m = (f >= 200) & (f < 300)
    gain[m] = 0.5 - 0.5 * np.cos(np.pi * (f[m] - 200) / 100)
    gain[f > t1] = 0.0
    m = (f > t0) & (f <= t1)
    gain[m] = 0.5 + 0.5 * np.cos(np.pi * (f[m] - t0) / (t1 - t0))
    y = np.fft.irfft(X * gain, len(x))
    blk = rate // 50
    n = len(y) // blk
    if n >= 3:
        e = np.sqrt((y[: n * blk].reshape(n, blk) ** 2).mean(axis=1)) + 1e-12
        db = 20 * np.log10(e)
        active = e[db > np.percentile(db, 5) + 8]
        speech_rms = float(np.sqrt(np.mean((active if len(active) else e) ** 2)))
    else:
        speech_rms = float(np.sqrt(np.mean(y ** 2)))
    if speech_rms <= 1e-9:
        return np.zeros(len(y), np.float32)
    g = 10 ** (TARGET_DBFS / 20) / speech_rms
    body = float(np.percentile(np.abs(y), 99.5)) * g
    if body > PEAK_LIMIT:
        g *= PEAK_LIMIT / body
    z = y * g
    knee = 0.6
    over = np.abs(z) > knee
    z[over] = np.sign(z[over]) * (knee + (1 - knee) * np.tanh((np.abs(z[over]) - knee) / (1 - knee)))
    return z.astype(np.float32)


@pytest.mark.parametrize("deemph,nr", [(True, True), (False, True), (False, False)])
def test_the_clip_is_bit_identical_to_before(deemph, nr):
    """radio_voice now reports its gain (radio_voice_gain); the clip itself, to the bit, is what it was."""
    rng = np.random.default_rng(7)
    t = np.arange(4 * RATE) / RATE
    signals = [speech(4.0), page_tx(3).astype(np.float32), 0.4 * (1 + speech(4.0, 2) / 0.35),
               0.05 * rng.standard_normal(3 * RATE), np.zeros(RATE), np.zeros(40), 0.3 * np.sin(2 * np.pi * 2500 * t)]
    for x in signals:
        x = np.asarray(x, np.float32)
        assert np.array_equal(radio_voice(x, deemph=deemph, nr=nr), _frozen_radio_voice(x, deemph=deemph, nr=nr))
        z, g = radio_voice_gain(x, deemph=deemph, nr=nr)
        assert np.array_equal(z, _frozen_radio_voice(x, deemph=deemph, nr=nr))


# -- the #1059 delta review: a burst never holds the gain down (F3b); AM's carrier is the transmission's ------------

@pytest.mark.parametrize("burst_s", [0.05, 0.1, 0.3])
def test_a_static_burst_never_holds_the_gain_down(burst_s):
    """F3b: FM at the clip's own gain, a loud static burst at 4 s (a mobile picket-fencing, a squelch crash). The
    escape needs clipping that lasts (0.5 s of speech blocks in a row, still clipping now), so the burst is left to
    the soft clip; and a ceiling lowered once comes back up after 1.5 s without clipping. On 471b8b22: -2.5 / -2.7 /
    -11.6 dB for the rest of the stream. Now within 1 dB of the gain before the burst by 3 s after it."""
    x = speech(10.0, 4)
    z, g = radio_voice_gain(x.astype(np.float32))
    b = x.copy()
    i = 4 * RATE
    b[i:i + int(burst_s * RATE)] += 0.5 * np.random.default_rng(3).standard_normal(int(burst_s * RATE))

    def trace(sig):
        v = Voice(False, g, liveaudio.clip_offset_db(z))                # (seeded as its channel's clips would)
        out = []
        for k in range(0, len(sig), CHUNK):
            v(sig[k:k + CHUNK])
            out.append(v.gain_db)
        return np.array(out), v
    clean, _ = trace(x)
    hit, v = trace(b)
    t = np.arange(1, len(hit) + 1) * CHUNK / RATE
    late = t >= 4.0 + burst_s + 3.0
    print(f"\n{burst_s:.2f} s burst: gain {hit[np.searchsorted(t, 4.0) - 1]:.2f} dB before, lowest after "
          f"{hit[t >= 4.0].min():.2f} (without the burst {clean[t >= 4.0].min():.2f}), 3 s after "
          f"{hit[late][0]:.2f} (without {clean[late][0]:.2f}); ceiling {v.ceiling_db - v.seed_db:+.1f} over the seed")
    assert np.all(np.abs(hit[late] - clean[late]) <= 1.0)
    assert v.ceiling_db == v.seed_db + liveaudio.DRIFT_DB


@pytest.mark.parametrize("cn", [4.0, 8.0, 40.0])
def test_airband_plays_its_clips_level_after_the_key_up(cn):
    """AM: the carrier the envelope is taken over is the transmission's from its first sample after the pre-roll
    (which has no carrier). Seeded from the pre-roll, the start played several dB hot, tripped the escape and held the
    stream 1.5-3.6 dB under its clip (carrier / noise 4, 8, 40: -1.45 / -3.26 / -3.63 dB). Through the real carrier
    squelch: the second half within 0.5 dB of the clip, the gain never escapes."""
    from sizeup.radio.am import CarrierSquelch, finish
    from sizeup.radio.fm import Channel
    from sizeup.radio.tap import LiveTap, TapSquelch
    from tests.test_live_audio import Clock, Sink, frames
    rng = np.random.default_rng(int(cn))
    noise = 0.01

    def tx(seed, s=6.0):
        t = np.arange(int(s * RATE)) / RATE
        return cn * noise * (1 + 0.2 * np.sin(2 * np.pi * 0.4 * t + seed)) * (1 + speech(s, seed) / 0.35) \
            + noise * np.abs(rng.standard_normal(len(t)))

    quiet = lambda s: noise * np.abs(rng.standard_normal(int(s * RATE)))     # noqa: E731
    clock = Clock()

    def run(sq, x):
        segs = []
        for f in frames(x):
            clock.t += FRAME / RATE
            s = sq.feed(f)
            if s is not None:
                segs.append(s if s.audio.size or not getattr(s, "pending", None) else finish(s))
        return segs
    teach = run(CarrierSquelch(clock=clock), np.concatenate([quiet(3.0)] + [np.concatenate([tx(s), quiet(1.5)])
                                                                             for s in range(1, 5)]))
    assert len(teach) == 4
    a = liveaudio.LiveAudio(lambda _l: "airband", lambda _l: True, clock=clock)
    for seg in teach:
        z, g = radio_voice_gain(seg.audio, deemph=False)
        a.learn("HPN Tower", liveaudio.sid_of("HPN Tower", seg.start), g, z, carrier_dbfs=seg.carrier_dbfs)
    sink = Sink(clock)
    a.sink, a.wanted = sink, lambda key: True
    tap = LiveTap(lambda _l: "airband", None, None, clock=clock)
    tap.audio = a
    voices = []
    real = Voice.__init__

    def keep(self, *args, **kw):
        real(self, *args, **kw)
        voices.append(self)
    Voice.__init__ = keep
    try:
        [seg] = run(TapSquelch(CarrierSquelch(clock=clock), tap, Channel(118.575, "HPN Tower")),
                    np.concatenate([quiet(3.0), tx(1008, 8.0), quiet(1.5)]))
    finally:
        Voice.__init__ = real
    [meta] = sink.admits
    y = np.concatenate([liveaudio.mulaw_decode(d["data"]) for _t, d in sink.chunks[meta["sid"]]]).astype(float)
    c = np.asarray(radio_voice(seg.audio, deemph=False), float)
    [v] = voices
    d = speech_dbfs(y[len(y) // 2:], OUT_RATE) - speech_dbfs(c[len(c) // 2:], RATE)
    print(f"\ncarrier/noise {cn:.0f}: second half live - clip {d:+.2f} dB; gain {v.seed_db:.2f} -> {v.gain_db:.2f}, "
          f"ceiling {v.ceiling_db - v.seed_db:+.1f} over the seed")
    assert abs(d) < 0.5
    assert v.ceiling_db == v.seed_db + liveaudio.DRIFT_DB                 # (never escaped)
