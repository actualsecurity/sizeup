"""The live voice's steady-tone notch (sizeup/radio/livenotch.py, in radio/liveaudio.py Voice): the clip's tone notches
(radio/amtones.py detone for airband, stt.notch_lines for FM traffic), streamed, so a tone the clip has not got is not
played live either. Never on a paging channel. Synthetic audio only.

HPN Tower, 2026-12-03: one aircraft's transmissions carried a heterodyne at about 489 Hz with its 2nd and 3rd
harmonics; the clips (and speech-to-text) had it notched out at the station, the live stream played it over the voice."""

from __future__ import annotations

import time

import numpy as np
import pytest

from sizeup.radio import liveaudio, livenotch
from sizeup.radio.amtones import TONE_BAND, TONE_NEIGH_HZ, TONE_OVER_DB, TONE_Q, detone
from sizeup.radio.fm import FRAME, RATE
from sizeup.radio.liveaudio import OUT_RATE, Voice
from sizeup.radio.livenotch import LineNotch, _Line
from sizeup.stt import LINE_BAND, LINE_HALF_HZ, LINE_OVER_DB, radio_voice
from tests.test_amtones import voice

CHUNK = FRAME * liveaudio.CHUNK_FRAMES
SETTLE_S = 1.6          # a line is cut ~1.1-1.3 s after it starts (steady over 1 s): measured from here on


def tone(seconds, f, amp, start=0.0, stop=None, phase=0.0):
    t = np.arange(int(seconds * RATE)) / RATE
    y = amp * np.sin(2 * np.pi * f * t + phase)
    y[(t < start) | (t >= (stop if stop is not None else seconds + 1))] = 0
    return y


def with_tones(v, tones):
    """v plus steady tones [(Hz, dB over the voice's RMS while talking)]."""
    rms = np.sqrt(np.mean(v[np.abs(v) > 1e-3] ** 2))
    return v + sum(tone(len(v) / RATE, f, rms * np.sqrt(2) * 10 ** (rel / 20), phase=i) for i, (f, rel) in enumerate(tones))


def envelope(a):
    """An airband receiver's envelope for modulation a: a carrier, 80% at a's peak."""
    return 0.05 * (1 + 0.8 * a / np.abs(a).max())


def live(x, am=True, lines="airband", chunk=CHUNK):
    v = Voice(am, lines=lines)
    return np.concatenate([v(x[i:i + chunk]) for i in range(0, len(x), chunk)]), v


def tone_db(y, f, rate, t0=SETTLE_S):
    """A steady tone's level in y (from t0 on), dB re y's RMS there."""
    y = np.asarray(y, float)[int(t0 * rate):]
    t = np.arange(len(y)) / rate
    amp = 2 * abs(np.mean(y * np.exp(-2j * np.pi * f * t)))
    return 20 * np.log10(amp / np.sqrt(2) / np.sqrt(np.mean(y ** 2)) + 1e-15)


# -- the rules are the clip's ----------------------------------------------------------------------------------------

def test_the_rules_are_the_clips():
    (lo, hi), over, neigh, q, _w, alert = livenotch.LINE_RULES["airband"]
    assert not alert                                                    # (a beat as loud as the voice: cut)
    assert lo == TONE_BAND[0] and over == TONE_OVER_DB and neigh == TONE_NEIGH_HZ and q == TONE_Q
    assert hi == livenotch.TOP_HZ == liveaudio.BAND_TOP[0]                # (the live band's flat part)
    (lo, hi), over, neigh, q, w, alert = livenotch.LINE_RULES["fm"]
    assert alert                                                        # (FM: a loud line is a signal)
    assert lo == LINE_BAND[0] and over == LINE_OVER_DB and w == 2 * LINE_HALF_HZ
    assert hi == livenotch.FM_TOP_HZ and hi + neigh <= liveaudio.BAND_TOP[1]      # (to the live band's top)
    assert liveaudio.NOTCH_RULE == {"airband": "airband", "fm": "fm"}     # (never "paging")
    assert livenotch.RATE == OUT_RATE


