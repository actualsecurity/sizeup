"""A channel's line memory (sizeup/radio/livenotch.py LineMemory, #1143): a beat the live notch confirmed (the >1 s
rule) is cut after two looks when it comes back in the channel's next transmissions. HPN Tower's are 2-3 s: with the
>1 s rule alone about half of each beat played (the production A/B: +27/+28 dB over the clip). Synthetic audio only."""

from __future__ import annotations

import itertools

import numpy as np

from sizeup.radio import livenotch
from sizeup.radio.amtones import detone
from sizeup.radio.fm import FRAME, RATE
from sizeup.radio.liveab import residual_tones
from sizeup.radio.liveaudio import Voice
from sizeup.radio.livenotch import LineMemory
from sizeup.stt import radio_voice
from tests.test_amtones import voice
from tests.test_live_notch import envelope, with_tones


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def stream(x, memory, am=True, lines="airband"):
    """One transmission through a stream's Voice, frame by frame: (output, when the first cut began (s) or None)."""
    v = Voice(am, lines=lines, memory=memory)
    out, first = [], None
    for i in range(0, len(x), FRAME):
        out.append(v(x[i:i + FRAME]))
        if first is None and v.notch.notched:
            first = (i + FRAME) / RATE
    v.finish()                                                          # (LiveAudio: the clip made)
    return np.concatenate(out), first


def beat_tx(k, f=335.0, seconds=2.5, rel_db=6.0):
    """An HPN-style transmission: a voice with a beat (rel_db over it) from the key-up to the end."""
    return with_tones(voice(seconds, seed=200 + k), [(f, rel_db)])


def residual(y, a, f):
    """The A/B's residual line at f (radio/liveab.py residual_tones: dB over the floor where the clip has it 10 dB
    weaker or not at all), 0 when none."""
    clip = radio_voice(detone(a), deemph=False)[::2]
    return max([o for hz, o in residual_tones(y[-len(clip):], clip) if abs(hz - f) < 6], default=0.0)


def test_a_recurring_beat_is_cut_fast_from_the_second_transmission():
    """Four 2.5 s transmissions with the same aircraft's beat (drifting 0.3 Hz from one to the next), 30 s apart: the
    first is cut after the >1 s rule; from the second on, two looks (0.4 s). The A/B's residual line drops from
    ~+27-36 dB to none or the 0.4 s before the cut."""
    clock = Clock()
    mem = LineMemory(clock)
    got = []
    for k in range(4):
        f = 335.0 + 0.3 * k
        a = beat_tx(k, f)
        y, first = stream(envelope(a), mem)
        y0, first0 = stream(envelope(a), None)
        got.append((first, residual(y, a, f), first0, residual(y0, a, f)))
        clock.t += 30.0
    print("\n(cut s, A/B residual dB) with memory / without: "
          + "; ".join(f"{a:.2f} s {b:+.1f} / {c:.2f} s {d:+.1f}" for a, b, c, d in got))
    assert got[0][0] > 0.9                                              # (the first: the >1 s rule)
    for first, res, first0, res0 in got[1:]:
        assert first <= 0.45 and first0 > 0.9
        assert res0 >= 20.0 and res <= res0 - 10.0


def test_a_beat_that_moved_past_the_tolerance_is_not_pre_cut():
    clock = Clock()
    mem = LineMemory(clock)
    stream(envelope(beat_tx(0, 335.0)), mem)
    clock.t += 30.0
    _y, first = stream(envelope(beat_tx(1, 340.0)), mem)               # (5 Hz off: over 0.4% and 2 Hz)
    assert first > 0.9


def test_the_memory_expires():
    clock = Clock()
    mem = LineMemory(clock)
    stream(envelope(beat_tx(0)), mem)
    assert len(mem.snapshot()) == 1
    clock.t += livenotch.MEMORY_S + 1
    assert mem.snapshot() == []
    _y, first = stream(envelope(beat_tx(1)), mem)
    assert first > 0.9


def test_only_confirmed_lines_are_remembered_and_at_most_eight():
    """A tone shorter than the >1 s rule is never remembered; a remembered line cut fast refreshes the memory only once
    it has held as long as a new line must; the memory keeps MEMORY_MAX lines, the oldest going."""
    clock = Clock()
    mem = LineMemory(clock)
    v0 = voice(2.5, seed=3)
    rms = np.sqrt(np.mean(v0[np.abs(v0) > 1e-3] ** 2))
    t = np.arange(len(v0)) / RATE
    short = v0 + 2 * rms * np.sqrt(2) * np.sin(2 * np.pi * 700 * t) * (t < 0.7)
    stream(envelope(short), mem)
    assert mem.snapshot() == []
    stream(envelope(beat_tx(0)), mem)
    [m] = mem.snapshot()
    t0 = m["t"]
    clock.t += 30.0
    a = with_tones(voice(1.0, seed=9), [(335.0, 6.0)])[:int(0.75 * RATE)]
    _y, first = stream(envelope(a), mem)                                # (cut fast, gone before it held 1 s)
    assert first is not None and mem.snapshot()[0]["t"] == t0
    for i in range(12):
        clock.t += 1.0
        mem.confirm(500.0 + 40 * i, 16.0, 40.0)
    assert len(mem.snapshot()) == livenotch.MEMORY_MAX
    assert min(m["f0"] for m in mem.snapshot()) > 600.0                 # (the oldest went)


