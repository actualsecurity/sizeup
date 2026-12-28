"""The squelch's content rule against the transmission's own dead air (radio/fm.py content_flags, NoiseSquelch._track).

A weak carrier held the paging channel for minutes at ~10 dB of quieting, over and over, and every 30 s of it was cut
as "no tones or speech" (the steady rule, #116 / #1057) and thrown away. Content was the voice band 3 dB over the
frame's own 4-7.5 kHz band only: rtl_fm's audio is not de-emphasised, so a dead carrier's voice band reads ~8 dB under
that band, and weak speech and tones on a weak carrier never got over the bar. Now a frame is also content against the
transmission's own dead air (speech SPEECH_DB over it, a tone TONE_SHARE peaked), with the HF ratio a guard only.

Synthetic audio only, through a simulated FM link, as rtl_fm -M fm -s 16000 hears it: a carrier at a set carrier-to-
noise ratio plus complex Gaussian noise at 16 kHz, a polar discriminator, no de-emphasis. CNR 7 / 8 / 10 / 12 dB read
about 10 / 11 / 13 / 15 dB of quieting against the no-carrier hiss. Every case here was run on main too: the ones
marked "main:" fail there, the rest pass on both (no change)."""

import numpy as np
import pytest

from sizeup.radio.fm import (_HF, FRAME, RATE, STEADY_FRAMES, NoiseSquelch, _floors, _frame_stats, _voice_frames,
                             content_flags, content_note)

PAGING = dict(hang_s=1.5, continue_s=3.0)       # config defaults for kind = "paging"
T0 = 1000.0


def fm_link(dev_hz, cnr_db, rng, carrier=True, extra=None):
    """dev_hz (Hz, per sample) over an FM link at cnr_db, demodulated as rtl_fm does (polar discriminator, its scale:
    angle / pi / 2, no de-emphasis). carrier=False: no carrier, the discriminator's wideband hiss. extra: a second
    carrier on the channel (its complex baseband, per sample, against the noise's unit power), before the
    discriminator."""
    n = len(dev_hz)
    x = (rng.standard_normal(n + 1) + 1j * rng.standard_normal(n + 1)) / np.sqrt(2)
    if carrier:
        x = x + 10 ** (cnr_db / 20) * np.exp(1j * 2 * np.pi * np.concatenate([[0.0], np.cumsum(dev_hz)]) / RATE)
    if extra is not None:
        x[1:] += extra
    return np.angle(x[1:] * np.conj(x[:-1])) / np.pi * 0.5


def fading_link(dev_hz, cnr_db, rng):
    """fm_link with the CNR changing sample by sample (cnr_db: an array as long as dev_hz)."""
    n = len(dev_hz)
    noise = (rng.standard_normal(n + 1) + 1j * rng.standard_normal(n + 1)) / np.sqrt(2)
    amp = 10 ** (np.concatenate([[cnr_db[0]], cnr_db]) / 20)
    x = amp * np.exp(1j * 2 * np.pi * np.concatenate([[0.0], np.cumsum(dev_hz)]) / RATE) + noise
    return np.angle(x[1:] * np.conj(x[:-1])) / np.pi * 0.5


def sine(hz, s, dev):
    return dev * np.sin(2 * np.pi * hz * np.arange(int(RATE * s)) / RATE)


def silence(s):
    return np.zeros(int(RATE * s))


def ctcss(n, hz=156.7, dev=600.0):
    return dev * np.sin(2 * np.pi * hz * np.arange(n) / RATE)


def speech(s, dev_rms, rng, pause=0.35, limit=2500.0):
    """Speech as deviation, as the transmitter sends it (pre-emphasised, +6 dB/octave): syllables of harmonics of a
    wandering f0 under two moving formants, pauses between words; dev_rms over the syllables, limited at `limit`."""
    n = int(RATE * s)
    t = np.arange(n) / RATE
    f0 = 120 + 20 * np.sin(2 * np.pi * 0.7 * t) + 10 * np.sin(2 * np.pi * 2.3 * t)
    ph = 2 * np.pi * np.cumsum(f0) / RATE
    env, i = np.zeros(n), 0
    while i < n:
        if rng.random() < pause:
            i += int(RATE * rng.uniform(0.1, 0.4))
            continue
        k = min(int(RATE * 0.22 * rng.uniform(0.7, 1.4)), n - i)
        env[i:i + k] = np.sin(np.pi * np.linspace(0, 1, k)) ** 0.7 * rng.uniform(0.5, 1.0)
        i += k
    f1 = 500 + 200 * np.sin(2 * np.pi * 1.3 * t)
    f2 = 1500 + 500 * np.sin(2 * np.pi * 0.9 * t + 1)
    out = np.zeros(n)
    for k in range(1, 28):
        f = k * f0
        g = (1 / (1 + ((f - f1) / 100) ** 2) + 0.7 / (1 + ((f - f2) / 150) ** 2)) * np.sqrt(1 + (f / 300) ** 2) / k ** 0.3
        out += np.where(f < 3400, g, 0) * np.sin(k * ph)
    out *= env
    out *= dev_rms / np.sqrt(np.mean(out[env > 0.05] ** 2))
    return np.clip(out, -limit, limit)