def test_the_notch_filter():
    """One line: two 2nd-order sections (|H|^2, as detone): over 40 dB deep at its frequency, flat (0.2 dB) an octave
    away, its -6 dB points f0 / Q apart (amtones.notch_gain's)."""
    def gain(f, f0=489.0):
        ln = _Line(f0, f0 / TONE_Q, 0, 0.0)
        ln.mix = 1.0
        t = np.arange(4 * OUT_RATE) / OUT_RATE
        y = ln.run(np.sin(2 * np.pi * f * t))[OUT_RATE:]
        return 20 * np.log10(2 * abs(np.mean(y * np.exp(-2j * np.pi * f * t[OUT_RATE:]))) + 1e-15)
    assert gain(489.0) < -40
    assert abs(gain(489.0 * 2)) < 0.2 and abs(gain(489.0 / 2)) < 0.2 and abs(gain(2500.0)) < 0.2
    half = 489.0 / TONE_Q / 2
    assert -7.5 < gain(489.0 + half) < -4.5 and -7.5 < gain(489.0 - half) < -4.5


# -- the tone is cut live, as in the clip ----------------------------------------------------------------------------

@pytest.mark.parametrize("f", [300.5, 489.0, 1000.0, 1466.0, 2400.0, 3200.0])
@pytest.mark.parametrize("rel_db", [6.0, 12.0, 20.0, -6.0])
def test_an_airband_tone_is_cut_live_as_in_the_clip(f, rel_db):
    """A steady tone over the voice (an aircraft's heterodyne): played at its full level live before, now cut once it
    has lasted ~0.5 s, to within 2 dB of what the clip's detone leaves (or under -40 dB re the voice)."""
    a = with_tones(voice(5.0, seed=int(f)), [(f, rel_db)])
    raw, _ = live(envelope(a), lines=None)
    y, v = live(envelope(a))
    clip = radio_voice(detone(a), deemph=False)
    got, was, ref = tone_db(y, f, OUT_RATE), tone_db(raw, f, OUT_RATE), tone_db(clip, f, RATE)
    print(f"\n{f:g} Hz at {rel_db:+g} dB: live {was:+.1f} -> {got:+.1f} dB, clip {ref:+.1f} dB")
    assert was > min(rel_db, 0.0) - 4                           # (it was there, live)
    assert got < max(ref + 2.0, -40.0)
    assert any(abs(ln.f0 - f) < 2 for ln in v.notch.lines)


def test_the_hpn_tower_case():
    """A beat at 488.6 Hz with its 2nd and 3rd harmonics (the station notched 488.5 / 977.1 / 1465.4 Hz out of the
    clip): all three cut live, the voice between them kept."""
    v0 = voice(5.5, seed=1207)
    a = with_tones(v0, [(488.6, 6.0), (977.2, 0.0), (1465.8, -8.0)])
    y, v = live(envelope(a))
    ref, _ = live(envelope(v0 + 1e-9), lines=None)
    assert sorted(round(ln.f0) for ln in v.notch.lines) == [489, 977, 1466]
    for f in (488.6, 977.2, 1465.8):
        assert tone_db(y, f, OUT_RATE) < -40
    # the voice band away from the lines: as without them (octaves, within 1 dB)
    def oct_db(z, lo, hi):
        z = z[int(SETTLE_S * OUT_RATE):]
        p = np.abs(np.fft.rfft(z)) ** 2
        fr = np.fft.rfftfreq(len(z), 1 / OUT_RATE)
        m = (fr >= lo) & (fr < hi)
        for f in (488.6, 977.2, 1465.8):
            m &= np.abs(fr - f) > 40
        return 10 * np.log10(p[m].sum())
    for lo, hi in ((300, 700), (700, 1400), (1400, 2800), (2800, 3300)):
        assert abs((oct_db(y, lo, hi) - oct_db(y, 300, 3300)) - (oct_db(ref, lo, hi) - oct_db(ref, 300, 3300))) < 1.0


@pytest.mark.parametrize("f", [1600.0, 2500.0, 3100.0])
@pytest.mark.parametrize("rel_db", [-10.0, -16.0])
def test_an_fm_traffic_whine_line_is_cut_live_as_in_the_clip(f, rel_db):
    """FM traffic: a steady line under the voice, 1.5-3.7 kHz (stt.notch_lines' rule), is cut live as the clip's notch
    cuts it."""
    v0 = voice(5.0, seed=int(f))
    x = with_tones(v0, [(f, rel_db)])
    y, v = live(x, am=False, lines="fm")
    clip = radio_voice(x)
    got, ref = tone_db(y, f, OUT_RATE, 3.0), tone_db(clip, f, RATE, 3.0)   # (a weak line under the voice: cut later)
    assert got < max(ref + 2.0, -40.0), (got, ref)
    assert [round(ln.f0) for ln in v.notch.lines] == [round(f)]


