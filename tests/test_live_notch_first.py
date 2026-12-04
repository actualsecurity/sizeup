"""The live notch's first occurrence (sizeup/radio/livenotch.py, EARLY_*): a heterodyne starts with the carrier, a
talker's voice after the key-up, so a strong steady line that is there before the voice, carries the band with its
multiples and is no voice's harmonic is cut ~0.3 s in, not after the >1 s rule. HPN Tower's admin: "a tone for the
first second or so and then it is notched down". Airband only; a voice later in a transmission, a beat starting
mid-speech, FM and paging: as before. Synthetic audio only."""

from __future__ import annotations

import itertools
import time

import numpy as np

from sizeup.radio import livenotch
from sizeup.radio.amtones import detone
from sizeup.radio.fm import FRAME, RATE
from sizeup.radio.liveab import residual_tones
from sizeup.radio.liveaudio import Voice
from sizeup.stt import radio_voice
from tests.test_amtones import voice as _voice
from tests.test_live_notch_memory import held_vowel


def voice(*a, **k):
    v = _voice(*a, **k)
    return v if np.all(np.isfinite(v)) else np.zeros(len(v))


def envelope(a, cnr_db=20.0, seed=0):
    """An airband receiver's envelope: the modulation and noise cnr_db under it, a carrier, 80% at the peak."""
    a = a + np.random.default_rng(seed).standard_normal(len(a)) * 0.3 * 10 ** (-cnr_db / 20)
    return 0.05 * (1 + 0.8 * a / np.abs(a).max())


def first_cut(x, early=True, monkeypatch=None, lines="airband", am=True):
    """(the output, when the first cut began (s) or None); early=False: the first-occurrence looks off."""
    seen = livenotch.EARLY_SEEN
    if not early:
        livenotch.EARLY_SEEN = 10 ** 6
    try:
        v = Voice(am, lines=lines)
        out, first = [], None
        for i in range(0, len(x), FRAME):
            out.append(v(x[i:i + FRAME]))
            if first is None and v.notch.notched:
                first = (i + FRAME) / RATE
    finally:
        livenotch.EARLY_SEEN = seen
    return np.concatenate(out), first


def beat(f, harmonics, seconds, onset, speech_at, seed, rel_db=6.0):
    """A transmission: a beat at f with its harmonics [(h, dB re f)] from `onset`, a voice from `speech_at`."""
    n = int(seconds * RATE)
    t = np.arange(n) / RATE
    v = np.zeros(n)
    s0 = int(speech_at * RATE)
    v[s0:] = voice(seconds - speech_at, seed=seed)[:n - s0]
    b = sum(0.1 * np.sqrt(2) * 10 ** ((rel_db + r) / 20) * np.sin(2 * np.pi * f * h * t + h) for h, r in harmonics)
    return v + b * (t >= onset)


def residual(y, a, f):
    clip = radio_voice(detone(a), deemph=False)[::2]
    return max([o for hz, o in residual_tones(y[-len(clip):], clip) if abs(hz - f) < 6], default=0.0)


BEATS = [(300.0, [(1, 0)]), (335.0, [(1, 0), (2, -10)]), (420.0, [(1, 0), (2, -6), (3, -14)]),
         (488.6, [(1, 0), (2, -6), (3, -14)])]


