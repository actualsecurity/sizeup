"""The live voice's steady-tone notch (#1125): the clip's tone notches, streamed (radio/liveaudio.py Voice).

The clip notches a steady tone out of the whole transmission. An airband clip runs radio/amtones.py detone (an
aircraft's heterodyne, 150-3500 Hz, with its harmonics: the AM detector's beat between two carriers). FM traffic runs
stt.notch_lines (the whine's lines, 1.5-5.5 kHz). The live voice had neither (#986 / #1043), so a transmission whose
clip played clean streamed with its tone at full level: on HPN Tower, a beat at about 489 Hz with its 2nd and 3rd
harmonics over one aircraft's transmissions played as a loud tone over the voice (2026-12-03).

The same rule, on what has been heard so far:

    look      every NOTCH_HOP (200 ms) of the band's output (8 kHz, before the gain), its last NOTCH_WIN (256 ms):
              Hann, 3.9 Hz bins. A peak is a local maximum `over` dB above the mean (dB) of its +/-`neigh` Hz,
              itself left out (amtones: 10 dB over +/-80 Hz, to 3.3 kHz; notch_lines: 15 dB over +/-40 Hz, to 3.66).
              Its frequency from its phase's step since the last look (a fraction of a Hz: the notch must sit on it).
    a line    a peak (+/-1 bin, amtones' "near") in each of the last NOTCH_LOOK looks (over 1 s of audio), its
              frequency within NOTCH_SPREAD_HZ and NOTCH_SPREAD_REL of it across them, its level within
              NOTCH_LEVEL_DB. A voice's harmonics move with its pitch and swell and stop with its syllables; a held
              vowel ("fiiive", "niner", a filled pause) is shorter and drifts: not a line (2 of 60 synthetic held
              vowels were cut, the clip's detone cut 18).
    notch     each line (TONE_MAX at most, the strongest first) gets amtones' notch: 2nd order, f0 / TONE_Q wide (FM:
              notch_lines' 10 Hz), widened to the line's drift, run twice (|H|^2, like detone's forward-backward
              pass). Causal IIR: no added delay. Faded in over NOTCH_RAMP (its state starts at rest, so the cut also
              builds up over its own time constant): no click.
    follow    each look, the line must still be there: a peak within FOLLOW_HZ of it at FOLLOW_DB of its level (a
              voice passing near it is not it). Retuned as it drifts.
    release   NOTCH_GONE looks without it (0.4 s): faded out over NOTCH_RAMP, then dropped (about 0.45 s after the
              line ends, the voice going on or not). A line that was cut for RECALL_HELD looks and is back within
              RECALL looks (a weak line under a loud word), RECALL_SEEN looks in a row: cut again, once.
    memory    (#1143) each channel's lines that held MEMORY_HOLD looks (2.4 s: a beat; never a held vowel cut by the
              >1 s rule, never a voice's harmonics, voice_set), the last MEMORY_S (5 min) of them, MEMORY_MAX at most
              (LineMemory, kept by LiveAudio; a stream reads it at its start): an aircraft's beat comes back with its
              next transmission (HPN Tower's are 2-3 s: the >1 s rule let half of each play; a longer one seeds it).
              In the stream's first MEMORY_START looks, a remembered line seen MEMORY_SEEN looks in a row, each within
              MEMORY_HZ / MEMORY_REL of it and MEMORY_DB of its level, and not in a steady comb a voice's pitch apart
              (a held vowel's harmonic, any one, has the vowel's next ones beside it; the line's own multiples and
              submultiples are not counted), is cut then (0.4 s). Release and recall as above.
    first     (airband) a heterodyne starts with the carrier, a talker's voice after the key-up: for EARLY_SPAN (0.6 s)
              from the carrier's start, looks every EARLY_HOP (50 ms) on EARLY_WIN (128 ms); a strong line (within
              EARLY_COMB_DB of the strongest) steady EARLY_SEEN looks in a row (frequency within EARLY_HZ and
              EARLY_REL, level within EARLY_DB) that with its multiples carries EARLY_FRAC of the band (before any
              voice), is no voice's comb (voice_set) and has no row of strong harmonics (a voice's fundamental) is
              cut then, ~0.3 s in. Vowels at the key-up: never (0 of 1,080 held vowels, 144 monotone talkers). A
              beat starting mid-speech: the >1 s rule.
    FM alert  a line on FM traffic within ALERT_DB of the voice's loudness or over it, at the stream's seed gain, is a
              signal (an evacuation or alert tone on a fireground channel), never cut for the rest of the stream:
              the whine is a background line under the voice.

Looked for on the band's output before any notch, so a notched line is still seen for as long as it is on the air.
Decided at fixed points in the stream (every NOTCH_HOP of output from its first sample), so the output is the same
however the stream is cut into chunks. A line is cut about 1.1 s after it starts: the stretch before that plays as it
is.

Only on airband and FM traffic, and only on a channel whose kind was given in the config (LiveAudio.kind_set): never
on paging. A page tone is a steady line, and so is South 2's weak 990 Hz tone (#1064 keeps a page's tones out of the
clip's notch), and a channel left to the default kind may be anything.

numpy only (the station's venv has it). Its cost: about the live voice's own, three lines cut (airband).
"""

from __future__ import annotations

import math
import threading
import time
from typing import Callable

import numpy as np

from sizeup.radio.amtones import TONE_BAND, TONE_MAX, TONE_NEIGH_HZ, TONE_OVER_DB, TONE_Q