def test_fg1s_whine_comb_is_cut_live_to_the_top_of_the_band():
    """FG1's whine, as the live A/B saw it (2026-12-03): lines at 3141.5, 3441.5 and 3541.5 Hz, 40 dB over their
    neighbourhood, in live and not in the clip. All three cut, as the clip's notch_lines cuts them."""
    v0 = voice(5.0, seed=1208)
    comb = (3141.5, 3441.5, 3541.5)
    x = with_tones(v0, [(f, -12.0) for f in comb])
    y, v = live(x, am=False, lines="fm")
    raw, _ = live(x, am=False, lines=None)
    clip = radio_voice(x)
    assert sorted(round(ln.f0, 1) for ln in v.notch.lines) == list(comb)
    for f in comb:
        got, was, ref = tone_db(y, f, OUT_RATE), tone_db(raw, f, OUT_RATE), tone_db(clip, f, RATE)
        print(f"\n{f:g} Hz: live {was:+.1f} -> {got:+.1f} dB, clip {ref:+.1f} dB")
        assert was > -35 and got < max(ref + 2.0, -50.0)


def test_a_drifting_beat_is_followed():
    """An oscillator warming up: 2 Hz/s over 5 s (the real ones drift 0.3-11 Hz over a transmission)."""
    v0 = voice(5.0, seed=31)
    t = np.arange(len(v0)) / RATE
    rms = np.sqrt(np.mean(v0[np.abs(v0) > 1e-3] ** 2))
    a = v0 + 2 * rms * np.sin(2 * np.pi * (480 * t + t * t))          # 480 -> 490 Hz
    y, v = live(envelope(a))
    z = y[int(4.0 * OUT_RATE):]
    tt = np.arange(len(z)) / OUT_RATE + 4.0
    left = 2 * abs(np.mean(z * np.exp(-2j * np.pi * (480 * tt + tt * tt))))
    assert 20 * np.log10(left / np.sqrt(2) / np.sqrt(np.mean(z ** 2))) < -30


# -- and nothing else ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("move", [0.25, 0.04])
@pytest.mark.parametrize("f0", [95.0, 120.0, 160.0, 200.0, 250.0])
def test_no_line_in_a_voice(f0, move):
    """Voices alone (low and high, a lively one and a monotone read-back moving 4%), with hiss: never a notch."""
    for seed in range(6):
        v = voice(4.0, seed=seed, f0=f0, move=move) + 0.003 * np.random.default_rng(seed).standard_normal(4 * RATE)
        for am, lines, x in ((True, "airband", envelope(v)), (False, "fm", v)):
            n = Voice(am, lines=lines)
            for i in range(0, len(x), CHUNK):
                n(x[i:i + CHUNK])
                assert not n.notch.lines, (seed, lines, [ln.f0 for ln in n.notch.lines])


@pytest.mark.parametrize("ctcss", [67.0, 100.0, 151.4, 192.8, 254.1])
def test_no_line_on_ctcss(ctcss):
    """FM traffic's CTCSS (a steady tone under the voice, on every transmission): the band takes it, never a notch."""
    v = voice(4.0, seed=int(ctcss))
    x = v + 0.1 * np.sin(2 * np.pi * ctcss * np.arange(len(v)) / RATE)
    _y, n = live(x, am=False, lines="fm")
    assert not n.notch.lines


def test_short_tones_are_not_cut():
    """A tone under the ~0.5 s a line takes (a beep, a short key-up chirp) plays as it is."""
    v0 = voice(3.0, seed=4)
    rms = np.sqrt(np.mean(v0[np.abs(v0) > 1e-3] ** 2))
    a = v0 + tone(3.0, 1000.0, 3 * rms, start=1.0, stop=1.3)
    n = LineNotch("airband")
    n(Voice(True).band(envelope(a)))
    assert not n.lines


