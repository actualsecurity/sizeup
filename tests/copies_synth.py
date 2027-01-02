"""Invented radio audio for tests/test_copies.py: speech-like sounds (a gliding pitch, formants, syllables), and one
transmission as two stations would each have it (their own start, noise, gain and sample clock)."""

from __future__ import annotations

import numpy as np

from sizeup.stt import wav_bytes

RATE = 16000


def speech(seed: int, secs: float, rate: int = RATE) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(secs * rate)
    k = max(2, int(secs * 4) + 2)                       # four syllables a second
    at = np.linspace(0, n, k)
    grid = np.arange(n)
    pitch = np.interp(grid, at, rng.uniform(0.85, 1.15, k) * rng.uniform(95, 200))
    phase = 2 * np.pi * np.cumsum(pitch) / rate
    f1, f2 = (np.interp(grid, at, rng.uniform(lo, hi, k)) for lo, hi in ((300, 850), (900, 2400)))
    x = np.zeros(n)
    for h in range(1, 31):
        f = h * pitch
        amp = np.exp(-((f - f1) / 130) ** 2) + 0.6 * np.exp(-((f - f2) / 200) ** 2) + 0.02
        x += np.where(f < 3400, amp, 0) * np.sin(h * phase + rng.uniform(0, 6.28))
    x += 0.15 * rng.standard_normal(n)                  # breath, the same at both stations
    beat = np.interp(grid, np.linspace(0, n, 2 * k), np.tile([0.08, 1.0], k) * rng.uniform(0.5, 1, 2 * k))
    x *= beat
    return x / np.sqrt(np.mean(x ** 2)) * 0.1


def heard(x: np.ndarray, seed: int, snr: float = 20.0, gain: float = 1.0, late: float = 0.0, cut: float = 0.0,
          ppm: float = 0.0, rate: int = RATE) -> np.ndarray:
    """x as one station recorded it: `late` s of its start missing, `cut` s of its end, white noise snr dB under it."""
    if ppm:
        i = np.arange(int(len(x) / (1 + ppm * 1e-6))) * (1 + ppm * 1e-6)
        x = np.interp(i, np.arange(len(x)), x)
    x = x[int(late * rate):len(x) - int(cut * rate)]
    noise = np.random.default_rng(seed).standard_normal(len(x)) * 0.1 * 10 ** (-snr / 20)
    return np.clip((x + noise) * gain, -1, 1)


def clip(x: np.ndarray, rate: int = RATE) -> bytes:
    return wav_bytes(x.astype(np.float32), rate)