def test_a_beat_before_the_voice_is_cut_in_a_third_of_a_second():
    """HPN-like beats (300-500 Hz, with a 2nd and 3rd harmonic), from the key-up, the voice 0.15-0.3 s later, 1.8-6.5 s
    transmissions, 10-20 dB of noise under the voice: cut 0.30 s in (was 1.0 s; a voice starting 0.15 s in can put a
    pitch neighbour by it and hold it to ~0.55 s), the A/B's residual line (+24-36 dB) gone or the time before the cut."""
    rows = []
    for (f, harm), seconds, speech_at, cnr in itertools.product(BEATS, (1.8, 3.0, 6.5), (0.15, 0.3), (20.0, 10.0)):
        seed = int(f) + int(seconds * 10)
        a = beat(f, harm, seconds, 0.0, speech_at, seed)
        x = envelope(a, cnr, seed)
        y0, t0 = first_cut(x, early=False)
        y1, t1 = first_cut(x)
        rows.append((t0, residual(y0, a, f), t1, residual(y1, a, f)))
    t0s, r0s, t1s, r1s = (np.array([r[i] for r in rows], float) for i in range(4))
    print(f"\n{len(rows)} beats before the voice: cut {np.median(t0s):.2f} -> {np.median(t1s):.2f} s (max {t1s.max():.2f}); "
          f"A/B residual median {np.median(r0s):+.1f} -> {np.median(r1s):+.1f} dB (max {r1s.max():+.1f})")
    assert np.median(t1s) <= 0.31 and np.mean(t1s <= 0.35) >= 0.9 and t1s.max() <= 0.6 and t0s.min() >= 0.9
    assert np.median(r1s) <= np.median(r0s) - 20 and r1s.max() <= 25.0


def test_a_beat_that_starts_mid_speech_is_left_to_the_one_second_rule():
    """A beat keyed up a second into the voice: not before the voice, so the first-occurrence looks never take it (the
    >1 s rule does, and the channel's memory next time)."""
    for f, harm in BEATS[:2]:
        a = beat(f, harm, 3.0, 1.0, 0.0, int(f))
        _y, t = first_cut(envelope(a))
        assert t is not None and t - 1.0 >= 0.9


def test_held_vowels_and_filled_pauses_at_the_key_up_are_never_cut_by_it():
    """Held vowels and filled pauses ("uhhh") at the key-up or 50-150 ms after it (0.7-3 s, drift 0-2%, tremor 0-1%,
    pitch 90-240 Hz), then the voice: the first-occurrence looks never cut one, nor sooner than the >1 s rule (a
    vowel's harmonics are a comb; its fundamental has a row of strong harmonics; a weak line is not the loud beat)."""
    bad = []
    grid = itertools.product((90.0, 130.0, 200.0, 240.0), (0.7, 1.5, 3.0), (0.0, 0.02), (0.0, 0.01), (0.0, 0.1))
    for n, (pitch, held, drift, tremor, lead) in enumerate(grid):
        x = np.concatenate([np.zeros(int(lead * RATE)), held_vowel(held, pitch, 9000 + n, drift, tremor),
                            voice(1.0, seed=9000 + n, f0=pitch)])
        x = envelope(x, 20.0, n)
        a, b = first_cut(x)[1], first_cut(x, early=False)[1]
        if a is not None and (b is None or a < b - 0.15):
            bad.append((pitch, held, drift, tremor, lead, a, b))
    assert bad == []


def test_monotone_talkers_at_the_key_up_are_never_cut_by_it():
    bad = 0
    for n, (pitch, move, lead) in enumerate(itertools.product((90.0, 160.0, 220.0), (0.02, 0.04), (0.0, 0.1))):
        x = envelope(np.concatenate([np.zeros(int(lead * RATE)), voice(2.5, seed=11000 + n, f0=pitch, move=move)]),
                     20.0, n)
        a, b = first_cut(x)[1], first_cut(x, early=False)[1]
        bad += a is not None and (b is None or a < b - 0.15)
    assert bad == 0


def test_fm_and_lines_after_the_first_moments_are_as_before():
    """FM traffic: a whine from the key-up waits the >1 s rule (the first-occurrence looks are airband only)."""
    t = np.arange(3 * RATE) / RATE
    x = voice(3.0, seed=4) * (t > 0.3) + 0.02 * np.sin(2 * np.pi * 2500.0 * t)
    _y, first = first_cut(x, lines="fm", am=False)
    assert first is None or first > 0.9