def held_vowel(seconds, f0, seed, jitter=0.005, drift=0.01):
    """A held vowel ("fiiive", "niner", a filled pause): one pitch with 0.5% jitter, drifting 1% over it, one vowel's
    formants, a 50 ms onset and end. voice() never holds one."""
    rng = np.random.default_rng(seed)
    n = int(seconds * RATE)
    t = np.arange(n) / RATE
    j = np.convolve(rng.standard_normal(n), np.ones(160) / np.sqrt(160), "same")
    pitch = f0 * (1 + drift * t / seconds + jitter * j / np.std(j))
    ph = 2 * np.pi * np.cumsum(pitch) / RATE
    formants = ((700, 1200, 2600), (300, 2300, 3000), (500, 900, 2500), (400, 2000, 2700))[seed % 4]
    x = sum(sum(1 / (1 + ((h * f0 - F) / 90) ** 2) for F in formants) / h ** 0.5 * np.sin(h * ph)
            for h in range(1, 40) if h * f0 < 3500)
    x = x * np.minimum(1, np.minimum(t / 0.05, (seconds - t) / 0.05)) * (1 + 0.05 * np.sin(2 * np.pi * 5 * t))
    return 0.1 * x / np.sqrt(np.mean(x ** 2))


def test_a_held_vowel_is_not_a_line():
    """15 utterances with a held vowel of 0.7-1 s in them (low and high voices): a line must be steady for over a
    second, the vowel's harmonics drift and jitter: at most one cut (the clip's detone: 4 of these 15), and any cut let
    go within 0.6 s of the vowel's end."""
    cut, late = [], []
    for seed in range(15):
        f0, held = (100.0, 120.0, 140.0, 180.0, 220.0)[seed % 5], (0.7, 0.85, 1.0)[seed % 3]
        x = np.concatenate([voice(1.0, seed=seed, f0=f0), held_vowel(held, f0, seed), voice(2.0, seed=seed + 100, f0=f0)])
        x = envelope(x + 0.002 * np.random.default_rng(seed).standard_normal(len(x)))
        v = Voice(True, lines="airband")
        on = []
        for i in range(0, len(x), FRAME):
            v(x[i:i + FRAME])
            if v.notch.notched:
                on.append((i + FRAME) / RATE)
        if on:
            cut.append(seed)
            late.append(on[-1] - (1.0 + held))
    print(f"\nheld vowels cut live: {len(cut)}/15 {cut}, let go {late} s after the vowel")
    assert len(cut) <= 1 and all(t < 0.6 for t in late)


def test_a_held_vowels_cut_is_not_brought_back_by_the_voice_after_it():
    """A held vowel cut by mistake, then the same voice going on (a monotone one: its harmonics near the line, at its
    level, now and then): the cut is let go with the vowel and never comes back. No cut later than 0.5 s after the
    vowel's end, over 30 utterances (a recall from one look re-cut a 268 Hz line 1.25 and 2 s after one)."""
    worst = []
    for seed in range(30):
        f0, held = (100.0, 120.0, 134.0, 180.0, 220.0)[seed % 5], (0.7, 0.85, 1.0)[seed % 3]
        x = np.concatenate([voice(1.0, seed=seed, f0=f0), held_vowel(held, f0, seed),
                            voice(3.0, seed=seed + 100, f0=f0, move=0.04)])
        x = envelope(x + 0.002 * np.random.default_rng(seed).standard_normal(len(x)))
        v = Voice(True, lines="airband")
        last = None
        for i in range(0, len(x), FRAME):
            v(x[i:i + FRAME])
            if v.notch.notched:
                last = (i + FRAME) / RATE - (1.0 + held)
        if last is not None:
            worst.append(round(last, 2))
    print(f"\nheld vowels cut, then the voice: the last cut {worst} s after the vowel")
    assert all(t <= 0.5 for t in worst), worst


def test_a_beat_that_pauses_is_cut_again_early():
    """A beat that drops out for 0.6 s (its carrier faded, a loud word over a weak one) and comes back: cut again two
    looks after it is back (0.4 s and the window), not after the 1 s a new line needs. Once: a second gap is a new line."""
    v0 = voice(7.0, seed=77)
    rms = np.sqrt(np.mean(v0[np.abs(v0) > 1e-3] ** 2))
    a = v0 + tone(7.0, 700.0, 2 * rms * np.sqrt(2), start=0.3, stop=3.0) + tone(7.0, 700.0, 2 * rms * np.sqrt(2),
                                                                                start=3.6, stop=7.0)
    x = envelope(a)
    v = Voice(True, lines="airband")
    on = []
    for i in range(0, len(x), FRAME):
        v(x[i:i + FRAME])
        on.append(bool(v.notch.notched))
    t = (np.arange(len(on)) + 1) * FRAME / RATE
    on = np.array(on)
    back = t[(t > 3.6) & on]
    assert len(back) and back[0] - 3.6 < 0.8, back[:1]
    assert not on[(t > 3.0 + 0.5) & (t < 3.6)].any()                   # (let go in the gap)
    print(f"\ncut again {back[0] - 3.6:.2f} s after it came back")