def held_vowel(seconds, f0, seed, drift, tremor, jitter=0.005):
    rng = np.random.default_rng(seed)
    n = int(seconds * RATE)
    t = np.arange(n) / RATE
    j = np.convolve(rng.standard_normal(n), np.ones(160) / np.sqrt(160), "same")
    pitch = f0 * (1 + drift * t / seconds + tremor * np.sin(2 * np.pi * 5.0 * t + rng.uniform(0, 6.3))
                  + jitter * j / np.std(j))
    ph = 2 * np.pi * np.cumsum(pitch) / RATE
    formants = ((700, 1200, 2600), (300, 2300, 3000), (500, 900, 2500), (400, 2000, 2700))[seed % 4]
    x = sum(sum(1 / (1 + ((h * f0 - F) / 90) ** 2) for F in formants) / h ** 0.5 * np.sin(h * ph)
            for h in range(1, 40) if h * f0 < 3500)
    x = x * np.minimum(1, np.minimum(t / 0.05, (seconds - t) / 0.05))
    return 0.1 * x / np.sqrt(np.mean(x ** 2))


def test_held_vowels_on_a_remembered_line_are_cut_no_more_than_without_memory():
    """A remembered 300 Hz beat; held vowels (0.7-2 s, drift 0-2%, tremor 0-1%) whose 2nd or 3rd harmonic lands on it
    (0-1.5 Hz off), at the key-up (a filled pause) and after a word: cut no more often than with no memory (a
    remembered line is cut fast only in the stream's first second, and never when it sits in a steady comb)."""
    clock = Clock()
    base = LineMemory(clock)
    stream(envelope(beat_tx(5, 300.0)), base)
    [m] = base.snapshot()

    def fresh():
        mem = LineMemory(clock)
        mem.confirm(m["f0"], m["bw"], m["level"])
        return mem
    grid = list(itertools.product((100.0, 150.0), (0.0, 1.5), (0.7, 1.0, 2.0), (0.0, 0.02), (0.0, 0.01)))
    counts = {}
    for where in ("key-up", "after a word"):
        with_m = without = 0
        for n, (pitch, off, held, drift, tremor) in enumerate(grid):
            f0 = (300.0 + off) * pitch / 300.0
            vowel = held_vowel(held, f0, n, drift, tremor)
            after = voice(1.0, seed=n + 500, f0=f0)
            x = np.concatenate([vowel, after] if where == "key-up" else [voice(1.0, seed=n, f0=f0), vowel, after])
            x = envelope(x + 0.002 * np.random.default_rng(n).standard_normal(len(x)))
            with_m += stream(x, fresh())[1] is not None
            without += stream(x, None)[1] is not None
        counts[where] = (with_m, without)
    print(f"\nheld vowels on a remembered line, cut with memory / without (of {len(grid)}): {counts}")
    assert all(a <= b for a, b in counts.values())


def test_fms_alert_rule_still_wins():
    """A remembered FM whine at 2000 Hz; then a loud tone at 2000 Hz (an alert, over the voice): never cut."""
    clock = Clock()
    mem = LineMemory(clock)
    v0 = voice(4.0, seed=21)
    stream(with_tones(v0, [(2000.0, -12.0)]), mem, am=False, lines="fm")
    assert [round(m["f0"]) for m in mem.snapshot()] == [2000]
    clock.t += 20.0
    _y, first = stream(with_tones(voice(4.0, seed=22), [(2000.0, 6.0)]), mem, am=False, lines="fm")
    assert first is None


def test_paging_has_no_memory():
    """Paging streams get no notch and no memory; traffic and airband streams each get their channel's own."""
    from tests.test_live_audio import Rig, hiss, keyed
    from tests.test_live_voice import page_tx
    r = Rig("South 2", kind="paging")
    r.feed(hiss(3.0))
    r.feed(np.concatenate([keyed(page_tx(5)), hiss(1.5)]))
    assert r.sink.admits and r.audio.memories == {}
    r = Rig("FG1", kind="traffic")
    r.feed(hiss(3.0))
    r.feed(np.concatenate([keyed(voice(2.0, seed=1)), hiss(1.5)]))
    assert r.sink.admits and list(r.audio.memories) == ["FG1"]


def test_the_same_however_the_stream_is_cut():
    clock = Clock()
    mem = LineMemory(clock)
    stream(envelope(beat_tx(0)), mem)
    x = envelope(beat_tx(1, 335.3))
    a = Voice(True, lines="airband", memory=mem)
    b = Voice(True, lines="airband", memory=mem)
    ya = np.concatenate([a(x[i:i + FRAME]) for i in range(0, len(x), FRAME)])
    yb = np.concatenate([b(x[i:i + 5 * FRAME]) for i in range(0, len(x), 5 * FRAME)])
    assert np.allclose(a.notch.notched, b.notch.notched, atol=0.01) and len(a.notch.notched) == 1   # (AM: its carrier per chunk)
    assert len(ya) == len(yb)