RATE = 8000                 # the band's output (liveaudio.OUT_RATE)
NOTCH_WIN = 2048            # 256 ms: the spectrum a line is looked for in (3.9 Hz bins) ...
NOTCH_HOP = RATE // 5       # ... every 200 ms of output
NOTCH_LOOK = 5              # a line: a peak in NOTCH_SEEN of the last NOTCH_LOOK looks (0.8 s apart: over 1 s of
NOTCH_SEEN = 5              # audio with the window; a held vowel, "fiiive", "niner", a filled pause, is shorter) ...
NOTCH_SPREAD_HZ = 3.0       # ... its frequency within this across them (a beat drifts 0.3-11 Hz over a whole
                            # transmission: well under this in a second) ...
NOTCH_SPREAD_REL = 0.004    # ... and within this share of it (a held vowel's harmonic drifts ~1% a second; the
                            # beats, 0.1-0.5%)
NOTCH_LEVEL_DB = 4.0        # ... and its level within this (a voice's harmonic swells and stops with each syllable)
FOLLOW_BINS = 2             # a line is still there: a peak within this many bins of it ...
FOLLOW_HZ = NOTCH_SPREAD_HZ  # ... this close to it (it is retuned each look; a beat drifts under 1 Hz in one) ...
FOLLOW_DB = 6.0             # ... and this close to its level (a voice passing the line's frequency: not it)
NOTCH_GONE = 2              # released after this many looks without it (0.2-0.4 s, the window's tail after that)
RECALL = 5                  # a line let go comes back early (RECALL_SEEN looks in a row, not the 1 s a new line
RECALL_SEEN = 2             # needs) if it is there again within RECALL looks (1 s): a weak line under a loud word
MEMORY_S = 300.0            # a channel's confirmed lines (LineMemory): kept this long after they were last confirmed
MEMORY_MAX = 8              # ... this many at most (the oldest go)
MEMORY_SEEN = 2             # a remembered line, back: cut after this many looks in a row (not NOTCH_SEEN) ...
MEMORY_HZ = 2.0             # ... each within this of it, and MEMORY_REL of it (a beat drifts slowly from one
MEMORY_REL = 0.004          #     transmission to the next: followed, each confirmation moving it) ...
MEMORY_STEP_HZ = 1.0        # ... the two within this of each other ...
MEMORY_START = 5            # ... and only in the stream's first looks (1 s): a beat is there from the key-up, as long
                            # as the carrier; a voice's harmonic that lands on it later in the transmission (a held
                            # vowel) is left to the >1 s rule
MEMORY_COMB_HZ = (80.0, 300.0)   # ... and not if it sits in a steady comb, a voice's pitch apart: steady peaks (in both
MEMORY_COMB_REL = 0.015     #     looks, moving under MEMORY_COMB_STEP between them) at f - d and f + d, or f + d and
MEMORY_COMB_STEP = 0.006    #     f + 2d, or f - d and f - 2d, d in MEMORY_COMB_HZ (each within MEMORY_COMB_REL of d,
                            #     3 Hz at least): a held vowel's harmonic, any one, has the vowel's next ones beside
                            #     it; a beat has none. The line's own multiples and submultiples are not them
MEMORY_HOLD = 12            # a line goes into the memory once it has been steady this many looks (2.4 s, the >1 s
                            # rule's 5 counted): a beat in a transmission that long (HPN's recur: a long one seeds
                            # it); a held vowel shorter, never
MEMORY_VOICE = 3            # never remembered, never cut fast: MEMORY_VOICE lines or more on one comb k x d, d a
                            # voice's pitch (MEMORY_COMB_HZ) under the lowest (a beat's own: d is the lowest)
MEMORY_DB = 4.0             # ... and within this of its level (a voice's harmonic, one of many, is weaker than a beat
                            # loud enough to have been cut)
RECALL_HELD = 3             # misses a look or two. Only a line that was cut for RECALL_HELD looks, and once: a held
                            # vowel's harmonic cut by mistake is let go with the vowel and stays let go, the voice's
                            # harmonics near it after are not it
ALERT_DB = 6.0              # FM: a line within this of the voice's loudness (TARGET, after the stream's gain) or over
                            # it is a signal (an evacuation or alert tone), never cut; the whine is under the voice
TARGET_DBFS = -16.0         # (liveaudio.TARGET, stt.TARGET_DBFS: the voice's loudness)
NOTCH_RAMP = RATE // 25     # faded in and out over 40 ms
SPLIT_GROWTH = 1e6          # (the one-pole's block form: at most this growth of r^-n in one piece)

TOP_HZ = 3300.0             # airband: looked for up to here, the live band's flat part (liveaudio.BAND_TOP; over it
                            # the band eases off to 3.7 kHz, and a voice's top edge there read as a peak)
FM_TOP_HZ = 3660.0          # FM traffic: to the live band's top (3.7 kHz, its +/-40 Hz inside it): FG1's whine comb
                            # reaches there (3141.5, 3441.5, 3541.5 Hz, 40 dB over their neighbourhood, 2026-12-03)

# The rules, by kind: (band Hz, over dB, neighbourhood Hz, Q, narrowest notch Hz, a loud line is a signal)
LINE_RULES = {
    # radio/amtones.py: 150-3500 Hz (here to TOP_HZ), 10 dB over +/-80 Hz, Q 30
    "airband": ((TONE_BAND[0], min(TONE_BAND[1], TOP_HZ)), TONE_OVER_DB, TONE_NEIGH_HZ, TONE_Q, 0.0, False),
    # stt.notch_lines: LINE_BAND 1.5-5.5 kHz (here to FM_TOP_HZ), LINE_OVER_DB 15 over +/-40 Hz, +/-LINE_HALF_HZ
    # (5 Hz): 10 Hz wide
    "fm": ((1500.0, FM_TOP_HZ), 15.0, 40.0, float("inf"), 10.0, True),
}