def test_fms_alert_rule_is_the_same_however_the_stream_is_cut():
    """FM's loud-or-not is judged at the stream's seed gain, not the gain of the moment: frame by frame or 250 ms at a
    time, the same lines, the same output."""
    v0 = voice(5.0, seed=31)
    x = with_tones(v0, [(1900.0, -12.0), (2600.0, 3.0)])                 # (a whine, and a tone near the voice's level)
    a, va = live(x, am=False, lines="fm", chunk=FRAME)
    b, vb = live(x, am=False, lines="fm", chunk=CHUNK)
    assert va.notch.gain == vb.notch.gain == 10 ** (va.seed_db / 20)
    assert va.notch.notched == vb.notch.notched and va.notch.signals == vb.notch.signals
    assert np.allclose(a, b, atol=1e-9)


@pytest.mark.parametrize("f", [489.0, 1466.0])
def test_a_line_is_let_go_while_the_voice_goes_on(f):
    """A beat on from 0.5 to 3.5 s of a 6 s transmission, the voice on to the end: cut, then let go within 0.5 s of its
    end, though the voice goes on (a voice's peaks near the line are not the line: they must be where it is, at its
    level)."""
    v0 = voice(6.0, seed=int(f) + 7)
    rms = np.sqrt(np.mean(v0[np.abs(v0) > 1e-3] ** 2))
    x = envelope(v0 + tone(6.0, f, 2 * rms * np.sqrt(2), start=0.5, stop=3.5))
    v = Voice(True, lines="airband")
    on = []
    for i in range(0, len(x), FRAME):
        v(x[i:i + FRAME])
        on.append(bool(v.notch.notched))
    t = (np.arange(len(on)) + 1) * FRAME / RATE
    assert any(on)
    last = t[np.flatnonzero(on)[-1]]
    print(f"\n{f:g} Hz: cut {t[np.flatnonzero(on)[0]] - 0.5:.2f} s after it started, let go {last - 3.5:.2f} s after it ended")
    assert last - 3.5 < 0.5


@pytest.mark.parametrize("rel_db", [0.0, 6.0, 12.0])
@pytest.mark.parametrize("f", [1600.0, 2400.0])
def test_an_fm_alert_tone_is_never_cut(f, rel_db):
    """A deliberate tone on a fireground channel (an evacuation or alert tone, 1.6 kHz and up, held for seconds): as
    loud as the voice or louder, it is the signal, never cut (ALERT_DB). The whine is a background line under it."""
    v0 = voice(5.0, seed=int(f))
    x = with_tones(v0, [(f, rel_db)])
    y, v = live(x, am=False, lines="fm")
    raw, _ = live(x, am=False, lines=None)
    assert not v.notch.lines
    assert abs(tone_db(y, f, OUT_RATE) - tone_db(raw, f, OUT_RATE)) < 0.5


def test_the_notch_only_on_a_channel_whose_kind_was_given(tmp_path):
    """A channel with no kind in the config is "traffic" by default; it may be anything, so its streams get no notch.
    Given (traffic, airband): the kind's rule. Never paging."""
    from sizeup.config import load
    p = tmp_path / "c.toml"
    p.write_text('[radio]\nsdrs = "auto"\n[[radio.channels]]\nlabel = "A"\nmhz = 453.0375\n'
                 '[[radio.channels]]\nlabel = "B"\nmhz = 458.0375\nkind = "traffic"\n')
    a, b = load(p).channels
    assert (a.kind, a.kind_set) == ("traffic", False) and (b.kind, b.kind_set) == ("traffic", True)
    given = {"B", "H", "S"}
    la = liveaudio.LiveAudio(lambda _l: "", lambda _l: True, kind_set=lambda label: label in given)
    assert la._notch_rule("A", "fm") is None and la._notch_rule("B", "fm") == "fm"
    assert la._notch_rule("H", "airband") == "airband" and la._notch_rule("S", "paging") is None
    assert liveaudio.LiveAudio(lambda _l: "", lambda _l: True)._notch_rule("X", "fm") == "fm"   # (tests: kind given)
    bad = liveaudio.LiveAudio(lambda _l: "", lambda _l: True, kind_set=lambda _l: 1 / 0)
    assert bad._notch_rule("B", "fm") is None                                                  # (unknown: none)


