"""The live voice filter (sizeup/radio/liveaudio.py Voice, #1008) sounds like the clip (sizeup/stt.py radio_voice, as
App._keep_clip calls it: de-emphasis for FM traffic and paging, none for airband). Synthetic audio only.

#1008: the old 127-tap FIR at 16 kHz could not make the clip's 200-300 Hz edge (100 Hz only 15 dB under 1 kHz), so a
CTCSS tone buzzed under the live voice that the clip never has."""

from __future__ import annotations

import time

import numpy as np
import pytest

from sizeup.radio import liveaudio
from sizeup.radio.fm import FRAME, RATE
from sizeup.radio.liveaudio import OUT_RATE, Voice
from sizeup.stt import DEEMPH_TAU, TARGET_DBFS, radio_voice

CHUNK = FRAME * liveaudio.CHUNK_FRAMES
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


def live(x, am=False):
    """As the lane runs it: one Voice per stream, a 250 ms chunk at a time."""
    v = Voice(am)
    return np.concatenate([v(x[i:i + CHUNK]) for i in range(0, len(x), CHUNK)])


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
    clip. The old live filter left it 10-32 dB under the voice (a buzz); the clip and the new one 60+ up to 186 Hz."""
    x = speech()
    x = x + 0.12 * 0.3 * np.sin(2 * np.pi * hz * np.arange(len(x)) / RATE)
    y = live(x)[OUT_RATE // 2:]
    c = np.asarray(radio_voice(x.astype(np.float32)), float)[RATE // 2:]
    print(f"\n{hz} Hz CTCSS: live {lockin_db(y, hz, OUT_RATE):+.1f} dB, clip {lockin_db(c, hz, RATE):+.1f} dB re the voice")
    assert lockin_db(y, hz, OUT_RATE) < (-60 if hz <= 186 else -30)      # (the old filter: 67 Hz -31.6 dB)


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
    x = speech(8.0)
    if am:
        x = 0.4 * (1 + x / 0.35)
    y = live(x, am)[OUT_RATE // 2:]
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


def test_an_am_fading_carrier_does_not_click_at_the_chunk_edges():
    """The carrier taken out (an AM stream) moves smoothly across a chunk, not in a step at its edge (which clicked
    4 times a second on a fading carrier)."""
    t = np.arange(4 * RATE) / RATE
    env = 0.4 * (1 + 0.3 * np.sin(2 * np.pi * 0.8 * t))         # no voice: a carrier fading 30%
    v = Voice(True)
    v.speech = 10 ** (TARGET_DBFS / 20) * liveaudio.P90_OVER  # (the gain held at 1)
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


def test_a_pages_key_up_is_not_soft_clipped():
    """#1050: loud pre-roll noise, then tone A (1 s), tone B (3 s), then voice. The AGC's slow attack plus its +4.5 dB
    target drove 11% of tone A past the tanh knee (peak -0.1 dBFS; the clip's is -7). Now tone A is under the knee
    (< 0.5% over, peak within 3 dB of the clip's)."""
    rng = np.random.default_rng(5)
    t = lambda s: np.arange(int(s * RATE)) / RATE
    x = np.concatenate([rng.normal(0, 0.08, 2 * RATE), 0.3 * np.sin(2 * np.pi * 1082 * t(1.0)),
                        0.3 * np.sin(2 * np.pi * 1433 * t(3.0)), speech(3.0)])
    y = live(x)
    c = np.asarray(radio_voice(x.astype(np.float32)), float)
    a = y[OUT_RATE * 2:OUT_RATE * 3]
    ca = c[RATE * 2:RATE * 3]
    print(f"\ntone A: live peak {20 * np.log10(np.abs(a).max()):+.1f} dBFS, clip {20 * np.log10(np.abs(ca).max()):+.1f}; "
          f"{np.mean(np.abs(a) > 0.6):.2%} past the knee")
    assert np.mean(np.abs(a) > 0.6) < 0.005
    assert 20 * np.log10(np.abs(a).max()) <= 20 * np.log10(np.abs(ca).max()) + 3
    b = y[OUT_RATE * 4:OUT_RATE * 6]                            # tone B, settled: it is not left quiet
    assert 20 * np.log10(np.abs(b).max()) > -16


def test_a_weak_periodic_tone_is_kept():
    """South 2's weak 990 Hz periodic tone (a real signal, not static) is neither gated nor notched."""
    t = np.arange(4 * RATE) / RATE
    x = 0.02 * np.sin(2 * np.pi * 990 * t) * (np.sin(2 * np.pi * 2 * t) > 0)
    y = live(x)[OUT_RATE // 2:]
    assert lockin_db(y, 990.0, OUT_RATE) > -12 and np.abs(y).max() > 0.05
