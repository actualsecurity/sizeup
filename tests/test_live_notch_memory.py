"""A channel's line memory (sizeup/radio/livenotch.py LineMemory, #1143): a beat the live notch confirmed (the >1 s
rule) is cut after two looks when it comes back in the channel's next transmissions. HPN Tower's are 2-3 s: with the
>1 s rule alone about half of each beat played (the production A/B: +27/+28 dB over the clip). Synthetic audio only."""

from __future__ import annotations

import itertools

import numpy as np
import pytest

from sizeup.radio import livenotch
from sizeup.radio.amtones import detone
from sizeup.radio.fm import FRAME, RATE
from sizeup.radio.liveab import residual_tones
from sizeup.radio.liveaudio import Voice
from sizeup.radio.livenotch import LineMemory, LineNotch
from sizeup.stt import radio_voice
from tests.test_amtones import voice
from tests.test_live_notch import envelope, with_tones


@pytest.fixture(autouse=True)
def _no_first_occurrence(monkeypatch):
    """The memory's own tests: the first-occurrence looks (a beat before the voice, cut in ~0.3 s) off, so a line never
    seen before waits the >1 s rule, the baseline the memory is measured against."""
    monkeypatch.setattr(livenotch, "EARLY_SEEN", 10 ** 6)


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
        a = beat_tx(k, f, seconds=3.0 if k == 0 else 2.5)              # (a 3 s one seeds it: 2.4 s steady)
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
    stream(envelope(beat_tx(0, seconds=3.0)), mem)
    [m] = mem.snapshot()
    t0 = m["t"]
    clock.t += 30.0
    a = with_tones(voice(1.0, seed=9), [(335.0, 6.0)])[:int(0.75 * RATE)]
    _y, first = stream(envelope(a), mem)                                # (cut fast, gone before it held 1 s)
    assert first is not None and mem.snapshot()[0]["t"] == t0
    fs = [600.0 * 1.17 ** i for i in range(12)]                         # (no voice's comb among them, nor with 335)
    assert livenotch.voice_set([335.0] + fs) == set()
    for f in fs:
        clock.t += 1.0
        mem.confirm(f, 16.0, 40.0)
    assert len(mem.snapshot()) == livenotch.MEMORY_MAX
    assert min(m["f0"] for m in mem.snapshot()) > fs[3] + 1              # (the oldest went, the 335 Hz line first)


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
        a = with_tones(voice(3.0 if k == 0 else 2.5, seed=200 + k), tt)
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


def test_a_vowel_only_transmission_is_never_remembered():
    """A transmission that is only a held vowel ("uhhh", 1.2-2 s, any pitch): its harmonics may be cut by the >1 s rule,
    never remembered (under 2.4 s steady; and never a voice's harmonics, voice_set)."""
    for s in range(12):
        f0, held = (100.0, 120.0, 150.0, 180.0)[s % 4], (1.2, 1.5, 2.0)[s % 3]
        mem = LineMemory(Clock())
        stream(envelope(held_vowel(held, f0, 4000 + s, 0.0, 0.0) + 0.002 * np.random.default_rng(s).standard_normal(
            int(held * RATE))), mem)
        assert mem.snapshot() == [], (f0, held)


def test_a_voices_harmonics_are_never_remembered_nor_cut_fast():
    """voice_set: 3 or more lines on one comb whose pitch (80-300 Hz) is under the lowest, harmonic numbers with no
    common factor; a beat's own harmonics (335 / 670 / 1005: 335 Hz's comb) are not. Confirming a third of a talker's
    harmonics drops them all; a memory that holds them anyway (poisoned) never fast-cuts that talker's next "uhhh"."""
    from sizeup.radio.livenotch import voice_set
    assert voice_set([300.0, 400.0, 500.0]) == {0, 1, 2} and voice_set([300.0, 500.0, 700.0]) == {0, 1, 2}
    assert voice_set([335.0, 670.0, 1005.0]) == set() and voice_set([488.6, 977.2, 1465.8]) == set()
    assert voice_set([250.0, 500.0, 750.0]) == set() and voice_set([330.0, 440.0]) == set()
    clock = Clock()
    mem = LineMemory(clock)
    for f in (360.0, 480.0, 600.0):                                     # (a 120 Hz talker's 3rd, 4th, 5th)
        mem.confirm(f, 12.0, 40.0)
    assert mem.snapshot() == []
    # poisoned anyway: that talker's 3rd to 7th harmonics at the level of its held vowel's
    for f in (360.0, 480.0, 600.0, 720.0, 840.0):
        mem._lines.append({"f0": f, "bw": 12.0, "level": 45.0, "t": clock.t})
    assert all(k["used"] for k in LineNotch("airband", mem).known)         # (all ignored)
    worse = 0
    for s in range(10):
        y = envelope(np.concatenate([held_vowel(1.2, 120.0, 5000 + s, 0.0, 0.0), voice(1.0, seed=5000 + s, f0=120.0)]))
        a, b = stream(y, mem)[1], stream(y, None)[1]
        worse += a is not None and (b is None or a < b - 0.1)
    assert worse == 0


def test_the_harmonic_grid_with_a_busy_memory_is_cut_no_more_than_without():
    """The h = 2..8 grid (a held vowel at the key-up on harmonic h of a remembered line), with that line alone and with
    a busy memory (also 335 / 670 / 1005 Hz and 488.6 / 977.2 / 1465.8 Hz beats): no more cuts than with no memory."""
    clock = Clock()
    m0 = LineMemory(clock)
    stream(envelope(with_tones(voice(3.0, seed=5), [(1000.0, 6.0)])), m0)
    [ref] = m0.snapshot()
    busy = [(335.0, 670.0, 1005.0), (488.6, 977.2, 1465.8)]
    rows = []
    for h in range(2, 9):
        counts = [0, 0, 0]
        for i, (pitch, tremor) in enumerate(itertools.product((100.0, 130.0), (0.0, 0.01))):
            seed = 7000 + 10 * h + i
            x = envelope(np.concatenate([held_vowel(1.0, pitch, seed, 0.0, tremor), voice(1.0, seed=seed, f0=pitch)]))
            for j, extra in enumerate(((), [f for fam in busy for f in fam])):
                mem = LineMemory(clock)
                mem.confirm(h * pitch, ref["bw"], ref["level"])
                for f in extra:
                    mem.confirm(f, ref["bw"], ref["level"])
                counts[j] += stream(x, mem)[1] is not None
            counts[2] += stream(x, None)[1] is not None
        rows.append((h, *counts))
    print(f"\nh: cut with the line alone / with a busy memory / with none (of 4): {rows}")
    assert all(a <= c and b <= c for _h, a, b, c in rows)