# -- smooth: no click in, none out -----------------------------------------------------------------------------------

@pytest.mark.parametrize("f", [489.0, 2400.0])
def test_no_click_when_a_line_is_cut_or_let_go(f):
    """A tone from 1 s to 3 s over a faint hiss: what the notch takes out (in minus out) is the tone, faded in and out,
    nothing broadband (a click would be): away from the tone that difference is over 50 dB under it. And before the
    line and once it is let go, the stream is untouched, sample for sample."""
    n8 = 5 * OUT_RATE
    t = np.arange(n8) / OUT_RATE
    x8 = 0.2 * np.sin(2 * np.pi * f * t) * ((t >= 1.0) & (t < 3.0)) + 1e-4 * np.random.default_rng(3).standard_normal(n8)
    n = LineNotch("airband")
    y = np.concatenate([n(x8[i:i + 400]) for i in range(0, n8, 400)])
    assert not n.lines
    d = x8 - y
    p = np.abs(np.fft.rfft(d * np.hanning(n8))) ** 2
    fr = np.fft.rfftfreq(n8, 1 / OUT_RATE)
    away = np.abs(fr - f) > 60 + 4 * f / TONE_Q                  # (the notch's own width, and its fade)
    assert 10 * np.log10(p[away].sum() / p.sum()) < -50
    # the ends of the cut: no step (the difference changes from sample to sample no faster than the tone itself)
    assert np.abs(np.diff(d)).max() < 0.2 * 2 * np.pi * f / OUT_RATE * 1.25
    after = int((3.0 + ((livenotch.NOTCH_GONE + 1) * livenotch.NOTCH_HOP + livenotch.NOTCH_WIN) / OUT_RATE + 0.05)
                * OUT_RATE)
    assert np.array_equal(y[after:], x8[after:])
    assert np.array_equal(y[:OUT_RATE], x8[:OUT_RATE])


def test_the_same_however_the_stream_is_cut():
    """The looks fall every NOTCH_HOP of the stream from its first sample: chunk by chunk is the whole stream at once."""
    a = with_tones(voice(4.0, seed=12), [(700.0, 10.0), (2100.0, 0.0)])
    x8 = Voice(False).band(a)
    whole = LineNotch("airband")(x8)
    for chunk in (400, 1000, 333 * 2, 1):
        n = LineNotch("airband")
        y = np.concatenate([n(x8[i:i + chunk]) for i in range(0, len(x8), chunk)])
        assert np.allclose(y, whole, atol=1e-12, rtol=0)
        assert sorted(round(ln.f0) for ln in n.lines) == [700, 2100]


# -- never on paging ----------------------------------------------------------------------------------------------------

def test_paging_has_no_notch_and_its_tones_play_whole(monkeypatch):
    """A page's tones are steady lines (and South 2's weak 990 Hz): a paging stream's Voice has no notch, by kind, and
    a 3 s tone B plays at one level from start to end; traffic and airband streams get theirs."""
    from tests.test_live_audio import Rig, hiss, keyed
    from tests.test_live_voice import page_tx
    made = []
    real = Voice.__init__

    def init(self, *a, **k):
        real(self, *a, **k)
        made.append(self)
    monkeypatch.setattr(Voice, "__init__", init)
    r = Rig("South 2", kind="paging")
    r.feed(hiss(3.0))
    r.feed(np.concatenate([keyed(page_tx(5)), hiss(1.5)]))
    assert made and all(v.notch is None for v in made)
    [meta] = r.sink.admits
    y = np.concatenate([liveaudio.mulaw_decode(d["data"]) for _t, d in r.sink.chunks[meta["sid"]]]).astype(float)
    # tone B (953 Hz, 3 s; 1.2-4.2 s into the stream, after its pre-roll and tone A): steady, never cut after ~0.5 s
    def level(s):
        z = y[int(s * OUT_RATE):int((s + 0.4) * OUT_RATE)]
        tt = np.arange(len(z)) / OUT_RATE
        return 20 * np.log10(2 * abs(np.mean(z * np.exp(-2j * np.pi * 953.0 * tt))))
    lv = [level(s) for s in (1.5, 2.0, 2.5, 3.0, 3.5)]
    assert max(lv) - min(lv) < 1.0 and min(lv) > -20.0, lv
    for kind, rule in (("traffic", "fm"), ("airband", "airband")):
        made.clear()
        r = Rig("X", kind=kind)
        r.feed(hiss(3.0))
        r.feed(np.concatenate([keyed(voice(2.0, seed=1)), hiss(1.5)]))
        assert made, kind
        assert isinstance(made[0].notch, LineNotch) and made[0].notch.over == livenotch.LINE_RULES[rule][1]


