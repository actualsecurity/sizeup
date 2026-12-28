"""Live vs clip, measured on the station (A/B metrics): how what a listener heard live (radio/liveaudio.py Voice, then
mu-law or 16-bit PCM) differs from the clip of the same transmission (stt.radio_voice, as App._keep_clip stores it). Numbers only.

P25 streams (#1495, radio/livep25.py: kind p25, the label its talkgroup's) are measured the same way, at most 3 held at once.
Their live voice has no filter: a lag of about 0, and what the decoder has under 300 Hz is in live only (level, tilt).

The admin (2026-12): live still does not sound as good as the recording. Before changing the live voice again, each
difference is measured on the station, per transmission, on real audio: the level, the gain over time (pumping, the
attack), the spectrum (tilt), steady tones the clip notched and live kept, steps at the 250 ms chunk edges, the soft
limiter, the noise floor in the gaps.

What is kept, and for how long: nothing on disk, ever. A sampled stream's live chunks (the bytes the lane sent, in the stream's
codec, CAP_S of samples at most) are held in memory from its first chunk to its end; at an end with clips, the comparison is queued
(QUEUE at most) and a worker thread decodes them, reads the part of the clip live overlaps from App's in-memory clips (the
same PCM its WAV got), measures (a best correlation under MIN_R: not the same audio, counted "unaligned", no measurement line), logs one line, and drops both. An end without a clip (dropped, lost, cut by the lane) drops the buffer at
once; a buffer left over (an end never seen) is dropped STALE_S after it began.

Sampled: at most one stream per channel per EVERY_S (2 min; channels whose labels differ only in digits, FG1 and
FG2, are one: the log's repeat limit folds digits), only streams the lane admitted (someone was listening) and only
while their chunks went to the lane; at most HELD buffers at once. On the reader thread this is a bytes append per
250 ms chunk; the work (about 15-60 ms of CPU for a 10-60 s transmission) runs on the worker, niced on Linux.

The station log (CloudWatch /sizeup/station), one line per sampled stream, for its longest clip (a key-up cut or a
paging continuation makes several; a missing value is "?"):

    live A/B <label> <sid> <kind> <clip s> s lag <+ms> ms r <corr>: level <live>/<clip> dBFS (<live-clip>);
    gain std <dB> range <dB> attack <+dB> dB; tilt 250 <+dB> 500 <+dB> 1k <+dB> 2k <+dB> dB, lsd <dB> dB;
    tones <Hz> Hz +<dB> dB, ... | none; edges <over>/<edges> (clip <over>); knee <live %>/<clip %>;
    floor <live>/<clip> dBFS, snr <live>/<clip> dB; cpu <ms> ms

(on one line) and per channel, once an hour after its first comparison, the medians of the hour:

    live A/B hour <label>: <n> tx, level <+dB> dB, gain std <dB> range <dB> attack <+dB> dB,
    tilt 250 <+dB> 500 <+dB> 1k <+dB> 2k <+dB> dB, lsd <dB> dB, tones in <k>/<n> tx (<Hz> Hz +<dB> dB),
    edges <over>/<edges> (clip <over>), knee <live %>/<clip %>, floor <+dB> dB, snr <+dB> dB, lag <ms> ms r <corr>,
    cpu <ms> ms

a line for each sampled stream that was not compared, saying why:

    live A/B <label> <sid> <kind>: not compared: ended <lost | dropped> | no live audio held | clip missing (not in
    memory) | short (<s> s overlap, live <s> s, clip <s> s, r <corr>) | unaligned (r <corr> at lag <+ms> ms, ...)

and, an hour after the first stream the lane admitted (then after the next one), the hour's counts:

    live A/B hour: <n> sampled, <k> compared in <min> min; not compared: ended without a clip <k>, clip missing <k>,
    short <k>, unaligned <k>, busy <k>, errors <k>; not sampled <k> (the channel's 2 min slot); <k> held

(the reasons with a count only), or, when none of them was compared, "live A/B warning: none of <n> sampled stream(s)
compared in <min> min: <the reasons>; ...".

What each number is (live and clip both at 8 kHz, aligned to the sample: the clip's offset in the stream, then the
best cross-correlation within SEARCH_S of it, the live voice's own filter delay, about 21 ms, included):
    level    radio_voice's speech loudness (RMS of the 20 ms blocks 8 dB over the 5th percentile), each on its own
    gain     live over clip per 50 ms block where the clip is speech, dB: its std and its 5-95 % range (pumping), and
             attack: the median of the first 1 s of speech minus the median of all (negative: live starts too quiet)
    tilt     each octave's power live over clip, dB, less their mean (the level is above); lsd: the log-spectral
             distance (250-3300 Hz, the level taken out, each bin within +/-20 dB: a notch's depth is not the lsd)
    tones    steady lines (a whole-transmission spectrum, 15 dB over their +/-40 Hz neighbourhood, as stt.notch_lines
             finds them) in live that the clip has 10 dB weaker or not at all: the whine and heterodynes it notched
    edges    chunk edges where live's sample-to-sample step is over 3x the RMS step round it; the clip's at the same
             places (it has no edges: its count is the chance rate)
    knee     the share of samples past the soft limiter's knee (0.6)
    floor    the RMS of the dead air (the clip's quietest blocks: its 5th percentile + 3 dB), both on the same blocks;
             snr: level minus floor

Off with [radio] live_ab = false (config.py; on by default)."""