_WIN = np.hanning(NOTCH_WIN)
_WSUM = float(_WIN.sum())
_F = np.fft.rfftfreq(NOTCH_WIN, 1 / RATE)
_DF = float(_F[1])
_PM1 = np.arange(-1, 2)[None, :]
PIECE_MAX = 4096            # (a narrow notch's block form: this many samples at once)

# The first occurrence (airband): a heterodyne starts with the carrier, a talker's voice after the key-up. Looked at
# every EARLY_HOP from the carrier's start for EARLY_SPAN, on EARLY_WIN: a line there is cut once it has held
# EARLY_SEEN looks in a row, its frequency within EARLY_HZ and EARLY_REL, its level within EARLY_DB, and it is not a
# voice's harmonic (voice_set over every peak of the look: a vowel's harmonics are a comb; a beat's own are its
# multiples). A voice later in the transmission is left to the >1 s rule.
EARLY_WIN = 1024            # 128 ms (7.8 Hz bins)
EARLY_HOP = RATE // 20      # 50 ms
EARLY_SPAN = int(0.6 * RATE)   # looked at for this long after the carrier's start
EARLY_SEEN = 4              # (128 ms and 3 x 50 ms: cut ~0.3 s after it starts)
EARLY_HZ = 2.0
EARLY_REL = 0.002
EARLY_DB = 1.5
EARLY_COMB_DB = 20.0        # (a strong peak: this close to the look's strongest; only these are cut, and a voice's comb
                            # is looked for among them; twice in the looks: a voice)
EARLY_NEIGHBOURS = np.array([1 / 2, 1 / 3, 2 / 3, 3 / 4, 1 / 4, 3 / 2, 4 / 3, 5 / 4])   # (a voice's: see _early)
EARLY_HARM = 4              # ... and it has under this many strong multiples (a voice's fundamental has a row of
                            # harmonics; a beat, its 2nd and maybe its 3rd: amtones' survey, 9 and 1 of 21)
EARLY_FRAC = 0.6            # ... and the line and its multiples carry this share of the band's power in each of the
                            # looks: before any voice (a vowel's harmonic and its multiples share it with the rest)
_EWIN = np.hanning(EARLY_WIN)
_EDF = RATE / EARLY_WIN


class _Line:
    """One notch: two identical 2nd-order notch sections (|H|^2), each as x + K x + 2 Re(s), s a complex one-pole
    (the partial fractions of a real biquad), so a block runs as array operations, not a per-sample loop.

    The looks decide (f0, bw, on: at once, for the next look's decisions); what they decided is applied to the audio
    from the sample after the look (events), when the call's audio is run through the line (run)."""

    def __init__(self, f0: float, bw: float, at: int, level: float):
        self.f0, self.bw, self.on, self.gone, self.level = f0, bw, True, 0, level
        self.held = 0               # looks it was followed on
        self.recalled = False       # cut again after it was let go (RECALL: once only)
        self.steady = NOTCH_LOOK    # looks it has been steady (a new line: the >1 s rule's; remembered or recalled: 0)
        self.early = False          # cut by the first-occurrence looks (EARLY_*)
        self.look = 0               # the stream's look it was cut at
        self.s = [0j, 0j]
        self.mix = 0.0              # 0: not cut, 1: cut (ramped toward 1 while _on, toward 0 after)
        self._on = True
        self.born = at              # (the call's sample it starts at)
        self.events: list[tuple[int, float | None, float | None]] = []
        self._set(f0, bw)

    def tune(self, f0: float, bw: float, at: int) -> None:
        self.f0, self.bw = f0, bw
        self.events.append((at, f0, bw))

    def off(self, at: int) -> None:
        self.on = False
        self.events.append((at, None, None))

    @property
    def done(self) -> bool:
        return not self._on and self.mix == 0.0

    def _set(self, f0: float, bw: float) -> None:
        w0 = 2 * np.pi * f0 / RATE
        r = float(np.exp(-np.pi * bw / RATE))
        p = r * np.exp(1j * w0)
        a1, a2 = -2 * r * np.cos(w0), r * r
        d1, d2 = -2 * np.cos(w0) * (1 - r), 1 - r * r           # (b - a: H - 1's numerator, b = 1, -2 cos, 1)
        k = d2 / a2
        e0, e1 = -k, d1 - k * a1
        self.k, self.p = k, p
        self.a = (e0 + e1 / p) / (1 - np.conj(p) / p)
        piece = min(PIECE_MAX, max(1, int(np.log(SPLIT_GROWTH) / max(-np.log(r), 1e-9))))
        self.pw = np.exp(np.arange(piece) * np.log(p))            # p^n over a piece
        self.ipw = 1.0 / self.pw

    def _section(self, x: np.ndarray, i: int) -> np.ndarray:
        out = np.empty(len(x))
        s, piece = self.s[i], len(self.pw)
        for j in range(0, len(x), piece):
            xx = x[j:j + piece]
            n = len(xx)
            acc = self.pw[:n] * (self.p * s + self.a * np.cumsum(xx * self.ipw[:n]))  # s[t] = p^(t+1) s0 + a sum p^(t-u) x[u]
            out[j:j + n] = xx * (1 + self.k) + 2 * acc.real
            s = acc[-1]
        self.s[i] = s
        return out

    def _apply(self, x: np.ndarray) -> np.ndarray:
        z = self._section(self._section(x, 0), 1)
        target = 1.0 if self._on else 0.0
        if self.mix == target:
            return z if target else x
        m = np.clip(self.mix + (1.0 if self._on else -1.0) / NOTCH_RAMP * np.arange(1, len(x) + 1), 0.0, 1.0)
        self.mix = float(m[-1])
        return x + m * (z - x)

    def run(self, x: np.ndarray) -> np.ndarray:
        """This call's audio through the line, what the looks decided applied where they decided it."""
        pos, self.born = self.born, 0
        out = [x[:pos]] if pos else []
        for at, f0, bw in self.events + [(len(x), -1.0, None)]:
            if at > pos:
                out.append(self._apply(x[pos:at]))
                pos = at
            if f0 is None:
                self._on = False                            # (let go: faded out from here)
            elif bw is not None:
                self._set(f0, bw)                           # (retuned from here)
        self.events = []
        return np.concatenate(out) if len(out) > 1 else (out[0] if out else x)