def test_the_first_occurrence_costs_little():
    """Its looks run only for the first EARLY_SPAN of a stream: over a 20 s stream, under half the voice's own cost
    (~0.1x on the dev Mac; looks that ran the whole stream would be ~30x more). With and without are measured in
    alternate rounds (the same load), and a fresh measurement is taken up to 3 times, so a loaded shared runner doesn't
    decide it (the CPU test in test_live_notch.py has the notch's whole)."""
    a = beat(488.6, BEATS[3][1], 20.0, 0.0, 0.3, 3)
    x = envelope(a)
    frames = len(x) / FRAME

    def cut(early):
        t0 = time.process_time()
        first_cut(x, early=early)
        return (time.process_time() - t0) / frames

    def voice_only():
        v = Voice(True)
        t0 = time.process_time()
        for i in range(0, len(x), FRAME):
            v(x[i:i + FRAME])
        return (time.process_time() - t0) / frames
    msgs = []
    for _attempt in range(3):
        on = off = base = 1e9
        for _ in range(3):                                           # interleaved: all three see the same load
            on, off, base = min(on, cut(True)), min(off, cut(False)), min(base, voice_only())
        msgs.append(f"first-occurrence looks: +{(on - off) * 1e3:.4f} ms per 50 ms frame "
                    f"(the voice: {base * 1e3:.3f} ms)")
        if on - off < 0.5 * base:
            break
    print("\n" + msgs[-1])
    assert on - off < 0.5 * base, msgs


def hum(seconds, f0, seed, jitter, tremor, formant, bw=40.0):
    """A hummed "mmm": one pitch (jitter, tremor at 5 Hz), its harmonics through one narrow nasal formant."""
    rng = np.random.default_rng(seed)
    n = int(seconds * RATE)
    t = np.arange(n) / RATE
    j = np.convolve(rng.standard_normal(n), np.ones(160) / np.sqrt(160), "same")
    ph = 2 * np.pi * np.cumsum(f0 * (1 + tremor * np.sin(2 * np.pi * 5.0 * t + rng.uniform(0, 6.3))
                                     + jitter * j / np.std(j))) / RATE
    x = sum(1 / (1 + ((h * f0 - formant) / bw) ** 2) * np.sin(h * ph) for h in range(1, 40) if h * f0 < 3500)
    x = x * np.minimum(1, np.minimum(t / 0.05, (seconds - t) / 0.05))
    return 0.1 * x / np.sqrt(np.mean(x ** 2))


def test_a_hummed_mmm_at_the_key_up_is_never_cut_by_it():
    """A low hum (80-110 Hz) through one narrow formant at 250-300 Hz: its dominant harmonic (270-320 Hz, a beat's range)
    carries the band and the harmonics either side are weak or under the roll-off, so no comb shows among the strong
    peaks (it was cut at 0.3 s in 30-32 of 96). A peak a pitch away (f x 1/2 ... 5/4, the pitch under the lowest
    peak) marks it a voice: never cut early."""
    bad = []
    for n, (f0, formant, jitter, tremor, cnr) in enumerate(itertools.product(
            (80.0, 90.0, 100.0, 110.0), (250.0, 275.0, 300.0), (0.002, 0.005), (0.0, 0.003), (30.0, 15.0))):
        x = envelope(np.concatenate([hum(1.5, f0, 500 + n, jitter, tremor, formant), voice(1.0, seed=500 + n, f0=f0)]),
                     cnr, n)
        a, b = first_cut(x)[1], first_cut(x, early=False)[1]
        if a is not None and (b is None or a < b - 0.15):
            bad.append((f0, formant, jitter, tremor, cnr, a, b))
    assert bad == []


def test_an_early_cut_line_is_remembered_only_once_it_has_held_2_4_s():
    """A line cut early starts at no steadiness (as a remembered or recalled one): a 1.8 s transmission's beat is not
    remembered (it held ~1.5 s), a 3 s one's is (2.4 s from its cut)."""
    from sizeup.radio.livenotch import LineMemory
    for seconds, kept in ((1.8, False), (2.0, False), (3.0, True)):
        mem = LineMemory(lambda: 1000.0)
        x = envelope(beat(335.0, [(1, 0)], seconds, 0.0, 0.3, 17), 20.0, 17)
        v = Voice(True, lines="airband", memory=mem)
        first = None
        for i in range(0, len(x), FRAME):
            v(x[i:i + FRAME])
            if first is None and v.notch.notched:
                first = (i + FRAME) / RATE
        assert first is not None and first <= 0.35
        assert bool(mem.snapshot()) == kept, seconds