from __future__ import annotations

import os
import queue
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from sizeup.logerr import kind as errkind
from sizeup.logscrub import shape
from sizeup.radio.fm import RATE
from sizeup.radio.liveaudio import ALIAS_TAPS, BAND_TAPS, CODEC, CODEC_PCM16, OUT_RATE, mulaw_decode

EVERY_S = 120.0         # at most one stream per channel this often (the station's log ships 5 lines of one shape per
                        # 10 min and folds the rest: sizeup/logscrub.py Repeats; one a minute would lose half). Its
                        # shape folds digits, so channels whose labels differ only in digits (FG1, FG2) share the slot
MIN_R = 0.3             # under this correlation the two are not aligned: counted "unaligned", not measured
LSD_CLAMP_DB = 20.0     # a bin's live/clip ratio counted at most this far out (a notched tone's bins: not the lsd)
PCM16 = CODEC_PCM16     # the codecs a chunk can be in (radio/liveaudio.py): 16-bit LE PCM, else mu-law
CAP_S = 60.0            # a stream's live audio held at most this long (its start: the clips are there)
HELD = 6                # streams held at once, every channel
QUEUE = 4               # comparisons waiting for the worker
STALE_S = 300.0         # a buffer whose end never came: dropped this long after it began
SUMMARY_S = 3600.0      # each channel's medians this often
SEARCH_S = 0.05         # the cross-correlation's reach round the expected offset
ALIGN_S = 8.0           # ... over at most this much
MIN_S = 1.0             # compared only over at least this much
TONE_MAX = 1 << 18      # the tone search's spectrum: at most this many samples (33 s)
KNEE = 0.6              # Voice's and radio_voice's soft-limit knee
EDGE_X = 3.0
BANDS = ((250.0, 500.0, "250"), (500.0, 1000.0, "500"), (1000.0, 2000.0, "1k"), (2000.0, 3700.0, "2k"))
DELAY_S = (ALIAS_TAPS - 1) / 2 / RATE + (BAND_TAPS - 1) / 2 / OUT_RATE    # the live voice's FIRs (linear phase)


@dataclass
class _Buf:
    sid: str
    label: str
    kind: str
    born: float
    t0: float | None = None                         # air time of data[0]
    codec: str = CODEC                              # the stream's (fixed at its start)
    data: bytearray = field(default_factory=bytearray)
    edges: list = field(default_factory=list)       # sample index of each chunk's start after the first
    run_end: int | None = None                      # sample where the audio first jumped (a continuation): compared to here
    next_t: float = 0.0