def voice_set(freqs: list[float]) -> set[int]:
    """The indexes of the lines that are a voice's harmonics: MEMORY_VOICE or more of them on one comb k x d (k >= 2,
    with no common factor), d a voice's pitch (MEMORY_COMB_HZ) under the lowest of them. A beat's harmonics are its own
    multiples (their spacing the lowest), never this."""
    x = np.asarray(freqs, np.float64)
    if len(x) < MEMORY_VOICE:
        return set()
    f = np.sort(x)
    a, b = np.triu_indices(len(f), 1)
    p = ((f[b] - f[a])[:, None] / np.arange(1, 4)[None, :]).ravel()    # (the two may be 1-3 harmonics apart)
    low = np.repeat(f[a], 3)
    p = np.unique(np.round(p[(p >= MEMORY_COMB_HZ[0]) & (p <= MEMORY_COMB_HZ[1]) & (p < low - 3.0)], 3))  # (to the mHz:
    # the same pitch from several pairs, looked at once)
    if not len(p):
        return set()
    k = np.round(x[None, :] / p[:, None])
    on = (k >= 2) & (np.abs(x[None, :] - k * p[:, None]) <= np.maximum(3.0, MEMORY_COMB_REL * p)[:, None])
    out: set[int] = set()
    for r in np.flatnonzero(on.sum(axis=1) >= MEMORY_VOICE):
        idx = np.flatnonzero(on[r])
        # (and p their own spacing: k with no common factor. 335, 670, 1005 sit on 167.5 Hz's k = 2, 4, 6: a comb of
        # 335 Hz, the lowest, a beat's)
        if math.gcd(*(int(v) for v in k[r, idx])) == 1:
            out.update(int(i) for i in idx)
    return out


class LineMemory:
    """A channel's lines that held lately: an aircraft's beat comes back with each of its transmissions (2-3 s at HPN
    Tower: the >1 s rule let half of each play, #1143), so a remembered line is cut after MEMORY_SEEN looks. Only a
    line steady MEMORY_HOLD looks (2.4 s) goes in (never one look, never a held vowel the >1 s rule cut), and never a
    voice's harmonics (voice_set); each confirmation moves it (drift) and keeps it MEMORY_S more; MEMORY_MAX at most.
    One per channel (LiveAudio), never for paging; a stream reads it once, at its start."""

    def __init__(self, clock: Callable[[], float] = time.time):
        self.clock = clock
        self._lock = threading.Lock()
        self._lines: list[dict] = []            # {f0, bw, level, t}

    def snapshot(self) -> list[dict]:
        now = self.clock()
        with self._lock:
            self._lines = [m for m in self._lines if now - m["t"] <= MEMORY_S]
            return [dict(m) for m in self._lines]

    def confirm(self, f0: float, bw: float, level: float) -> None:
        now = self.clock()
        with self._lock:
            for m in self._lines:
                if abs(m["f0"] - f0) <= max(MEMORY_HZ, bw / 2):
                    m.update(f0=f0, bw=max(m["bw"], bw), level=level, t=now)
                    return
            lines = self._lines + [{"f0": f0, "bw": bw, "level": level, "t": now}]
            voice = voice_set([m["f0"] for m in lines])
            if len(lines) - 1 in voice:                     # (a voice's harmonics: none of them kept)
                self._lines = [m for i, m in enumerate(self._lines) if i not in voice]
                return
            self._lines = lines
            if len(self._lines) > MEMORY_MAX:
                self._lines.remove(min(self._lines, key=lambda m: m["t"]))