def keyed(dev, cnr, seed, before=4.0, after=6.0, tone=156.7, tone_dev=600.0, extra=None):
    """Hiss, then a carrier at cnr carrying dev (and a CTCSS tone; extra: fm_link's), then hiss: (audio, when the
    carrier came up)."""
    rng = np.random.default_rng(seed)
    return np.concatenate([fm_link(silence(before), 0, rng, carrier=False),
                           fm_link(dev + ctcss(len(dev), tone, tone_dev), cnr, rng, extra=extra),
                           fm_link(silence(after), 0, rng, carrier=False)]), before


def run(audio, seen=None, **kw):
    """audio through a paging channel's squelch: (segments, the steady holds it logged, the squelch). seen: a list, given
    the stream time (s) of each frame the squelch said content_seen on."""
    clock = {"t": T0}
    sq = NoiseSquelch(clock=lambda: clock["t"], **{**PAGING, **kw})
    segs, holds = [], []
    for i in range(0, len(audio) - FRAME + 1, FRAME):
        clock["t"] += FRAME / RATE
        if (s := sq.feed(audio[i:i + FRAME])) is not None:
            segs.append(s)
        if seen is not None and sq.content_seen:
            seen.append(clock["t"] - T0)
        if sq.steady is not None and (not holds or holds[-1] is not sq.steady):
            holds.append(sq.steady)
    if (s := sq.flush()) is not None:
        segs.append(s)
    return segs, holds, sq


def covers(segs, a, b):
    """One segment holds stream time a..b (s) whole."""
    return any(s.start - T0 <= a + 0.1 and s.end - T0 >= b - 0.1 for s in segs)


def tones(dev):
    return np.concatenate([sine(349.1, 1.0, dev), sine(311.1, 3.0, dev)])


@pytest.mark.parametrize("cnr", [9, 10, 11, 12])          # ~12-15 dB of quieting
def test_weak_speech_is_content_and_a_page_message_40_s_past_its_tones_is_kept_whole(cnr):
    # main (CNR 9-11): the message is not content, so 30 s after the tones the steady rule cut the page at its tones and
    # dropped the rest of the 45 s message. Its frames sit ~6-12 dB over the dead air (the weaker part of real pages').
    rng = np.random.default_rng(cnr)
    msg = speech(45.0, 450.0, rng)
    audio, t0 = keyed(np.concatenate([silence(0.3), tones(1500.0), silence(0.5), msg, silence(1.0)]), cnr, seed=cnr)
    segs, holds, _ = run(audio)
    assert [s.reason for s in segs] == ["quiet"] and not holds
    assert covers(segs, t0, t0 + 4.8 + 45.0)


@pytest.mark.parametrize("cnr", [7, 8, 10])               # ~10-13 dB of quieting
@pytest.mark.parametrize("dev", [1000.0, 1500.0])
@pytest.mark.parametrize("lead", [0.3, 0.0])              # 0: keyed straight into its tones (_recheck)
def test_tones_on_a_weak_carrier_held_past_30_s_are_kept(cnr, dev, lead):
    # main: under the HF bar (CNR 7-10 at 1 kHz, CNR 7 at 1.5 kHz), so the 30 s rule found nothing on the carrier and
    # dropped all of it, tones and all. Now: cut where the tones ended, as the steady rule does with content.
    audio, t0 = keyed(np.concatenate([silence(lead), tones(dev), silence(35.0)]), cnr, seed=int(cnr + dev + 10 * lead))
    segs, holds, _ = run(audio)
    assert [s.reason for s in segs] == ["steady"] and holds[0][2]           # (content: True)
    assert covers(segs, t0 + 0.2, t0 + lead + 4.0)        # (at CNR 7 the squelch can open a frame or so late)
    assert segs[0].end - T0 < t0 + lead + 4.0 + 1.0                         # the dead carrier after them: not kept