def test_the_s2_990_hz_tone_on_a_paging_stream_is_never_notched(monkeypatch):
    """South 2's weak periodic 990 Hz tone, keyed up on South 2 and streamed through the real squelch, tap and
    LiveAudio: the stream's Voice has no notch and every burst plays at one level, from the first to the last (a
    notch would take it out after ~1 s)."""
    from tests.test_live_audio import Rig, hiss, keyed
    made = []
    real = Voice.__init__

    def init(self, *a, **k):
        real(self, *a, **k)
        made.append(self)
    monkeypatch.setattr(Voice, "__init__", init)
    t = np.arange(6 * RATE) / RATE
    x = 0.05 * np.sin(2 * np.pi * 990 * t) * (np.sin(2 * np.pi * 2 * t) > 0)
    r = Rig("South 2", kind="paging")
    r.feed(hiss(3.0))
    r.feed(np.concatenate([keyed(x), hiss(1.5)]))
    assert made and all(v.notch is None for v in made)
    [meta] = r.sink.admits
    y = np.concatenate([liveaudio.mulaw_decode(d["data"]) for _t, d in r.sink.chunks[meta["sid"]]]).astype(float)
    tt = np.arange(len(y)) / OUT_RATE
    lock = np.abs(np.convolve(y * np.exp(-2j * np.pi * 990 * tt), np.ones(400) / 400, "same"))     # (50 ms)
    on = lock > lock.max() / 4
    bursts = [lock[a:b].mean() for a, b in zip(np.flatnonzero(np.diff(on.astype(int)) == 1),
                                                   np.flatnonzero(np.diff(on.astype(int)) == -1)) if b - a > 1200]
    assert len(bursts) >= 8, len(bursts)
    db = 20 * np.log10(np.array(bursts))
    assert db.max() - db.min() < 1.5, db                              # (none cut, early or late)


# -- cheap ---------------------------------------------------------------------------------------------------------------

def test_the_live_voice_with_its_notch_is_cheap():
    """The notch's cost, three lines being cut, as the lane runs it: under the live voice's own (its band, gain and
    encoding) on the same machine at the same time, so a shared runner's speed doesn't decide it (under 4x; ~0.8-1.7x
    on the dev Mac, 2.7x seen on a loaded CI runner). With and without the notch are measured in alternate rounds (the
    same load), and a fresh measurement is taken up to 3 times: a real regression (10x+) fails every one."""
    a = with_tones(voice(20.0, seed=3), [(489.0, 6.0), (978.0, 0.0), (1467.0, -6.0)])

    def once(am, lines, x):
        v = Voice(am, lines=lines)
        t = time.process_time()
        for i in range(0, len(x), CHUNK):
            v(x[i:i + CHUNK])
        return (time.process_time() - t) / (len(x) / FRAME)
    for am, lines, x in ((True, "airband", envelope(a)), (False, "fm", a)):
        msgs = []
        for _attempt in range(3):
            base = with_ = 1e9
            for _ in range(5):                                       # interleaved: both see the same load
                base, with_ = min(base, once(am, None, x)), min(with_, once(am, lines, x))
            added = with_ - base
            msgs.append(f"{lines}: the voice {base * 1e3:.3f} ms, the notch +{added * 1e3:.3f} ms per 50 ms frame")
            if added < 4.0 * base:
                break
        print("\n" + msgs[-1])
        assert added < 4.0 * base, msgs