class LineNotch:
    """A stream's steady-tone notch (rule: "airband" or "fm", LINE_RULES). __call__ the band's output in order, any
    cut; the same out, sample for sample."""

    def __init__(self, rule: str, memory: LineMemory | None = None):
        (lo, hi), self.over, neigh, self.q, self.min_bw, self.alert = LINE_RULES[rule]
        self.gain: float | None = None          # the stream's seed gain (Voice): FM's alert rule (ALERT_DB) ...
        self.signals: list[float] = []          # ... and the lines it found loud: never cut in this stream (the gain
                                                # coming down under a loud tone must not turn it into "whine")
        k = max(3, int(round(neigh / _DF)))
        b0, b1 = max(int(np.ceil(lo / _DF)), k + 1), min(int(hi / _DF), len(_F) - k - 2)
        self.k, self.b0, self.b1 = k, b0, b1
        self.span = slice(b0 - k - 1, b1 + k + 2)       # the band's bins and their neighbourhoods
        n = b1 - b0 + 1
        self.buf = np.zeros(NOTCH_WIN)          # the last NOTCH_WIN samples in (before any notch)
        self.fill = 0                           # samples in so far (up to NOTCH_WIN: the window is full)
        self.at = 0                             # samples in since the last look
        self.near = np.zeros((NOTCH_LOOK, n), bool)     # each look's peaks, +/-1 bin
        self.count = np.zeros(n, np.int16)              # ... how many of the looks have one, per bin
        self.freq = np.full((NOTCH_LOOK, n), np.nan)    # ... their interpolated frequency
        self.level = np.full((NOTCH_LOOK, n), -np.inf)  # ... and level (dB)
        self.row = 0
        self.prev: np.ndarray | None = None     # the last look's spectrum (complex), for the phase's step
        self.lines: list[_Line] = []
        self.gone: list[dict] = []              # lines let go lately, to be cut again early (RECALL)
        self._t = 0                             # (the look's place in the call now being taken)
        self.memory = memory                    # the channel's confirmed lines (None: none kept) ...
        known = memory.snapshot() if memory else []
        voice = voice_set([m["f0"] for m in known])         # (a voice's harmonics, should any be there: never cut fast)
        self.known = [dict(m, seen=0, last=None, used=i in voice) for i, m in enumerate(known)]
        self.looks = 0                          # (looks taken in this stream)
        self.start = 0                          # the carrier's first sample (Voice: after the pre-roll)
        self.n_in = 0                           # samples in so far
        self.early = rule == "airband"          # the first occurrence's looks (airband only)
        self.e_next: int | None = None          # (the next early look's sample)
        self.e_prev: np.ndarray | None = None
        self.e_tracks: list[dict] = []

    @property
    def notched(self) -> list[float]:
        """The lines being cut now (Hz)."""
        return [ln.f0 for ln in self.lines if ln.on]

    def __call__(self, y: np.ndarray) -> np.ndarray:
        y = np.asarray(y, np.float64)
        pos = 0
        while pos < len(y):                     # the looks first: they see the audio before any notch
            m = min(len(y) - pos, NOTCH_HOP - self.at)
            if self.early:
                if self.e_next is None:
                    self.e_next = self.start + EARLY_WIN
                m = min(m, max(1, self.e_next - self.n_in))
            self._keep(y[pos:pos + m])
            self.at += m
            pos += m
            self.n_in += m
            if self.early and self.n_in == self.e_next:
                self._t = pos
                self._early()
                self.e_next += EARLY_HOP
                if self.e_next > self.start + EARLY_SPAN:
                    self.early = False
            if self.at == NOTCH_HOP:
                self.at, self._t = 0, pos
                self._look()
        for ln in self.lines:
            y = ln.run(y)
        self.lines = [ln for ln in self.lines if not ln.done]
        return y

    def _keep(self, seg: np.ndarray) -> None:
        n = len(seg)
        if n >= NOTCH_WIN:
            self.buf[:] = seg[-NOTCH_WIN:]
        else:
            self.buf[:-n] = self.buf[n:]
            self.buf[-n:] = seg
        self.fill = min(self.fill + n, NOTCH_WIN)

    def _look(self) -> None:
        """One look: this window's peaks into the ring, then lines started, followed and released."""
        r = self.row = (self.row + 1) % NOTCH_LOOK
        self.looks += 1
        self.count -= self.near[r]
        self.near[r] = False
        self.freq[r] = np.nan
        self.level[r] = -np.inf
        if self.fill >= NOTCH_WIN // 2:
            self._peaks(r)
            self.count += self.near[r]
        seen = self.near[r]
        for ln in self.lines:                               # followed: seen this look, steady, or let go
            if not ln.on:
                continue
            j = int(round(ln.f0 / _DF)) - self.b0
            lo, hi = max(0, j - FOLLOW_BINS), min(len(seen), j + FOLLOW_BINS + 1)
            fr, lv = self.freq[r, lo:hi], self.level[r, lo:hi]
            ok = np.isfinite(fr) & (np.abs(fr - ln.f0) <= FOLLOW_HZ)
            if not ln.early:                                # (a first-occurrence line: its level taken from the
                ok &= np.abs(lv - ln.level) <= FOLLOW_DB    #  first main look with its window full)
            if not ok.any():
                ln.gone += 1
                if ln.gone >= NOTCH_GONE:
                    ln.off(self._t)
                    if ln.held >= RECALL_HELD and not ln.recalled:
                        self.gone.append({"f0": ln.f0, "bw": ln.bw, "level": ln.level, "since": 0, "seen": 0})
                continue
            i = int(np.argmax(np.where(ok, lv, -np.inf)))
            if self._loud(float(lv[i])):
                self.signals.append(ln.f0)
                ln.off(self._t)                             # (FM: as loud as the voice now: a signal, let through)
                continue
            ln.gone, ln.level, f_now = 0, float(lv[i]), float(fr[i])
            ln.early = ln.early and self.fill < NOTCH_WIN
            ln.held += 1
            ln.steady += 1
            if self.memory is not None and ln.steady >= MEMORY_HOLD:
                self.memory.confirm(f_now, ln.bw, ln.level)     # (steady 2 s: remembered, or kept)
            if abs(f_now - ln.f0) > ln.bw / 40:            # (0.4 Hz off a 16 Hz notch: 50 dB)
                ln.tune(f_now, ln.bw, self._t)              # (a drifting beat: followed)
        active = sum(ln.on for ln in self.lines)
        for g in list(self.gone):                           # a line let go lately, back: cut again early, once
            g["since"] += 1
            j = int(round(g["f0"] / _DF)) - self.b0
            lo, hi = max(0, j - FOLLOW_BINS), min(len(seen), j + FOLLOW_BINS + 1)
            fr, lv = self.freq[r, lo:hi], self.level[r, lo:hi]
            ok = np.isfinite(fr) & (np.abs(fr - g["f0"]) <= FOLLOW_HZ) & (np.abs(lv - g["level"]) <= FOLLOW_DB)
            if not ok.any():
                g["seen"] = 0                               # (in a row)
                if g["since"] >= RECALL:
                    self.gone.remove(g)
                continue
            i = int(np.argmax(np.where(ok, lv, -np.inf)))
            g["f0"], g["level"], g["seen"] = float(fr[i]), float(lv[i]), g["seen"] + 1
            if self._loud(g["level"]) or any(abs(g["f0"] - x) <= 3 * _DF for x in self.signals):
                self.gone.remove(g)                         # (FM: a signal now)
                continue
            if g["seen"] < RECALL_SEEN:
                continue
            self.gone.remove(g)
            if active < TONE_MAX and not any(ln.on and abs(ln.f0 - g["f0"]) <= g["bw"] for ln in self.lines):
                ln = _Line(g["f0"], g["bw"], self._t, g["level"])
                ln.recalled, ln.steady, ln.look = True, 0, self.looks
                self.lines.append(ln)
                active += 1
        for k in self.known:                                # a remembered line, back: cut after MEMORY_SEEN looks
            if k["used"] or self.looks > MEMORY_START:
                continue
            j = int(round(k["f0"] / _DF)) - self.b0
            lo, hi = max(0, j - FOLLOW_BINS), min(len(seen), j + FOLLOW_BINS + 1)
            fr, lv = self.freq[r, lo:hi], self.level[r, lo:hi]
            ok = (np.isfinite(fr) & (np.abs(fr - k["f0"]) <= min(MEMORY_HZ, MEMORY_REL * k["f0"]))
                  & (np.abs(lv - k["level"]) <= MEMORY_DB))
            if not ok.any():
                k["seen"], k["last"] = 0, None
                continue
            i = int(np.argmax(np.where(ok, lv, -np.inf)))
            f_now, l_now = float(fr[i]), float(lv[i])
            steady = k["last"] is not None and abs(f_now - k["last"]) <= MEMORY_STEP_HZ
            k["seen"], k["last"] = (k["seen"] + 1 if steady else 1), f_now
            if k["seen"] < MEMORY_SEEN or active >= TONE_MAX:
                continue
            if any(ln.on and abs(ln.f0 - f_now) <= max(ln.bw, 3 * _DF) for ln in self.lines):
                k["used"] = True                            # (cut already)
                continue
            if self._comb(f_now, r):
                continue                                    # (a held vowel's harmonic: left to the >1 s rule)
            if self._loud(l_now) or any(abs(f_now - x) <= 3 * _DF for x in self.signals):
                k["used"] = True                            # (FM: a signal, never cut)
                continue
            ln = _Line(f_now, k["bw"], self._t, l_now)
            ln.steady, ln.look = 0, self.looks              # (it goes back in only once it has held 2.4 s)
            self.lines.append(ln)
            k["used"] = True
            active += 1
        if active >= TONE_MAX:
            return
        cand = np.flatnonzero(self.count >= NOTCH_SEEN)
        for ln in self.lines:                               # (a line's own bins: cut already)
            if ln.on:
                cand = cand[np.abs((cand + self.b0) * _DF - ln.f0) > max(ln.bw, 3 * _DF)]
        if not len(cand):
            return
        # each candidate's peaks, its bin and the bins either side, over the looks: steady in frequency and level
        cols = np.clip(cand[:, None] + np.arange(-1, 2)[None, :], 0, seen.shape[0] - 1)
        fr = self.freq[:, cols].transpose(1, 0, 2).reshape(len(cand), -1)
        lv = self.level[:, cols].transpose(1, 0, 2).reshape(len(cand), -1)
        ok = np.isfinite(fr)
        n = ok.sum(axis=1)
        fs = np.where(ok, fr, 0.0).sum(axis=1) / np.maximum(n, 1)
        spread = np.where(ok, fr, -np.inf).max(axis=1) - np.where(ok, fr, np.inf).min(axis=1)
        lspread = np.where(ok, lv, -np.inf).max(axis=1) - np.where(ok, lv, np.inf).min(axis=1)
        lmean = np.where(ok, lv, 0.0).sum(axis=1) / np.maximum(n, 1)
        good = np.where((n > 0) & (spread <= np.minimum(NOTCH_SPREAD_HZ, NOTCH_SPREAD_REL * fs))
                        & (lspread <= NOTCH_LEVEL_DB))[0]
        for i in good[np.argsort(-lmean[good])]:            # the strongest first
            if active >= TONE_MAX:
                break
            last = self.freq[r, cols[i]]
            last = last[np.isfinite(last)]
            f0 = float(last.mean()) if len(last) else float(fs[i])      # (where it is now)
            if any(ln.on and abs(f0 - ln.f0) <= max(ln.bw, 3 * _DF) for ln in self.lines):
                continue                                    # (that line's: already cut)
            if any(abs(f0 - g) <= 3 * _DF for g in self.signals):
                continue                                    # (FM: a signal heard in this stream)
            if self._loud(float(lmean[i])):
                self.signals.append(f0)
                continue                                    # (FM: a signal, not whine)
            self.lines.append(_Line(f0, self._bw(f0, float(spread[i])), self._t, float(lmean[i])))
            self.lines[-1].look = self.looks
            active += 1

    def _early(self) -> None:
        """One early look (the first occurrence): this window's peaks, followed look to look; a steady one that is not a
        voice's harmonic cut now."""
        X = np.fft.rfft(self.buf[-EARLY_WIN:] * _EWIN)
        prev, self.e_prev = self.e_prev, X
        D = 10 * np.log10(X.real ** 2 + X.imag ** 2 + 1e-20)
        k = max(3, int(round(TONE_NEIGH_HZ / _EDF)))
        b0, b1 = max(int(np.ceil(LINE_RULES["airband"][0][0] / _EDF)), k + 1), int(TOP_HZ / _EDF)
        c = np.concatenate(([0.0], np.cumsum(D)))
        i = np.arange(b0, b1 + 1)
        base = (c[i + k + 1] - c[i - k] - (c[i + 3] - c[i - 2])) / (2 * k - 4)
        d = D[i]
        pk = i[(d >= D[i - 1]) & (d >= D[i + 1]) & (d - base > self.over)]
        peaks = []
        for j in pk:
            a, b, cc = D[j - 1], D[j], D[j + 1]
            den = a - 2 * b + cc
            frac = float(np.clip(0.5 * (a - cc) / den, -1, 1)) if abs(den) > 1e-9 else 0.0
            if prev is not None:                            # (the phase's step: a fraction of a Hz)
                period = EARLY_WIN / EARLY_HOP
                step = np.angle(X[j] * np.conj(prev[j])) - 2 * np.pi * j * EARLY_HOP / EARLY_WIN
                off = float(np.angle(np.exp(1j * step))) * period / (2 * np.pi)
                off += round((frac - off) / period) * period
                frac = off if abs(off - frac) < 0.25 else frac
            peaks.append(((j + frac) * _EDF, float(b)))
        P = X.real ** 2 + X.imag ** 2
        band = float(P[b0:b1 + 1].sum()) + 1e-30
        pf = np.array([f for f, _l in peaks])
        pw = np.array([float(P[max(0, int(round(f / _EDF)) - 2):int(round(f / _EDF)) + 3].sum()) for f, _l in peaks])

        def family(f: float) -> float:                     # (the share of the band in f and its multiples)
            m = np.round(pf / f)
            return float(pw[(m >= 1) & (np.abs(pf - m * f) <= np.maximum(3.0, 0.01 * pf))].sum()) / band
        top = max((lv for _f, lv in peaks), default=0.0)
        strong = [n for n, (_f, lv) in enumerate(peaks) if lv >= top - EARLY_COMB_DB]
        voice = {strong[i] for i in voice_set([peaks[n][0] for n in strong])}   # (a voice's comb: its strong peaks)
        sf = np.array([peaks[n][0] for n in strong])
        for n in range(len(peaks)):                         # (a voice's fundamental: a row of strong harmonics on it;
            m = np.round(sf / peaks[n][0])                  #  and a weak line is not the loud beat this is for)
            row = int(((m >= 2) & (np.abs(sf - m * peaks[n][0]) <= np.maximum(3.0, 0.01 * sf))).sum())
            if row >= EARLY_HARM - 1 or n not in strong:
                voice.add(n)
            # (a voice's harmonic has its neighbours a pitch d away, h - 1 or h + 1 of h: a peak, any, at f x 1/2, 1/3,
            # 2/3, 3/4, 1/4, 3/2, 4/3, 5/4 with d under the lowest peak: a hummed "mmm" with one formant has its other
            # harmonics weak or under the roll-off, never all of them. A beat's own: d is the beat, the lowest)
            f = peaks[n][0]
            near = np.abs(pf[:, None] - f * EARLY_NEIGHBOURS[None, :]) <= np.maximum(3.0, 0.01 * f)
            if np.any(near.any(axis=1) & (np.abs(pf - f) < pf.min() - 3.0)):
                voice.add(n)
        tracks = []
        for n, (f, lv) in enumerate(peaks):
            t = next((t for t in self.e_tracks if abs(t["f"][-1] - f) <= 3.0), None)
            t = {"f": (t["f"] if t else []) + [f], "l": (t["l"] if t else []) + [lv],
                 "v": (t["v"] if t else []) + [n in voice], "s": (t["s"] if t else []) + [family(f)]}
            tracks.append(t)
        self.e_tracks = tracks                              # (a track not seen this look is gone: in a row)
        active = sum(ln.on for ln in self.lines)
        for t in tracks:
            if (len(t["f"]) < EARLY_SEEN or sum(t["v"][-EARLY_SEEN:]) >= 2 or min(t["s"][-EARLY_SEEN:]) < EARLY_FRAC
                    or active >= TONE_MAX):
                continue
            fr, lv = np.array(t["f"][-EARLY_SEEN:]), np.array(t["l"][-EARLY_SEEN:])
            f0 = float(fr[-1])
            if np.ptp(fr) > min(EARLY_HZ, EARLY_REL * f0) or np.ptp(lv) > EARLY_DB:
                continue
            if any(ln.on and abs(ln.f0 - f0) <= max(ln.bw, 3 * _DF) for ln in self.lines):
                continue
            if self._loud(float(lv[-1]) + 20 * np.log10(NOTCH_WIN / EARLY_WIN)):
                continue
            ln = _Line(f0, self._bw(f0, float(np.ptp(fr))), self._t, float(lv[-1]) + 20 * np.log10(NOTCH_WIN / EARLY_WIN))
            ln.look, ln.early, ln.steady = self.looks, True, 0      # (into the memory only once it has held 2.4 s)
            self.lines.append(ln)
            active += 1

    def _comb(self, f0: float, r: int) -> bool:
        """f0 is one of a voice's steady harmonics (a held vowel), not a lone beat: steady peaks (this look and the one
        before) a pitch d apart beside it (MEMORY_COMB_HZ), not counting f0's own multiples and submultiples."""
        p = (r - 1) % NOTCH_LOOK
        a, b = np.unique(np.round(self.freq[r][np.isfinite(self.freq[r])], 2)), self.freq[p][np.isfinite(self.freq[p])]
        if not len(a) or not len(b):
            return False
        q = a[np.abs(a[:, None] - b[None, :]).min(axis=1) <= MEMORY_COMB_STEP * a]   # (steady: in both looks)
        keep = []
        for x in q:                                         # (a beat's own harmonics: f0's multiples and submultiples)
            tol = max(3.0, MEMORY_COMB_REL * x)
            if any(abs(x - m * f0) <= tol or abs(x - f0 / m) <= tol for m in range(2, 9)):
                continue
            keep.append(x)
        if not keep:
            return False

        def has(hz: float, d: float) -> bool:              # (the other side: any steady peak, f0's own harmonics too:
            return bool(np.any(np.abs(q - hz) <= max(3.0, MEMORY_COMB_REL * d)))   # a vowel's 4th is f0's 2nd)
        for x in keep:
            d = abs(x - f0)
            if not MEMORY_COMB_HZ[0] <= d <= MEMORY_COMB_HZ[1]:
                continue
            s = 1.0 if x > f0 else -1.0                     # (x = f0 + s d)
            if has(f0 - s * d, d) or has(f0 + 2 * s * d, d):
                return True
        return False

    def _loud(self, level_db: float) -> bool:
        """FM (ALERT_DB): a line of this peak level (dB, the window's spectrum) is within ALERT_DB of the voice's
        loudness or over it, at the stream's gain: a sine of amplitude A peaks at A * sum(window) / 2."""
        if not self.alert or not self.gain:
            return False
        rms = 10 ** (level_db / 20) * 2 / _WSUM / np.sqrt(2) * self.gain
        return 20 * np.log10(rms + 1e-15) >= TARGET_DBFS - ALERT_DB

    def _bw(self, f0: float, spread: float) -> float:
        """amtones.notch_gain's width: f0 / Q or the drift and 4 Hz, whichever is wider (FM: 10 Hz at least)."""
        return max(f0 / self.q, spread + 4.0, self.min_bw)

    def _peaks(self, r: int) -> None:
        """This look's peaks: near, freq and level of ring row r. A peak's frequency from its phase's step since the
        last look (a steady tone's to a small fraction of a Hz: a notch 10-16 Hz wide must sit on it), else from the
        parabola through its bin and the two either side."""
        X = np.fft.rfft(self.buf * _WIN)
        prev, self.prev = self.prev, (X if self.fill >= NOTCH_WIN else None)
        b0, k = self.b0, self.k
        Xs = X[self.span]
        D = 10 * np.log10(Xs.real ** 2 + Xs.imag ** 2 + 1e-20)
        c = np.cumsum(D)
        # the mean (dB) of +/-k bins, the bin and its +/-2 left out (a line's own main lobe)
        n = len(D) - 2 * k - 2                                  # (the band's bins: D[k + 1:k + 1 + n])
        base = (c[2 * k + 1:2 * k + 1 + n] - c[:n] - (c[k + 3:k + 3 + n] - c[k - 2:k - 2 + n])) / (2 * k - 4)
        d = D[k + 1:k + 1 + n]
        pk = (d >= D[k:k + n]) & (d >= D[k + 2:k + 2 + n]) & (d - base > self.over)
        if not pk.any():
            return
        j = np.flatnonzero(pk)
        a, b, cc = D[j + k], D[j + k + 1], D[j + k + 2]
        den = a - 2 * b + cc
        frac = np.clip(np.where(np.abs(den) > 1e-9, 0.5 * (a - cc) / np.where(np.abs(den) > 1e-9, den, 1.0), 0.0), -1, 1)
        kb = b0 + j
        if prev is not None and self.fill >= NOTCH_WIN:
            step = np.angle(X[kb] * np.conj(prev[kb])) - 2 * np.pi * kb * NOTCH_HOP / NOTCH_WIN
            period = NOTCH_WIN / NOTCH_HOP                      # (the step tells the offset only modulo this, bins)
            off = np.angle(np.exp(1j * step)) * period / (2 * np.pi)
            off += np.round((frac - off) / period) * period      # (... the one nearest the parabola's)
            frac = np.where(np.abs(off - frac) < 0.25, off, frac)
        f = (kb + frac) * _DF
        jj = (j[:, None] + _PM1).ravel()                    # (each peak and the bins either side: "near")
        ok = (jj >= 0) & (jj < self.near.shape[1])
        jj = jj[ok]
        self.near[r, jj] = True
        self.freq[r, jj] = np.repeat(f, 3)[ok]
        self.level[r, jj] = np.repeat(b, 3)[ok]
