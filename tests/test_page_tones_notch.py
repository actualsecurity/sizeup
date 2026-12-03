"""Paging clips keep their page tones: stored clips went through stt.notch_lines (the whine's notch, 1.5-5.5 kHz) and
a page tone is a steady line too. Synthetic audio only."""

import io
import time
import wave
from dataclasses import replace

import numpy as np
import pytest

from sizeup import stt
from sizeup.app import App
from sizeup.radio.fm import RATE, Channel, Segment
from sizeup.radio.page import decode_tones
from sizeup.radio.tones import ToneEvent
from tests.test_app import FakeWhisper, cfg, tone, voice, wait

PAIRS = [(1031.8, 2400.0), (1600.0, 2856.0), (2280.0, 1800.0)]


def page_audio(pairs, whine_hz=None):
    parts = []
    for a, b in pairs:
        parts += [tone(a, 1.0), tone(b, 3.0), np.zeros(int(0.3 * RATE))]
    v = voice(6.0)
    if whine_hz:
        t = np.arange(len(v)) / RATE
        v = v + 0.003 * np.sin(2 * np.pi * whine_hz * t)
    return np.concatenate(parts + [v]).astype(np.float32)


def level(audio, hz):
    X = np.abs(np.fft.rfft(audio * np.hanning(len(audio))))
    f = np.fft.rfftfreq(len(audio), 1 / RATE)
    return 20 * np.log10(X[np.abs(f - hz) <= 3].max() + 1e-12)


def stored_page(tmp_path, audio):
    app = App(replace(cfg(tmp_path)))
    app._kind = {"South 2": "paging"}
    app.stt.client = FakeWhisper({6: "Engine 61, 209 Westchester Avenue, structure fire"})
    app.stt.start()
    now = time.time()
    app._segment(Channel(470.2, "South 2"), Segment(now, now + len(audio) / RATE, audio, 25.0))
    assert wait(lambda: app.pages)
    page = app.pages[0]
    wav = app.clip(page.id)
    with wave.open(io.BytesIO(wav)) as w:
        stored = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768.0
    return app, page, stored


def hz_pairs(tones):
    return [(round(t.a_hz), round(t.b_hz)) for t in tones]


def test_stored_page_clip_keeps_every_tone_pair(tmp_path):
    audio = page_audio(PAIRS)
    app, page, stored = stored_page(tmp_path, audio)
    tones, _ = decode_tones(stored, app.plan)
    assert hz_pairs(tones) == [(round(a), round(b)) for a, b in PAIRS]
    # each tone within 1 dB of what the same tone is after the clip's own processing without the notch
    ref = stt.radio_voice(audio, nr=False)
    for hz in [h for p in PAIRS for h in p]:
        # (the clip is scaled as a whole, so compare each tone with the 2400 Hz-free reference at the same frequency)
        assert abs(level(stored, hz) - level(ref, hz)) < 1.0, hz


def test_reread_tones_finds_the_pairs_in_the_stored_clip(tmp_path):
    app, page, _ = stored_page(tmp_path, page_audio(PAIRS))
    page.tones, page.tone_seq = [], []
    out = app.reread_tones(page.id)
    assert [(round(p["a_hz"]), round(p["b_hz"])) for p in out["pairs"]] == [(round(a), round(b)) for a, b in PAIRS]


def test_whine_is_still_notched_in_paging_clips_and_fm():
    base = voice(6.0).astype(np.float32)
    t = np.arange(len(base)) / RATE
    whiny = base + 0.1 * np.sin(2 * np.pi * 2870.0 * t).astype(np.float32)
    assert level(stt.radio_voice(whiny, nr=False), 2870) - level(stt.radio_voice(whiny), 2870) > 30        # FM
    prot = (1600.0, 2400.0)
    assert level(stt.radio_voice(whiny, protect=prot), 2870) < level(stt.radio_voice(whiny, nr=False), 2870) - 30


def test_whine_in_a_stored_paging_clip_is_notched_and_tones_kept(tmp_path):
    audio = page_audio(PAIRS, whine_hz=2900.0)
    app, page, stored = stored_page(tmp_path, audio)
    assert hz_pairs(decode_tones(stored, app.plan)[0]) == [(round(a), round(b)) for a, b in PAIRS]
    raw = stt.radio_voice(audio, nr=False)
    voice_part = slice(int(len(audio) - 6.0 * RATE), None)
    assert level(stored[voice_part], 2900) < level(raw[voice_part], 2900) - 20


def test_pairs_below_1500_hz_are_unchanged(tmp_path):
    audio = page_audio([(767.4, 928.1), (903.2, 810.2)])
    app, page, stored = stored_page(tmp_path, audio)
    assert hz_pairs(decode_tones(stored, app.plan)[0]) == [(767, 928), (903, 810)]
    assert level(stored, 767.4) == pytest.approx(level(stt.radio_voice(audio), 767.4), abs=0.1)


def test_weak_990_hz_tone_passes():
    t = np.arange(int(4 * RATE)) / RATE
    weak = (0.02 * np.sin(2 * np.pi * 990.0 * t)).astype(np.float32)
    out = stt.radio_voice(weak, protect=(990.0,))
    assert abs(level(out, 990) - level(stt.radio_voice(weak, nr=False), 990)) < 1.0

