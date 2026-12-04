"""The squelch's content rule against the transmission's own dead air (radio/fm.py content_mask, NoiseSquelch._track).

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

from sizeup.radio.fm import (_HF, FRAME, RATE, STEADY_FRAMES, NoiseSquelch, _floors, _voice_frames,
                             content_mask, content_note)

PAGING = dict(hang_s=1.5, continue_s=3.0)       # config defaults for kind = "paging"
T0 = 1000.0


def fm_link(dev_hz, cnr_db, rng, carrier=True):
    """dev_hz (Hz, per sample) over an FM link at cnr_db, demodulated as rtl_fm does (polar discriminator, its scale:
    angle / pi / 2, no de-emphasis). carrier=False: no carrier, the discriminator's wideband hiss."""
    n = len(dev_hz)
    x = (rng.standard_normal(n + 1) + 1j * rng.standard_normal(n + 1)) / np.sqrt(2)
    if carrier:
        x = x + 10 ** (cnr_db / 20) * np.exp(1j * 2 * np.pi * np.concatenate([[0.0], np.cumsum(dev_hz)]) / RATE)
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


def keyed(dev, cnr, seed, before=4.0, after=6.0, tone=156.7, tone_dev=600.0):
    """Hiss, then a carrier at cnr carrying dev (and a CTCSS tone), then hiss: (audio, when the carrier came up)."""
    rng = np.random.default_rng(seed)
    return np.concatenate([fm_link(silence(before), 0, rng, carrier=False),
                           fm_link(dev + ctcss(len(dev), tone, tone_dev), cnr, rng),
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
    assert not content_mask(S, q, 6.0, _floors(S)).any()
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
    assert not content_mask(S, np.full(len(S), 99.0), 6.0, _floors(S)).any()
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
    assert q.min() >= 6.0 and not content_mask(S, q, 6.0, _floors(S)).any()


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
    assert [s.reason for s in segs] == ["carrier"] and [(round(h[0]), h[2]) for h in holds] == [(30, False)]
    assert sq.content_at is None and not sq.content_seen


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