def decode(data: bytes, codec: str = CODEC) -> np.ndarray:
    """A stream's chunk bytes -> float samples: "pcm16_8k" (16-bit little-endian) or mu-law."""
    if codec == PCM16:
        return (np.frombuffer(data[:len(data) // 2 * 2], "<i2") / 32768.0).astype(np.float32)
    return mulaw_decode(data)


# -- the measurements (pure: tests call them directly) -------------------------------------------------------------------

def _blocks(x: np.ndarray, n: int) -> np.ndarray:
    k = len(x) // n
    return np.sqrt((x[:k * n].reshape(k, n) ** 2).mean(axis=1)) + 1e-12


def _db(x):
    return 20 * np.log10(np.maximum(x, 1e-12))


def speech_dbfs(x: np.ndarray, rate: int = OUT_RATE) -> float | None:
    """radio_voice's speech loudness: the RMS of the 20 ms blocks 8 dB over the 5th percentile, dBFS."""
    e = _blocks(x, rate // 50)
    if len(e) < 3:
        return None
    db = _db(e)
    act = e[db > np.percentile(db, 5) + 8]
    return float(_db(np.sqrt(np.mean((act if len(act) else e) ** 2))))


def align(live: np.ndarray, clip: np.ndarray, lag0: int, search: int) -> tuple[int, float]:
    """The lag (live index of clip[0]) within search of lag0 that best correlates them, and its correlation."""
    j0 = max(0, search - lag0)                      # (every lag tried keeps live's index >= 0)
    w = min(int(ALIGN_S * OUT_RATE), len(clip) - j0, len(live) - (lag0 + search + j0))
    if w < OUT_RATE // 4:
        return lag0, 0.0
    c = clip[j0:j0 + w]
    seg = live[lag0 - search + j0:lag0 + search + j0 + w]
    n = 1 << int(np.ceil(np.log2(len(seg) + w)))
    xc = np.fft.irfft(np.fft.rfft(seg, n) * np.conj(np.fft.rfft(c, n)), n)[:2 * search + 1]
    cs = np.concatenate(([0.0], np.cumsum(seg.astype(np.float64) ** 2)))
    en = cs[w:w + 2 * search + 1] - cs[:2 * search + 1]
    r = xc / np.sqrt(np.maximum(en * float(np.dot(c, c)), 1e-24))
    k = int(np.argmax(r))
    return lag0 - search + k, float(r[k])


def _psd(x: np.ndarray, n: int = 512) -> np.ndarray:
    if len(x) < n:
        x = np.pad(x, (0, n - len(x)))
    fr = np.lib.stride_tricks.sliding_window_view(x, n)[::n // 2] * np.hanning(n)
    return (np.abs(np.fft.rfft(fr, axis=1)) ** 2).mean(axis=0) + 1e-20


def _lines(mag_db: np.ndarray, f: np.ndarray, lo: float, hi: float,
           over: float = 15.0) -> tuple[list[tuple[int, float]], np.ndarray]:
    """stt.notch_lines' test: (bin, dB over its +/-40 Hz neighbourhood) of each steady line's peak in lo..hi, and
    every bin's dB over its neighbourhood."""
    df = f[1] - f[0]
    w = max(3, int(40.0 / df))
    c = np.concatenate([[0.0], np.cumsum(mag_db)])
    i = np.arange(len(f))
    a, b = np.clip(i - w, 0, len(f)), np.clip(i + w + 1, 0, len(f))
    base = (c[b] - c[a]) / (b - a)
    rel = mag_db - base
    out = []
    for k in np.where((f >= lo) & (f <= hi) & (rel > over))[0]:
        if mag_db[k] >= mag_db[max(0, k - 2):k + 3].max():
            out.append((int(k), float(rel[k])))
    return out, rel


def residual_tones(live: np.ndarray, clip: np.ndarray, top: int = 3) -> list[tuple[float, float]]:
    """Steady lines in live (250-3700 Hz) the clip has 10 dB weaker or not at all: [(Hz, dB over the floor)]."""
    n = min(len(live), len(clip), TONE_MAX)
    if n < OUT_RATE:
        return []
    win = np.hanning(n)
    f = np.fft.rfftfreq(n, 1 / OUT_RATE)
    lv, rl = _lines(_db(np.abs(np.fft.rfft(live[:n] * win))), f, 250.0, 3700.0)
    if not lv:
        return []
    _c, rc = _lines(_db(np.abs(np.fft.rfft(clip[:n] * win))), f, 250.0, 3700.0, over=1e9)
    h = max(1, int(2.0 / (f[1] - f[0])))
    out = [(round(float(f[k]), 1), round(o, 1)) for k, o in lv if o - float(rc[max(0, k - h):k + h + 1].max()) >= 10.0]
    return sorted(out, key=lambda x: -x[1])[:top]


def edge_steps(x: np.ndarray, edges: list[int], half: int = 80) -> tuple[int, int]:
    """(edges whose step is over EDGE_X x the RMS step round it, edges looked at)."""
    d = np.diff(x)
    over = seen = 0
    for e in edges:
        if e - half < 1 or e + half >= len(x):
            continue
        k = e - 1                                   # d[k] = x[e] - x[e - 1]
        around = np.concatenate((d[k - half:k], d[k + 1:k + 1 + half]))
        rms = float(np.sqrt(np.mean(around ** 2)))
        seen += 1
        if rms > 1e-6 and abs(float(d[k])) > EDGE_X * rms:
            over += 1
    return over, seen


def compare(live: np.ndarray, clip: np.ndarray, edges: list[int] | None = None) -> dict:
    """The metrics of two aligned signals at 8 kHz of the same length (edges: live's chunk edges, its indices)."""
    n = min(len(live), len(clip))
    live, clip = np.asarray(live[:n], np.float64), np.asarray(clip[:n], np.float64)
    out: dict = {"s": round(n / OUT_RATE, 2)}
    lv, cl = speech_dbfs(live), speech_dbfs(clip)
    out["level"] = [None if lv is None else round(lv, 1), None if cl is None else round(cl, 1)]
    out["level_d"] = None if lv is None or cl is None else round(lv - cl, 1)
    # gain over time: 50 ms blocks where the clip is speech
    bl, bc = _blocks(live, OUT_RATE // 20), _blocks(clip, OUT_RATE // 20)
    dbc = _db(bc)
    act = np.where(dbc > np.percentile(dbc, 5) + 8)[0] if len(dbc) >= 3 else np.zeros(0, int)
    if len(act) >= 4:
        ratio = _db(bl[act]) - dbc[act]
        first = ratio[act < act[0] + 20]            # (the first 1 s of speech)
        out["gain_std"] = round(float(np.std(ratio)), 2)
        out["gain_range"] = round(float(np.percentile(ratio, 95) - np.percentile(ratio, 5)), 1)
        out["attack"] = round(float(np.median(first) - np.median(ratio)), 1)
    else:
        out["gain_std"] = out["gain_range"] = out["attack"] = None
    # the spectrum
    pl, pc = _psd(live), _psd(clip)
    f = np.fft.rfftfreq(512, 1 / OUT_RATE)
    d = [10 * np.log10(pl[(f >= a) & (f < b)].sum() / pc[(f >= a) & (f < b)].sum()) for a, b, _n in BANDS]
    m = float(np.mean(d))
    out["tilt"] = {name: round(float(x - m), 1) for x, (_a, _b, name) in zip(d, BANDS)}
    sel = (f >= 250) & (f <= 3300)
    ld = 10 * np.log10(pl[sel] / pc[sel])
    ld = np.clip(ld - np.median(ld), -LSD_CLAMP_DB, LSD_CLAMP_DB)
    out["lsd"] = round(float(np.sqrt(np.mean((ld - ld.mean()) ** 2))), 1)
    out["tones"] = residual_tones(live, clip)
    # the chunk edges, and the clip's steps at the same places (the chance rate)
    o, s = edge_steps(live, edges or [])
    out["edges"] = [o, s, edge_steps(clip, edges or [])[0]]
    out["knee"] = [round(float(np.mean(np.abs(live) > KNEE)) * 100, 2), round(float(np.mean(np.abs(clip) > KNEE)) * 100, 2)]
    # the dead air: the clip's quietest 20 ms blocks, both on the same blocks
    el, ec = _blocks(live, OUT_RATE // 50), _blocks(clip, OUT_RATE // 50)
    if len(ec) >= 3:
        dbq = _db(ec)
        gap = dbq <= np.percentile(dbq, 5) + 3
        fl = float(_db(np.sqrt(np.mean(el[gap] ** 2))))
        fc = float(_db(np.sqrt(np.mean(ec[gap] ** 2))))
        out["floor"] = [round(fl, 1), round(fc, 1)]
        out["snr"] = [None if lv is None else round(lv - fl, 1), None if cl is None else round(cl - fc, 1)]
    else:
        out["floor"] = out["snr"] = [None, None]
    return out


def _f(x, fmt: str = ".1f") -> str:
    return "?" if x is None else format(x, fmt)


def line(label: str, sid: str, kind: str, m: dict) -> str:
    """The station log's line for one compared clip (the module's docstring has its format)."""
    tilt = " ".join(f"{k} {_f(v, '+.1f')}" for k, v in m["tilt"].items())
    tones = ", ".join(f"{hz:g} Hz +{o:.0f} dB" for hz, o in m["tones"]) or "none"
    e = m["edges"]
    return (f"live A/B {label} {sid} {kind} {m['clip_s']:.1f} s lag {m['lag_ms']:+.1f} ms r {m['r']:.2f}: "
            f"level {_f(m['level'][0])}/{_f(m['level'][1])} dBFS ({_f(m['level_d'], '+.1f')}); "
            f"gain std {_f(m['gain_std'])} range {_f(m['gain_range'])} attack {_f(m['attack'], '+.1f')} dB; "
            f"tilt {tilt} dB, lsd {_f(m['lsd'])} dB; tones {tones}; edges {e[0]}/{e[1]} (clip {e[2]}); "
            f"knee {m['knee'][0]:.2f}%/{m['knee'][1]:.2f}%; floor {_f(m['floor'][0])}/{_f(m['floor'][1])} dBFS, "
            f"snr {_f(m['snr'][0])}/{_f(m['snr'][1])} dB; cpu {m['cpu_ms']:.0f} ms")


def _med(v) -> float | None:
    v = [x for x in v if x is not None]
    return float(np.median(v)) if v else None


def summary(label: str, ms: list[dict]) -> str:
    """The hourly line for one channel: the medians of its comparisons (the module's docstring has its format)."""
    n = len(ms)
    tilt = " ".join(f"{k} {_f(_med([m['tilt'][k] for m in ms]), '+.1f')}" for _a, _b, k in BANDS)
    toned = [m for m in ms if m["tones"]]
    top = max((t for m in toned for t in m["tones"]), key=lambda t: t[1], default=None)
    floor_d = _med([m["floor"][0] - m["floor"][1] for m in ms if None not in m["floor"]])
    snr_d = _med([m["snr"][0] - m["snr"][1] for m in ms if None not in m["snr"]])
    e = [sum(m["edges"][i] for m in ms) for i in range(3)]
    return (f"live A/B hour {label}: {n} tx, level {_f(_med([m['level_d'] for m in ms]), '+.1f')} dB, "
            f"gain std {_f(_med([m['gain_std'] for m in ms]))} range {_f(_med([m['gain_range'] for m in ms]))} "
            f"attack {_f(_med([m['attack'] for m in ms]), '+.1f')} dB, tilt {tilt} dB, "
            f"lsd {_f(_med([m['lsd'] for m in ms]))} dB, tones in {len(toned)}/{n} tx"
            + (f" ({top[0]:g} Hz +{top[1]:.0f} dB)" if top else "")
            + f", edges {e[0]}/{e[1]} (clip {e[2]}), knee {_f(_med([m['knee'][0] for m in ms]), '.2f')}%/"
            f"{_f(_med([m['knee'][1] for m in ms]), '.2f')}%, floor {_f(floor_d, '+.1f')} dB, snr {_f(snr_d, '+.1f')} dB, "
            f"lag {_f(_med([m['lag_ms'] for m in ms]))} ms r {_f(_med([m['r'] for m in ms]), '.2f')}, "
            f"cpu {_f(_med([m['cpu_ms'] for m in ms]), '.0f')} ms")


# -- the sampler and its worker ------------------------------------------------------------------------------------------

class LiveAB:
    """The A/B of sampled live streams against their clips. begin / add / end: from LiveAudio (or LiveP25) under its lock
    (cheap, never raise); the comparison on a worker thread (or at once with sync, for tests). clip(cid): the clip's
    PCM as stored (int16 or float, 16 kHz), or None."""

    def __init__(self, clip: Callable[[str], np.ndarray | None], log: Callable[[str], None] | None = None,
                 clock: Callable[[], float] = time.monotonic, every_s: float = EVERY_S, cap_s: float = CAP_S,
                 sync: bool = False):
        self.clip, self.log, self.clock = clip, log, clock
        self.every_s, self.cap = every_s, int(cap_s * OUT_RATE)
        self.sync = sync
        self._lock = threading.Lock()
        self._bufs: dict[str, _Buf] = {}
        self._last: dict[str, float] = {}           # label -> when its last sampled stream began
        self._prev: dict[str, float] = {}           # ... the one before (a stream with no clip gives its slot back)
        self._q: queue.Queue = queue.Queue(QUEUE)
        self._thread: threading.Thread | None = None
        self._hour: dict[str, tuple[float, list[dict]]] = {}
        self._win: tuple[float, dict] | None = None   # (since, the counts then): the hour since the first sample in it
        self.n = {"sampled": 0, "compared": 0, "no_clip": 0, "missing": 0, "short": 0, "unaligned": 0, "busy": 0,
                  "errors": 0, "skipped": 0}
        self.cpu_s = 0.0

    # -- the capture's side (under the channel's lock) -----------------------------------------------------------------

    def begin(self, label: str, kind: str, sid: str, codec: str = CODEC) -> bool:
        """A stream the lane admitted: hold its live audio? (one per channel per every_s, HELD at once; a channel is
        its label's log shape: FG1 and FG2 are one)."""
        try:
            now = self.clock()
            slot = shape(label)
            with self._lock:
                for k in [k for k, b in self._bufs.items() if abs(now - b.born) > STALE_S]:
                    del self._bufs[k]
                if self._win is None:
                    self._win = (now, dict(self.n))
                last = self._last.get(slot)
                if last is not None and 0 <= now - last < self.every_s:      # (a clock gone back: a new slot)
                    self.n["skipped"] += 1
                    return False
                if len(self._bufs) >= HELD:
                    self.n["busy"] += 1
                    return False
                self._prev[slot] = last if last is not None else -1e18
                self._last[slot] = now
                self._bufs[sid] = _Buf(sid, label, kind, now, codec=codec)
                self.n["sampled"] += 1
            if not self.sync:
                self._start()                       # (its hourly lines come even if no sampled stream ends in a clip)
            return True
        except Exception:  # noqa: BLE001 - a measurement, never the live lane's problem
            self.n["errors"] += 1
            return False

    def add(self, sid: str, t0: float, data: bytes, codec: str | None = None) -> None:
        """A chunk the lane took (its air time, its bytes in codec: the stream's, "mulaw8k" or "pcm16_8k")."""
        try:
            self._add(sid, t0, data, codec)
        except Exception:  # noqa: BLE001
            self.n["errors"] += 1

    def _add(self, sid: str, t0: float, data: bytes, codec: str | None) -> None:
        b = self._bufs.get(sid)
        if b is None:
            return
        if not b.data and codec:
            b.codec = codec                         # (the chunk's own say, from its first)
        elif codec and codec != b.codec:
            with self._lock:                        # (never mixed in one stream: not measured if it ever is)
                self._bufs.pop(sid, None)
            self.n["errors"] += 1
            return
        w = 2 if b.codec == PCM16 else 1           # bytes per sample
        n = len(data) // w                          # samples
        held = len(b.data) // w
        if b.t0 is None:
            b.t0, b.next_t = t0, t0
        elif b.run_end is None and abs(t0 - b.next_t) > 0.025:
            b.run_end = held                        # the audio jumped (a paging continuation): compared up to here
        room = self.cap - held
        if room <= 0:
            return
        if b.data:
            b.edges.append(held)
        b.data += data[:min(n, room) * w]
        b.next_t = t0 + n / OUT_RATE

    def end(self, sid: str, outcome: str, clips: list[tuple[str, float, float]]) -> None:
        """The stream ended (clips: (id, air start, air end)). With clips: compared (queued); else dropped now."""
        try:
            with self._lock:
                b = self._bufs.pop(sid, None)
                if b is None:
                    return
                if outcome != "clip" or not clips or not b.data:
                    self.n["no_clip"] += 1
                    slot = shape(b.label)
                    if self._last.get(slot) == b.born:             # (its slot back: the next stream may be sampled)
                        self._last[slot] = self._prev.get(slot, -1e18)
                    skip = (b, f"ended {outcome}" if outcome != "clip" else "no clip id" if not clips
                            else "no live audio held")
                else:
                    skip = None
            if skip is not None:
                self._not_compared(*skip)
                return
            job = (b, [max(clips, key=lambda c: c[2] - c[1])])        # (its longest clip: one line per stream)
            if self.sync:
                self._run(job)
                return
            try:
                self._q.put_nowait(job)
            except queue.Full:
                self.n["busy"] += 1
                return
            self._start()
        except Exception:  # noqa: BLE001
            self.n["errors"] += 1

    def held(self) -> tuple[int, int]:
        """(buffers held, their bytes): the capture's and the worker's queue."""
        with self._lock:
            bufs = list(self._bufs.values())
        with self._q.mutex:                         # (the worker takes from it meanwhile)
            q = list(self._q.queue)
        return len(bufs) + len(q), sum(len(b.data) for b in bufs) + sum(len(j[0].data) for j in q)

    def stats(self) -> dict:
        n, b = self.held()
        return {"on": True, **self.n, "held": n, "held_kb": b // 1024, "cpu_ms": round(self.cpu_s * 1000, 1)}

    # -- the worker ------------------------------------------------------------------------------------------------------

    def _start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._loop, name="live-ab", daemon=True)
            self._thread.start()

    def _loop(self) -> None:
        if sys.platform.startswith("linux"):
            try:
                os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)    # (this thread only, on Linux)
            except (OSError, AttributeError):
                pass
        while True:
            try:
                job = self._q.get(timeout=60.0)
            except queue.Empty:
                self._summaries()
                continue
            self._run(job)

    def _run(self, job) -> None:
        b, clips = job
        try:
            a = time.thread_time()
            live = decode(bytes(b.data), b.codec).astype(np.float64)
            stop = b.run_end if b.run_end is not None else len(live)
            edges = [e for e in b.edges if e < stop]
            b.data = bytearray()                    # (the bytes go now: only the decoded copy, until this returns)
            live = live[:stop]
            for cid, start, _end in clips:
                pcm = self.clip(cid)
                if pcm is None or not len(pcm):
                    self.n["missing"] += 1
                    self._not_compared(b, "clip missing (not in memory)")
                    continue
                # only the part of the clip live can overlap (8 kHz indices k0..k1, the search and the FIRs' delay
                # either side), taken 2:1 (the clip is band-limited to 3.7 kHz) before any float copy
                off = start - b.t0
                pad = int((SEARCH_S + DELAY_S) * OUT_RATE) + 1
                k0 = max(0, int(-off * OUT_RATE) - pad)
                k1 = max(k0, int((len(live) / OUT_RATE - off) * OUT_RATE) + pad)
                step = RATE // OUT_RATE
                clip_s = len(pcm) / RATE
                c = np.asarray(pcm[k0 * step:k1 * step:step], np.float64)
                if pcm.dtype == np.int16:
                    c /= 32767.0
                del pcm
                a1 = time.thread_time()
                m = self._measure(live, edges, c, off + k0 / OUT_RATE, clip_s=clip_s)
                if m is None or m.get("short"):
                    self.n["short"] += 1
                    self._not_compared(b, "short" + ("" if m is None else
                                       f" ({m['overlap_s']:.2f} s overlap, live {len(live) / OUT_RATE:.2f} s, "
                                       f"clip {clip_s:.2f} s, r {m['r']:.2f})"))
                    continue
                if m["r"] < MIN_R:
                    self.n["unaligned"] += 1        # (not the same audio as far as it can tell: no median)
                    self._not_compared(b, f"unaligned (r {m['r']:.2f} at lag {m['lag_ms']:+.1f} ms, live "
                                          f"{len(live) / OUT_RATE:.2f} s, clip {clip_s:.2f} s)")
                    continue
                m["cpu_ms"] = (time.thread_time() - a1) * 1000
                self.n["compared"] += 1
                if self.log is not None:
                    self.log(line(b.label, b.sid, b.kind, m))
                self._keep(b.label, m)
            del live
            self.cpu_s += time.thread_time() - a
        except Exception as e:  # noqa: BLE001
            self.n["errors"] += 1
            if self.log is not None and self.n["errors"] in (1, 10, 100):
                self.log(f"live A/B error ({self.n['errors']}): {errkind(e)}")
        self._summaries()

    @staticmethod
    def _measure(live: np.ndarray, edges: list[int], clip: np.ndarray, offset_s: float,
                 clip_s: float | None = None) -> dict | None:
        """The clip (8 kHz) against live from offset_s (the clip's start after live's first sample): aligned, then
        compare() over their overlap. Under MIN_S of overlap: {short, overlap_s, r, lag_ms} only."""
        lag0 = int(round((offset_s + DELAY_S) * OUT_RATE))
        s = int(SEARCH_S * OUT_RATE)
        lag, r = align(live, clip, lag0, s)
        j = max(0, -lag)
        n = min(len(clip) - j, len(live) - (lag + j))
        if n < MIN_S * OUT_RATE:
            return {"short": True, "overlap_s": max(0, n) / OUT_RATE, "r": round(r, 3),
                    "lag_ms": round((lag / OUT_RATE - offset_s) * 1000, 1)}
        i = lag + j
        m = compare(live[i:i + n], clip[j:j + n], [e - i for e in edges if i < e < i + n])
        m.update(lag_ms=round((lag / OUT_RATE - offset_s) * 1000, 1), r=round(r, 3),
                 clip_s=len(clip) / OUT_RATE if clip_s is None else clip_s)
        return m

    def _keep(self, label: str, m: dict) -> None:
        now = self.clock()
        with self._lock:
            since, ms = self._hour.get(label) or (now, [])
            ms.append({k: v for k, v in m.items()})
            self._hour[label] = (since, ms[-500:])

    def _summaries(self, force: bool = False) -> None:
        now = self.clock()
        with self._lock:
            due = [(k, ms) for k, (since, ms) in self._hour.items() if ms and (force or abs(now - since) >= SUMMARY_S)]
            for k, _ms in due:
                del self._hour[k]
            win = None
            if self._win is not None and (force or abs(now - self._win[0]) >= SUMMARY_S):
                win, self._win = self._win, None
        for k, ms in due:
            if self.log is not None:
                self.log(summary(k, ms))
        if win is not None and self.log is not None:
            why = self.hour_counts(win[1], now - win[0])
            if why:
                self.log(why)

    def _not_compared(self, b: _Buf, why: str) -> None:
        """One line for a sampled stream that was not compared (never raises)."""
        try:
            if self.log is not None:
                self.log(f"live A/B {b.label} {b.sid} {b.kind}: not compared: {why}")
        except Exception:  # noqa: BLE001
            pass

    REASONS = (("no_clip", "ended without a clip"), ("missing", "clip missing"), ("short", "short"),
               ("unaligned", "unaligned"), ("busy", "busy"), ("errors", "errors"))

    def hour_counts(self, then: dict, span_s: float) -> str | None:
        """The hour's counts (since its first admitted stream): sampled, compared and each reason a stream was not,
        and the streams not sampled (another of the channel's in its 2 minutes). A warning when streams were sampled
        and none was compared. None: nothing was sampled."""
        d = {k: v - then.get(k, 0) for k, v in self.n.items()}
        if not d["sampled"]:
            return None
        held, _b = self.held()
        why = ", ".join(f"{name} {d[k]}" for k, name in self.REASONS if d[k])
        tail = (f"; not sampled {d['skipped']} (the channel's 2 min slot)" if d["skipped"] else "") \
            + (f"; {held} held" if held else "")
        if d["compared"]:
            return (f"live A/B hour: {d['sampled']} sampled, {d['compared']} compared in {span_s / 60:.0f} min"
                    + (f"; not compared: {why}" if why else "") + tail)
        return (f"live A/B warning: none of {d['sampled']} sampled stream(s) compared in {span_s / 60:.0f} min: "
                + (why or "none ended") + tail)