@pytest.mark.parametrize("cnr", [5, 6.5, 7, 7.5, 8, 9, 10, 12, 16, 20, 30, 40])    # 6.5-10: ~9.5-13 dB of quieting
def test_a_dead_carrier_is_never_content(cnr):
    # (no change) a carrier with nothing on it (CTCSS only): no frame is content against its own dead air, at any CNR
    rng = np.random.default_rng(int(cnr * 10))
    S = _voice_frames(fm_link(ctcss(RATE * 60), cnr, rng))
    hiss = np.percentile(_voice_frames(fm_link(silence(10.0), 0, rng, carrier=False))[:, _HF].mean(axis=1), 80)
    q = 10 * np.log10(hiss / S[:, _HF].mean(axis=1))
    assert not content_flags(_frame_stats(S), q, 6.0, _floors(S)).any()
    # ... so the 30 s rule still cuts it (#116), once: a weak one dropped, a strong one one "carrier" row (#1057)
    audio, t0 = keyed(silence(65.0), cnr, seed=int(cnr * 10))
    seen = []
    segs, holds, sq = run(audio, seen)
    assert seen == []                                                       # never content_seen, open or held
    if cnr <= 5:
        assert segs == [] and holds == []                                   # never opened (under Open)
        return
    assert [(round(h[0]), h[2]) for h in holds] == [(STEADY_FRAMES * FRAME // RATE, False)] and sq.carrier_opens == 0
    if not holds:                                                           # (just under Open: flapping, never held)
        assert cnr < 7 and all(s.reason == "quiet" for s in segs)
        return
    assert [s.reason for s in segs] == (["carrier"] if holds[0][1] >= 14.0 else [])


@pytest.mark.parametrize("low", [2.0, 3.0, 4.0, 6.0])
def test_a_fading_carrier_and_a_squelch_tail_are_not_content(low):
    # (no change) a dead carrier fading from 18 dB CNR down to `low` and back every 15 s: its hiss rises in both bands
    # alike. Nothing is content; the squelch does just what it did before (flaps on the deep fades, or the 30 s rule).
    rng = np.random.default_rng(int(low))
    n = RATE * 45
    t = np.arange(n) / RATE
    cnr = 18 + (low - 18) * 0.5 * (1 - np.cos(2 * np.pi * t / 15))
    held = fading_link(ctcss(n), cnr, rng)
    S = _voice_frames(held)
    assert not content_flags(_frame_stats(S), np.full(len(S), 99.0), 6.0, _floors(S)).any()
    audio = np.concatenate([fm_link(silence(4.0), 0, rng, carrier=False), held,
                            fm_link(silence(6.0), 0, rng, carrier=False)])
    segs, holds, sq = run(audio)
    assert not any(h[2] for h in holds) and sq.carrier_opens == 0
    assert all(s.reason in ("quiet", "carrier") for s in segs)
    # a squelch tail: a dead carrier held 38.5 s, then gone over 1.5 s into hiss
    n = RATE * 40
    t = np.arange(n) / RATE
    tail = fading_link(ctcss(n), np.where(t < 38.5, 10.0, 10.0 - (t - 38.5) / 1.5 * 30.0), rng)
    segs, holds, _ = run(np.concatenate([fm_link(silence(4.0), 0, rng, carrier=False), tail,
                                         fm_link(silence(6.0), 0, rng, carrier=False)]))
    assert segs == [] and [h[2] for h in holds] == [False]


def test_rising_flat_hiss_is_not_content():
    # a flat hiss (the voice band level with the 4-7.5 kHz band, as the older test helpers' carriers) rising 15 dB, to
    # 7 dB of quieting (still over Close): 0 dB of HF ratio, so the guard alone would pass ~40 % of its frames; it rose
    # in both bands alike, so none is content
    rng = np.random.default_rng(3)
    hiss = np.percentile(_voice_frames(0.4 * rng.standard_normal(RATE * 10))[:, _HF].mean(axis=1), 80)
    n = RATE * 35
    t = np.arange(n) / RATE
    S = _voice_frames(0.4 * 10 ** (-np.where(t < 30, 22 - 15 * t / 30, 7.0) / 20) * rng.standard_normal(n))
    q = 10 * np.log10(hiss / S[:, _HF].mean(axis=1))
    assert q.min() >= 6.0 and not content_flags(_frame_stats(S), q, 6.0, _floors(S)).any()


@pytest.mark.parametrize("cnr", [8, 10])
@pytest.mark.parametrize("dev", [500.0, 1000.0])
def test_the_weak_990_hz_tone_is_content(cnr, dev):
    # main: the periodic 990 Hz tone on a weak carrier held 40 s was not content, so all of it was dropped. Now it is
    # kept (cut after it); on its own (4.7 s) it is kept whole on both, as it always was (content never gates a tone).
    audio, t0 = keyed(np.concatenate([silence(5.0), sine(990.0, 4.7, dev), silence(30.0)]), cnr, seed=int(cnr + dev))
    segs, holds, _ = run(audio)
    assert [s.reason for s in segs] == ["steady"] and holds[0][2] and covers(segs, t0 + 5.0, t0 + 9.7)
    audio, t0 = keyed(sine(990.0, 4.7, dev), cnr, seed=int(cnr + dev) + 1)
    segs, _, _ = run(audio)
    assert len(segs) == 1 and covers(segs, t0 + 0.1, t0 + 4.7)


@pytest.mark.parametrize("hz", [67.0, 156.7, 254.1])
@pytest.mark.parametrize("cnr", [20, 30, 45])
def test_ctcss_is_not_content(hz, cnr):
    # (no change) a strong carrier with only its sub-audible tone (750 Hz deviation; 254.1 Hz is the highest, its
    # leakage nearest the voice band): one "carrier" row at 30 s, nothing on it
    audio, _ = keyed(silence(40.0), cnr, seed=int(hz + cnr), tone=hz, tone_dev=750.0)
    segs, holds, _ = run(audio)
    assert [s.reason for s in segs] == ["carrier"] and [h[2] for h in holds] == [False]


@pytest.mark.parametrize("cnr", [8, 9, 10])
def test_a_weak_page_keyed_on_a_held_carrier_is_recorded(cnr):
    # main: a weak carrier held 38 s (dropped at 30 s, then watched: #1057's _watch_carrier), then a page on it with
    # tones at 1 kHz and a weak message: the watch saw no content and the page was lost. Now it opens there.
    rng = np.random.default_rng(cnr)
    page = np.concatenate([tones(1000.0), silence(0.5), speech(15.0, 450.0, rng)])
    audio, t0 = keyed(np.concatenate([silence(38.0), page, silence(10.0)]), cnr, seed=cnr)
    segs, holds, sq = run(audio)
    assert [h[2] for h in holds] == [False] and sq.carrier_opens == 1
    assert covers(segs, t0 + 38.0, t0 + 38.0 + len(page) / RATE)


@pytest.mark.parametrize("cnr", [8, 10, 12])
def test_a_weak_page_gets_the_long_hang(cnr):
    # main: its tones and speech never reached CONTENT_DB over the HF band, so a weak page was never "live": a 0.8 s
    # fade mid-message ended it on the short hang (0.4 s) and the rest was a recording of its own, with no
    # continuation window either. Now its tones count, and the paging hang (1.5 s) bridges the fade: one recording.
    rng = np.random.default_rng(cnr)
    first = np.concatenate([silence(0.3), tones(1000.0), silence(0.5), speech(10.0, 450.0, rng)])
    rest = speech(10.0, 450.0, rng)
    audio = np.concatenate([fm_link(silence(4.0), 0, rng, carrier=False), fm_link(first + ctcss(len(first)), cnr, rng),
                            fm_link(silence(0.8), 0, rng, carrier=False), fm_link(rest + ctcss(len(rest)), cnr, rng),
                            fm_link(silence(6.0), 0, rng, carrier=False)])
    segs, _, _ = run(audio)
    assert len(segs) == 1 and covers(segs, 4.0, 4.0 + (len(first) + len(rest)) / RATE + 0.8)


@pytest.mark.parametrize("cnr", [7, 8, 10, 12])          # ~10-15 dB of quieting
@pytest.mark.parametrize("what", ["tones", "voice"])
def test_content_is_seen_soon_after_it_starts_on_a_weak_carrier(cnr, what):
    # The open transmission says when tones or speech were first seen on it (content_seen / content_at), for a reader on
    # another thread. After 2 s of dead carrier: tones (1 kHz deviation) within 0.15-0.2 s (3 frames of 20: the density
    # rule), speech (700 Hz RMS) within ~2 s. main never saw either at CNR 7-8 (nor 1 kHz tones at 10).
    rng = np.random.default_rng(cnr)
    body = tones(1000.0) if what == "tones" else speech(8.0, 700.0, rng)
    audio, t0 = keyed(np.concatenate([silence(2.0), body, silence(1.0)]), cnr, seed=cnr)
    seen = []
    segs, _, sq = run(audio, seen)
    assert seen and seen[0] - (t0 + 2.0) <= (0.25 if what == "tones" else 2.5)
    assert segs and not sq.content_seen and sq.content_at is not None      # closed: no longer "seen" (a new open resets)


LINE_S = 120.0


def _line(kind):
    """Deviation for LINE_S of a dead carrier's whistle or beat (no page on it): a line whose level swings, one sweeping
    across the voice band's lower edge, or one pulsing on and off once a second."""
    t = np.arange(int(LINE_S * RATE)) / RATE
    if kind.startswith("swing"):
        depth, dev = {"swing30": (0.3, 150.0), "swing60": (0.6, 300.0)}[kind]
        return dev * (1 + depth * np.sin(2 * np.pi * 0.5 * t)) * np.sin(2 * np.pi * 400.0 * t)
    if kind == "sweep":                                  # 150 <-> 700 Hz every 4 s
        f = 150 + 550 * 0.5 * (1 - np.cos(2 * np.pi * t / 4.0))
        return 300.0 * np.sin(2 * np.pi * np.cumsum(f) / RATE)
    hz, duty = {"pulse2200": (2200.0, 0.5), "pulse600": (600.0, 0.5), "pulse2200short": (2200.0, 0.2)}[kind]
    return 300.0 * (t % 1 < duty) * np.sin(2 * np.pi * hz * t)


@pytest.mark.parametrize("kind,cnr", [("swing30", 20), ("swing60", 12), ("sweep", 12), ("sweep", 20),
                                      ("pulse2200", 12), ("pulse600", 20), ("pulse2200short", 12)])
def test_a_whistle_or_beat_on_a_dead_carrier_is_not_content(kind, cnr):
    # (no change from main) a line whose level swings sits on the dead air at its low and well over it at its high; a
    # sweep or a pulsing beat comes back to the same bins again and again. Each passed the tone rule on most frames
    # before the persistence guard (_Lines): 120 s of it was cut into max-length recordings, never the one "carrier"
    # row main makes. A tone counts only for its first TONE_MAX_S at its bin, within TONE_SPAN_S; the 30 s rule takes
    # the rest back, and the hold is cut at 30 s, nothing on it, as on main.
    seen = []
    audio, _ = keyed(_line(kind), cnr, seed=7)
    segs, holds, sq = run(audio, seen)
    assert [s.reason for s in segs] == ["carrier"] and holds and not any(h[2] for h in holds)
    assert holds[0][0] <= 45.0      # (at 30 s, or once the line's episode is over TONE_SPAN_S; a later hold: no row)
    assert sq.content_at is None and not sq.content_seen


HOLD_S = 300.0
MAX_S = 120.0


@pytest.mark.parametrize("cnr", [9, 10])
def test_a_long_weak_page_is_kept_whole_across_its_max_length_pieces(cnr):
    # 2fea8d16: a 270 s weak message after its tones was cut every 2 minutes (max length), and its second piece, with
    # no tones of its own, was taken for a beating second carrier (the storm cap) and dropped, the rest with it: 120 s
    # of 276 kept. A piece that goes straight on from one with tones (or STEADY_DB) is never a storm.
    rng = np.random.default_rng(cnr)
    msg = speech(270.0, 450.0, rng)
    audio, t0 = keyed(np.concatenate([silence(0.3), tones(1500.0), silence(0.5), msg, silence(1.0)]), cnr,
                      seed=40 + cnr)
    segs, _, _ = run(audio)
    assert [s.reason for s in segs] == ["max length", "max length", "quiet"]
    assert segs[0].start - T0 <= t0 + 0.3 and segs[-1].end - T0 >= t0 + 4.8 + 270.0
    assert all(abs(b.start - a.end) < 0.1 for a, b in zip(segs, segs[1:]))         # (no gap between the pieces)


def _beat(t, cnr, offset=2200.0):
    """A second carrier offset Hz from ours, its level pulsing at 1 Hz between 25 and 8 dB under ours (fm_link's extra),
    at times t (s)."""
    rel_db = -25 + 17 * 0.5 * (1 + np.sin(2 * np.pi * t))
    return 10 ** ((cnr + rel_db) / 20) * np.exp(1j * 2 * np.pi * offset * t)


def _run_beat_hold(cnr, hold_s, first=None, seed=60):
    """hiss, then a carrier held hold_s with a second carrier beating with it (from the end of `first`, deviation sent
    before it, if any), then hiss: made and fed a minute at a time. -> (segments, holds, the squelch, carrier up at)."""
    rng = np.random.default_rng(seed)
    clock = {"t": T0}
    sq = NoiseSquelch(clock=lambda: clock["t"], **PAGING)
    segs, holds = [], []

    def feed(x):
        for i in range(0, len(x) - FRAME + 1, FRAME):
            clock["t"] += FRAME / RATE
            if (s := sq.feed(x[i:i + FRAME])) is not None:
                segs.append(s)
            if sq.steady is not None and (not holds or holds[-1] is not sq.steady):
                holds.append(sq.steady)
    feed(fm_link(silence(4.0), 0, rng, carrier=False))
    n0 = 0 if first is None else len(first)
    total = n0 + int(hold_s * RATE)
    step = 60 * RATE
    for a in range(0, total, step):
        b = min(total, a + step)
        dev = np.zeros(b - a)
        if a < n0:
            dev[:min(b, n0) - a] = first[a:min(b, n0)]
        t = np.arange(a + 1, b + 1) / RATE
        extra = np.where(t >= n0 / RATE, _beat(t, cnr), 0)
        feed(fm_link(dev + ctcss(b - a), cnr, rng, extra=extra))
    feed(fm_link(silence(6.0), 0, rng, carrier=False))
    if (s := sq.flush()) is not None:
        segs.append(s)
    return segs, holds, sq, 4.0


def test_a_page_then_minutes_of_a_beating_carrier_is_not_recorded_for_good():
    # f3b53b1e: a page's strength passed from piece to piece for as long as the hold lasted, so a page and then 8
    # minutes of a second carrier beating with ours was 8 minutes of max-length recordings for speech-to-text (main:
    # the page, the beat nothing). Strength now carries one piece on (a long message's next 2 minutes), never further:
    # the beat after that is a storm, one carrier row, and the held carrier opens for nothing but tones or STEADY_DB.
    # (Still more than main here: the beat goes on being "speech" against the page's own dead air in its first piece.)
    rng = np.random.default_rng(12)
    page = np.concatenate([silence(0.3), tones(1500.0), silence(0.5), speech(20.0, 700.0, rng)])
    segs, _, _, t0 = _run_beat_hold(12, 480.0, first=page)
    assert covers(segs, t0 + 0.3, t0 + len(page) / RATE)                       # the page
    reasons = [s.reason for s in segs]
    assert reasons.count("max length") <= 2 and reasons.count("carrier") <= 1
    assert sum(s.end - s.start for s in segs if s.reason != "carrier") <= 2 * MAX_S + 1.0


@pytest.mark.parametrize("cnr", [11, 12])
def test_a_beating_carrier_alone_makes_the_rows_main_makes(cnr):
    # f3b53b1e kept every storm piece whole at any level: 2 minutes a row (main: 30 s, and nothing under the static
    # line). A storm with no tones or STEADY_DB anywhere in its chain is main's carrier now: its first 30 s, one row
    # per CARRIER_ROW_S, under the static line nothing.
    segs, holds, _, _ = _run_beat_hold(cnr, 360.0, seed=70 + cnr)
    assert [s.reason for s in segs] == ["carrier"] and segs[0].end - segs[0].start <= STEADY_FRAMES * FRAME / RATE + 0.5
    assert not any(h[2] for h in holds)


def test_a_held_carriers_lines_stay_bounded_over_a_long_hold():
    # A strong carrier whose CTCSS tone leaks into the voice band (254.1 Hz, every frame a "tone" at 300 Hz) held 30
    # minutes: the watch kept every frame's line event (2fea8d16: ~72,000 an hour), copied on each reader error and
    # read by every _recheck. They are pruned to the last TONE_SPAN_S + LINE_GAP_S; a page on it after 30 minutes
    # still opens, and its _recheck stays quick.
    import time
    from sizeup.radio.fm import LINE_GAP_FRAMES, TONE_SPAN_FRAMES
    rng = np.random.default_rng(50)
    pool = fm_link(ctcss(RATE * 10, 254.1, 750.0), 45, rng)
    page = fm_link(np.concatenate([tones(1500.0), silence(0.5), speech(8.0, 700.0, rng)])
                   + ctcss(int(RATE * 12.5), 254.1, 750.0), 45, rng)
    clock = {"t": T0}
    sq = NoiseSquelch(clock=lambda: clock["t"], **PAGING)
    segs = []

    def feed(x):
        for i in range(0, len(x) - FRAME + 1, FRAME):
            clock["t"] += FRAME / RATE
            if (s := sq.feed(x[i:i + FRAME])) is not None:
                segs.append(s)
    feed(fm_link(silence(4.0), 0, rng, carrier=False))
    for _ in range(int(30 * 60 / 10)):
        feed(pool)
    assert sq._carrier is not None and not sq.open
    assert len(sq._carrier.lines.events) <= TONE_SPAN_FRAMES + 2 * LINE_GAP_FRAMES
    took = []
    recheck = sq._recheck

    def timed():
        t = time.thread_time()                       # (its own work: not what a busy machine took from it)
        try:
            return recheck()
        finally:
            took.append(time.thread_time() - t)
    sq._recheck = timed
    feed(page)
    for _ in range(4):
        feed(pool)
    assert sq.carrier_opens == 1 and any(s.reason != "carrier" for s in segs)
    assert took and sorted(took)[len(took) // 2] < 0.1, took

@pytest.mark.parametrize("name,offset,cnr", [("2200 Hz", 2200.0, 12), ("600 Hz", 600.0, 20), ("drift", None, 15)])
def test_a_second_carrier_beating_with_ours_makes_one_carrier_row_not_a_storm(name, offset, cnr):
    # A real second carrier on the channel (not a tone in our modulation): it beats with ours in the discriminator,
    # broadband (a tone share ~0.2, so the line guard never sees it), its level pulsing at ~1 Hz between 25 and 8 dB
    # under ours (FG1's background carrier pulsed ~1 Hz). The floor rule took that for speech, so a 5-minute hold was
    # max-length recordings one after another (and a watch-open on the held carrier). Two minutes of only the floor
    # rule's speech (no tone, nothing over the HF band) on a paging channel is cut as a carrier (one row per
    # CARRIER_ROW_S, the rest dropped), and the held carrier it leaves opens only for tones or STEADY_DB content:
    # one "carrier" row, as on main.
    n = int(HOLD_S * RATE)
    t = np.arange(1, n + 1) / RATE
    rel_db = -25 + 17 * 0.5 * (1 + np.sin(2 * np.pi * 1.0 * t))
    f = np.full(n, offset) if offset is not None else 500 + 1000 * t / HOLD_S       # (drift: 500 -> 1500 Hz)
    extra = 10 ** ((cnr + rel_db) / 20) * np.exp(1j * 2 * np.pi * np.cumsum(f) / RATE)
    audio, _ = keyed(silence(HOLD_S), cnr, seed=3, extra=extra)
    segs, holds, sq = run(audio)
    assert [s.reason for s in segs] == ["carrier"]                 # (one row: its 2 minutes, never transcribed)
    assert segs[0].end - segs[0].start <= MAX_S + 0.5
    assert not any(h[2] for h in holds)


def _pages(case):
    """A weak page (CNR 8, its message ~450 Hz RMS) in shapes a real one takes: the tones read again after the
    message, the same pair keyed again ~20 s later (twice), a 12 s long B tone, the same pair four times back to back."""
    rng = np.random.default_rng(8)
    if case == "re-tone":
        return np.concatenate([silence(0.3), tones(1000.0), silence(0.5), speech(28.0, 450.0, rng), tones(1000.0),
                               silence(0.5), speech(5.0, 450.0, rng), silence(1.0)]), 43.3
    if case == "3x":
        return np.concatenate([silence(0.3)] + [np.concatenate([tones(1000.0), silence(16.0)]) for _ in range(3)]
                              + [silence(20.0)]), 44.3
    if case == "long-b":
        return np.concatenate([silence(0.3), sine(349.1, 1.0, 1000.0), sine(311.1, 12.0, 1000.0), silence(35.0)]), 13.3
    return np.concatenate([silence(0.3)] + [tones(1000.0)] * 4 + [silence(35.0)]), 16.3


@pytest.mark.parametrize("case", ["re-tone", "3x", "long-b", "4x"])
def test_a_page_tone_keyed_again_or_held_long_still_counts(case):
    # 6bd77158: a tone's guard ran from the first time its bin was ever heard and never let go, so a page's own tones
    # heard again (re-toned after its message, keyed again) or held long were taken for a whistle: the page cut at the
    # first ones (20.8 s of 62.5) or dropped whole. Now per episode: a bin gone LINE_GAP_S starts a new one, and one
    # episode may run TONE_MAX_S / TONE_SPAN_S (a 12 s B tone, four pairs back to back: 16 s). Kept as 8f872ee7 kept it.
    d, end = _pages(case)
    audio, t0 = keyed(d, 8, seed=21)
    segs, _, _ = run(audio)
    assert covers(segs, t0 + 0.3, t0 + end - 0.3)


def test_the_same_page_twice_on_a_held_carrier_keeps_both_pages_tones():
    # 6bd77158: the first page's tones were folded into the held carrier's lines, so the same tones two minutes later
    # were a "line": the second page opened 4.5-5.7 s late, its department's tones lost. Only the hold's own frames
    # are the carrier's lines now, and episodes end after LINE_GAP_S.
    rng = np.random.default_rng(9)

    def page():
        return np.concatenate([tones(1000.0), silence(0.5), speech(10.0, 450.0, rng)])
    d = np.concatenate([silence(35.0), page(), silence(120.0), page(), silence(10.0)])
    audio, t0 = keyed(d, 8, seed=22)
    segs, _, sq = run(audio)
    second = t0 + 35.0 + 14.5 + 120.0
    assert covers(segs, t0 + 35.2, t0 + 39.0) and covers(segs, second + 0.2, second + 4.0)     # both pairs whole


@pytest.mark.parametrize("cnr", [8, 12])
def test_a_held_carriers_watch_carried_over_a_reader_error_keeps_its_lines(cnr):
    # A squelch made again after a processing error (#1156: NfmReceiver._carry) keeps the old one's held carrier,
    # with its dead air, its lines and its frame count (_n): a page keyed on the held carrier after that still opens
    # with its tones, and a whistle that held it is still no tone.
    from sizeup.radio.fm import NfmReceiver
    rng = np.random.default_rng(cnr)
    page = np.concatenate([tones(1000.0), silence(0.5), speech(8.0, 600.0, rng)])
    whistle = 300.0 * (np.arange(int(RATE * 40.0)) / RATE % 1 < 0.5) * sine(600.0, 40.0, 1.0)
    audio, t0 = keyed(np.concatenate([whistle, page, silence(10.0)]), cnr, seed=30 + cnr)
    clock = {"t": T0}
    sq = NoiseSquelch(clock=lambda: clock["t"], **PAGING)
    segs, swapped = [], False
    for i in range(0, len(audio) - FRAME + 1, FRAME):
        clock["t"] += FRAME / RATE
        if not swapped and sq._carrier is not None and clock["t"] - T0 >= t0 + 36.0:
            new = NoiseSquelch(clock=lambda: clock["t"], **PAGING)
            NfmReceiver._carry(None, sq, new)
            assert new._carrier is sq._carrier and new._n == sq._n
            sq, swapped = new, True
        if (s := sq.feed(audio[i:i + FRAME])) is not None:
            segs.append(s)
    assert swapped and sq.carrier_opens == 1
    assert covers(segs, t0 + 40.2, t0 + 40.0 + len(page) / RATE - 0.5)          # the page, from its tones
    assert all(s.reason != "max length" for s in segs)


def test_the_990_hz_tone_recurring_on_a_long_hold_is_kept_every_time():
    d = np.concatenate([silence(10.0), sine(990.0, 4.7, 800.0), silence(60.0), sine(990.0, 4.7, 800.0), silence(60.0),
                        sine(990.0, 4.7, 800.0), silence(35.0)])
    audio, t0 = keyed(d, 9, seed=23)
    segs, _, _ = run(audio)
    for at in (10.0, 74.7, 139.4):
        assert covers(segs, t0 + at + 0.2, t0 + at + 4.7)


def test_speech_the_squelch_saw_as_it_came_in_is_never_taken_back(monkeypatch):
    # Every frame's own verdict is kept from its first (6bd77158: the stats were a frame short from the start, so none
    # was, and _recheck could lower _last_content under speech the stream had seen). Here _recheck sees nothing at all
    # (content_flags stubbed): the speech the stream saw still ends the transmission, not the dead air before it.
    from sizeup.radio import fm
    rng = np.random.default_rng(4)
    msg = speech(6.0, 700.0, rng)
    audio, t0 = keyed(np.concatenate([silence(2.0), msg, silence(36.0)]), 12, seed=24)
    clock = {"t": T0}
    sq = NoiseSquelch(clock=lambda: clock["t"], **PAGING)
    for i in range(0, int((t0 + 6.0) * RATE), FRAME):
        clock["t"] += FRAME / RATE
        sq.feed(audio[i:i + FRAME])
    assert sq.open and len(sq._stats) == len(sq._frames) and sum(r[4] for r in sq._stats) > 0

    def nothing(st, *a, parts=False, **kw):
        z = np.zeros(len(st), bool)
        return (z, z) if parts else z
    monkeypatch.setattr(fm, "content_flags", nothing)
    segs = []
    for i in range(int((t0 + 6.0) * RATE) // FRAME * FRAME, len(audio) - FRAME + 1, FRAME):
        clock["t"] += FRAME / RATE
        if (s := sq.feed(audio[i:i + FRAME])) is not None:
            segs.append(s)
    assert [s.reason for s in segs] == ["steady"] and covers(segs, t0 + 2.2, t0 + 7.5)


def test_a_stack_of_tones_on_a_weak_carrier_held_past_30_s_is_kept():
    # three pairs one after the other (12 s of tones, every one at its own bins, each well under TONE_MAX_S): all
    # content, so the 30 s rule cuts where they end, as for one pair
    stack = np.concatenate([np.concatenate([sine(a, 1.0, 1000.0), sine(b, 3.0, 1000.0)])
                            for a, b in ((349.1, 311.1), (584.8, 1153.4), (788.5, 1472.9))])
    audio, t0 = keyed(np.concatenate([silence(0.3), stack, silence(35.0)]), 8, seed=11)
    segs, holds, _ = run(audio)
    assert [s.reason for s in segs] == ["steady"] and holds[0][2] and covers(segs, t0 + 0.3, t0 + 12.3)


def test_the_recording_note_never_fails_on_its_calibration(monkeypatch):
    # a diagnostic: an error in it is said in the line, never in the way of the page (saved and sent after it)
    from tests.test_page import held_pages
    from sizeup.radio import page as pagemod
    audio, _ = keyed(np.concatenate([silence(0.3), tones(1500.0), silence(2.0)]), 12, seed=2)
    (page,) = held_pages(run(audio)[0])

    def boom(audio):
        raise ValueError("bad audio")
    monkeypatch.setattr(pagemod, "content_note", boom)
    note = pagemod.recording_note(page)
    assert "content ? (ValueError)" in note and note.endswith("no continuation")


def test_the_recording_note_has_the_content_calibration():
    from tests.test_page import held_pages
    from sizeup.radio.page import recording_note
    rng = np.random.default_rng(1)
    audio, _ = keyed(np.concatenate([silence(0.3), tones(1500.0), silence(0.5), speech(20.0, 450.0, rng),
                                     silence(1.0)]), 10, seed=1)
    (page,) = held_pages(run(audio)[0])
    note = recording_note(page)
    cal = note.split(" · content ")[1].split(" · ")[0]
    dead, tone, talk = cal.split(", ")
    assert dead.startswith("dead ") and tone.startswith("tone ") and talk.startswith("speech ")
    stats = {k.split()[0]: [float(x) for x in k.split(" vh ")[1].replace(" over ", "/").split("/")]
             for k in (dead, tone, talk)}
    # (p10/p50/p90 of the HF ratio, then of the level over the dead air) the simulated dead air: the voice band ~8 dB
    # under the 4-7.5 kHz band (no de-emphasis), at the floor; the tones well over it; the speech SPEECH_DB over at least
    assert -10 < stats["dead"][1] < -6 and abs(stats["dead"][4]) < 2
    assert stats["tone"][4] > 10 and stats["speech"][3] >= 8
    assert note.endswith("no continuation")
    assert content_note(np.zeros(RATE)) == ""                                # blanked: nothing to say