def recurring(tones, n=4):
    """n transmissions of 2.5 s, 30 s apart, with these beats [(Hz, dB over the voice)] drifting 0.1% each time:
    [(cut at s, A/B residual dB)] with the memory."""
    clock = Clock()
    mem = LineMemory(clock)
    got = []
    for k in range(n):
        tt = [(f * (1 + 0.001 * k), rel) for f, rel in tones]
        a = with_tones(voice(2.5, seed=200 + k), tt)
        y, first = stream(envelope(a), mem)
        got.append((first, residual(y, a, tt[0][0])))
        clock.t += 30.0
    return got, mem


def test_a_beat_with_its_harmonics_is_cut_fast_too():
    """A beat's own 2nd and 3rd harmonics (amtones' survey: a 2nd on 9 of 21 real tones) are not a voice's comb: 335 Hz
    with its 2nd at -10 dB, and the #1126 HPN case (488.6 Hz, its 2nd and 3rd), cut 0.4 s in from the 2nd
    transmission, all their lines remembered."""
    for tones in ([(335.0, 6.0), (670.0, -4.0)], [(488.6, 6.0), (977.2, 0.0), (1465.8, -8.0)]):
        got, mem = recurring(tones)
        print(f"\n{tones[0][0]:g} Hz and harmonics: {[(round(a, 2), b) for a, b in got]}")
        assert len(mem.snapshot()) == len(tones)
        assert got[0][0] > 0.9 and all(first <= 0.45 for first, _r in got[1:])


def test_a_held_vowel_on_any_harmonic_of_a_remembered_line_is_cut_no_more_than_without():
    """A held vowel at the key-up (1.0 s, drift 0-1%, tremor 0-1%, pitch 100 or 130 Hz), a remembered beat exactly on
    its harmonic h, for h = 2 to 8 (a comb guard looking for f +/- f / k, k <= 4, missed h = 5 and 7): the voice's
    pitch spacing beside it is found whatever h; cut no more often than with no memory."""
    clock = Clock()
    bases = {}

    def fresh(fl):
        if fl not in bases:
            m0 = LineMemory(clock)
            stream(envelope(with_tones(voice(2.5, seed=5), [(fl, 6.0)])), m0)
            bases[fl] = m0.snapshot()
        mem = LineMemory(clock)
        for m in bases[fl]:
            mem.confirm(m["f0"], m["bw"], m["level"])
        return mem
    rows = []
    for h in range(2, 9):
        w = wo = 0
        for i, (pitch, drift, tremor) in enumerate(itertools.product((100.0, 130.0), (0.0, 0.01), (0.0, 0.01))):
            seed = 1000 * h + i
            x = np.concatenate([held_vowel(1.0, pitch, seed, drift, tremor), voice(1.0, seed=seed, f0=pitch)])
            x = envelope(x + 0.002 * np.random.default_rng(seed).standard_normal(len(x)))
            w += stream(x, fresh(h * pitch))[1] is not None
            wo += stream(x, None)[1] is not None
        rows.append((h, w, wo))
    print(f"\nheld vowel on harmonic h of a remembered line, cut with memory / without (of 8): {rows}")
    assert all(w <= wo for _h, w, wo in rows)


def test_a_held_vowel_cut_by_the_one_second_rule_is_never_remembered():
    """A 1.75 s held vowel at the key-up is cut by the >1 s rule (its harmonics are steady) and let go after it: it
    never held 2.4 s nor to the end of the transmission, so it never goes into the memory."""
    cut = 0
    for s in range(10):
        f0 = (100.0, 120.0, 150.0, 180.0)[s % 4]
        mem = LineMemory(Clock())
        x = envelope(np.concatenate([held_vowel(1.75, f0, 3000 + s, 0.0, 0.0), voice(1.0, seed=3000 + s, f0=f0)]))
        cut += stream(x, mem)[1] is not None
        assert mem.snapshot() == [], s
    assert cut >= 5                                                     # (the >1 s rule did cut them)


def test_a_two_second_transmissions_beat_is_remembered_at_its_end():
    """A 2 s transmission's beat is cut at ~1 s and held 1 s, not 2.4 s: remembered when the transmission ends with it
    still cut (finish: LiveAudio, once its clip is made), not before."""
    mem = LineMemory(Clock())
    a = with_tones(voice(2.0, seed=41), [(410.0, 6.0)])
    v = Voice(True, lines="airband", memory=mem)
    x = envelope(a)
    for i in range(0, len(x), FRAME):
        v(x[i:i + FRAME])
    assert v.notch.notched and mem.snapshot() == []
    v.finish()
    assert [round(m["f0"]) for m in mem.snapshot()] == [410]
