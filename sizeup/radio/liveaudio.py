"""Live audio from the key-up (#986): an in-process channel's (FG1 / FG2 traffic, South 2 paging, airband) audio, as
it is read, in 250 ms chunks of 8 kHz audio (16-bit PCM like the clips, or mu-law for a hub without live_pcm16), for the global player's Listen mode only.

The admin's rule (#986, 2026-11-26) first: a channel is streamed only while the hub says someone is listening to it
(sizeup/cloud/livelane.py LiveWant: the hub's `live_want`, a lease) and its Record switch is on (#912). With nothing
wanted this costs one set lookup per frame: no buffer, no filter, no encoding. Live chunks are never the clip: the
recording path (the squelch, App._segment, the clip, STT, the outbox) is untouched, and the hub only relays the chunks.

Where it sits: the live tap's TapSquelch (radio/tap.py) hands each 50 ms frame here after the squelch has seen it,
with the squelch's state and the transmission the frame finished (if any). On the reader thread, so it is cheap
(about 0.2 ms of filter and encoding per 250 ms chunk on a fast PC) and never blocks: the lane takes a chunk into a
bounded queue (drop-oldest) and sends it from its own thread. The reader waits for no outbox and no network: the lane's
lock is held for a few dict operations only, and each channel has a lock of its own, so one channel's work (an encode,
a slow sink) never holds up another's reader.

A stream:

    start     the squelch is keyed (NoiseSquelch.keyed: min_open_s of carrier, so a noise opening never makes one;
              AM: open). Its chunk 0 begins PRE_FRAMES (0.2 s) before the open, the FM pre-roll. A channel that becomes
              wanted while a carrier is up starts at that frame (seq 0, t0 later than start).
    sid       "<label without spaces>-<squelch start ms>": the id the transmission's row will have (App._segment) when
              nothing is cut off its front; end.clips names the real ones either way.
    chunks    {seq, t0, ms, codec, data}: seq from 0, contiguous; t0 the air time of the chunk's first sample (the
              station's wall clock, as the squelch keeps it; the hub judges its skew from boot_id / wall_steps, #795).
              A chunk is shorter than 250 ms only where the audio jumps (a paging continuation) or the carrier ends.
    end       once the squelch is closed for good (a paging channel: its continuation window has passed too) and
              every transmission it made has been handled (App._segment -> settle()):
                  clip     with the clips the transmissions became ({id, offset_s, dur_s}; offset from `start`)
                  dropped  none became a row (noise, under the minimum, static, Record off)
                  lost     the receiver stopped, the want lapsed mid-transmission, or the lane cut it for its cap

A wanted channel's transmission that makes no stream (the hub wants it, the squelch keyed, and still nothing goes up:
the lane refused it, the station's own Record or kind says no, it was folded into a stream the lane or the hub had cut)
is said in the log once per transmission, when it ends: "<label>: live wanted, no stream: <reason> (<detail>)", or,
when a stream did start partway through it, "<label>: live started N s late: <reason>" (at most one line per channel
and reason every MISS_LOG_S, the rest counted into the next). Counted in stats()["missed"] by MISS_WHY's keys only.

One stream per carrier: key-up cuts inside it (radio/fm.py keyups) and a paging continuation (back within continue_s,
the same page or the next page's tones: PageHold) stay in the same stream, each piece a clip of its own in the end.
But a stream refused or cut as a phones' channel's (or refused for the phones: a slow uplink) is offered again once a
console asks for the channel (#1291): a cut one as a new stream (`.2`), from that frame on.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from sizeup.cloud.livelane import NORMAL
from sizeup.logerr import kind as errkind
from sizeup.radio.fm import FRAME, RATE
from sizeup.radio.livenotch import LineMemory, LineNotch

OUT_RATE = 8000
CODEC = "mulaw8k"           # the old hub's (and the default): 8-bit G.711
CODEC_PCM16 = "pcm16_8k"    # the clip's format: 16-bit little-endian PCM, mono, 8 kHz (sent only to a hub with live_pcm16)
CHUNK_FRAMES = 5            # 250 ms
AGAIN_S = 0.25              # a stream refused for a phone's standing is offered again this often (#1291)
PRE_FRAMES = 4              # 0.2 s before the open (the FM pre-roll: the start of a key-up)
HOLD_FRAMES = 20            # opened, not keyed yet: at most this much kept (a squelch keys within min_open_s or closes)
SETTLE_MAX_S = 30.0         # closed, a transmission still not handled this long after: ended "lost"
PREF_TTL_S = 1.0            # a channel's Record switch, looked at again this often (only while it is wanted)
AIRBAND_MIN_S = 0.5         # the AM squelch has no `keyed`: an opening streams only once it has lasted this long
KINDS = {"traffic": "fm", "paging": "paging", "airband": "airband"}    # the channel's kind -> the stream's
NOTCH_RULE = {"airband": "airband", "fm": "fm"}   # a stream's kind -> its steady-tone notch (radio/livenotch.py):
                            # never paging (a page tone, South 2's 990 Hz, is a steady line)
ALIAS_TAPS = 63             # the anti-alias before 2:1 (16 kHz): flat to 3.5 kHz, out by 4.3 (see _alias)
BAND_TAPS = 301             # the voice filter after it (8 kHz): stt.radio_voice's band and de-emphasis (see _band)
LOW_EDGE = (225.0, 300.0)   # its bottom's raised cosine (stt.radio_voice: 200-300 Hz; see _band)
BAND_TOP = (3300.0, 3700.0)  # its top's (stt.BAND_TOP)
TARGET = 10 ** (-16.0 / 20)  # the speech loudness (stt.radio_voice's TARGET_DBFS)
KNEE = 0.6                  # the soft limiter's (stt.radio_voice's)
BLOCK = OUT_RATE // 50      # 20 ms: the level's block (stt.radio_voice's), and how often the gain may move
SPEECH_OVER_DB = 8.0        # speech: blocks this far over the floor (stt.radio_voice's) ...
OUTLIER_DB = 8.0            # ... and not this far over their median (a static burst, a squelch crash: not the voice)
TONAL_BINS = 2              # a tone: a block's power within +/-2 bins (100 Hz, 50 Hz each) of its strongest ...
TONAL_FRAC = 0.95           # ... this much of it ...
STEADY_FRAC, STEADY_DB = 0.6, 1.0   # ... or this much in it and the block before, at the same pitch (+/-1 bin) and
                            # level (+/-1 dB): a noisy weak tone (South 2's 990 Hz) too; a voice glides and swells
DRIFT_AFTER_S = 1.0         # a stream's gain moves only after this much speech (not tones) ...
TONE_RUN = 15               # (a stream with 0.3 s of tone in one run is a page: its drift aims at the pages' offset;
                            # a voice's odd tone-like block is never that long)
DRIFT_DB_S = 1.0            # ... at most this fast ...
DRIFT_DB = 6.0              # ... and this far from its seed
VOICE_AFTER_S = 3.0         # a paging stream with this much speech and no TONE_RUN yet is a voice (a unit keying up, or
                            # joined after the tones): its drift's range moves to the voice-only seed (voice_db) ...
VOICE_SPREAD_DB = 4.0       # ... (a voice: its speech blocks' levels this spread, not steady hiss over the floor) ...
VOICE_DB_S = 2.0            # ... and it comes up to it this fast (a smooth ramp, only while speech is heard)
LATE_TONE_RUN = 2           # a voice's tone this many blocks in a row past the knee (a late page): its peak to ...
LATE_TONE_PEAK = 0.9 * KNEE  # ... this at once (then, a page, down ESCAPE_HOT_DB_S to the pages' range)
ESCAPE_BLOCKS = 25          # a hot gain: of the samples of the last 0.5 s of speech blocks ...
ESCAPE_LEVEL = KNEE         # ... soft-clipped (a clip's speech: 0.1-0.7% of all its samples) ...
ESCAPE_FRAC, ESCAPE_DB_S = 0.03, 12.0     # ... this many: down this fast (and past the drift's range) ...
ESCAPE_HOT, ESCAPE_HOT_DB_S = 0.10, 48.0   # ... this many: this fast. Never up fast
ESCAPE_NOW, ESCAPE_RECENT, ESCAPE_OVER = 10, 3, 2   # ... while 3 of the last 10 speech blocks still have 2 samples over
ESCAPE_PERSIST = 25         # ... and only once it has been hot for 0.5 s of speech in a row (a burst is over by then)
ESCAPE_COOL = 75            # ... its ceiling back up at DRIFT_DB_S after 1.5 s with none
GAIN_DB = (-26.0, 52.0)     # a seed's bounds
SEED = {"fm": (23.0, 0.0), "paging": (15.0, -5.0), "airband": (0.0, 0.0),   # a channel with no clips: (gain, offset) dB
        "p25": (22.0, 0.0)}     # (P25: a talkgroup's, radio/livep25.py; decoded speech is about -38 dBFS)
HIST_N = 16                 # a channel's clips the seed is from (each sort)
HALF_LIFE_S = 8 * 3600.0    # ... each weighed half as much this much older ...
MIN_CLIPS = 3.0             # ... and this much weight needed to leave the kind's SEED (less: pulled toward it)
MAX_AGE_S = 72 * 3600.0     # ... none older
SAVE_S = 60.0               # GainBook's file: written at most this often
LEVEL_LO, LEVEL_BINS = -120.0, 240   # Voice's level histogram: 0.5 dB bins from -120 dBFS
PRE_MAX = TARGET / 2        # a stream's pre-roll (the hiss before the key-up) at most this loud (RMS): 6 dB under speech
PRE_RAMP = OUT_RATE // 200  # ... then into the stream's gain over 5 ms
DELAY = (ALIAS_TAPS // 2) // 2 + BAND_TAPS // 2   # the filters' delay, samples out
DEEMPH_TAU = 750e-6         # FM de-emphasis (stt.DEEMPH_TAU)
MISS_LOG_S = 600.0          # "live wanted, no stream" (LiveAudio._missed): a channel's line per reason at most this often
MISS_WHY = {                # its reasons (the keys of stats()["missed"]: a fixed set) -> the line's words
    "refused": "the lane refused it",
    "lane_off": "the live lane is off",
    "record_off": "Record is off on this station",
    "unknown_kind": "the channel's kind is unknown here",
    "folded": "folded into a stream the lane or the hub cut",
    "late": "it started late",               # (the lane came on mid-transmission: a partial stream, not "no stream")
}


def want_key(kind: str, label: str) -> str:
    """The hub's key for a channel in live_want: "fm:<label>" (traffic and paging), "airband:<label>"."""
    return f"{'airband' if kind == 'airband' else 'fm'}:{label}"


def sid_of(label: str, start: float) -> str:
    """The id App._segment gives a transmission that starts at start (its row, its clip)."""
    return f"{label.replace(' ', '')}-{int(start * 1000)}"


# -- G.711 mu-law -------------------------------------------------------------------------------------------------------

_BIAS, _CLIP = 0x84, 32635


def mulaw_encode(x: np.ndarray) -> bytes:
    """float -1..1 -> G.711 mu-law bytes (bit-exact with the ITU table, via 16-bit PCM)."""
    pcm = np.clip(np.round(np.asarray(x, np.float64) * 32767.0), -32768, 32767).astype(np.int32)
    sign = np.where(pcm < 0, 0x80, 0)
    mag = np.minimum(np.abs(pcm), _CLIP) + _BIAS
    exp = np.clip(np.frexp(mag.astype(np.float64))[1] - 8, 0, 7)          # (bit length - 8)
    mant = (mag >> (exp + 3)) & 0x0F
    return (~(sign | (exp << 4) | mant) & 0xFF).astype(np.uint8).tobytes()


def pcm16_encode(x: np.ndarray) -> bytes:
    """float -1..1 -> 16-bit little-endian PCM bytes (clipped to int16, like the clips)."""
    return np.clip(np.round(np.asarray(x, np.float64) * 32767.0), -32768, 32767).astype("<i2").tobytes()


def pcm16_decode(data: bytes) -> np.ndarray:
    """16-bit little-endian PCM bytes -> float -1..1 (an odd length is refused)."""
    if len(data) % 2:
        raise ValueError("pcm16 data of odd length")
    return (np.frombuffer(data, "<i2").astype(np.float32) / 32768.0)


def encode(x: np.ndarray, codec: str = CODEC) -> bytes:
    """The one encode: the voice's float samples as `codec` ("pcm16_8k", else "mulaw8k")."""
    return pcm16_encode(x) if codec == CODEC_PCM16 else mulaw_encode(x)


def mulaw_decode(data: bytes) -> np.ndarray:
    """G.711 mu-law bytes -> float -1..1."""
    u = ~np.frombuffer(data, np.uint8).astype(np.int32) & 0xFF
    exp, mant = (u >> 4) & 0x07, u & 0x0F
    mag = (((mant << 3) + _BIAS) << exp) - _BIAS
    return (np.where(u & 0x80, -mag, mag) / 32768.0).astype(np.float32)


# -- the voice: what a radio's speaker plays, streamed ------------------------------------------------------------------

def _gain(f: np.ndarray, lo: tuple[float, float], top: tuple[float, float], am: bool = True) -> np.ndarray:
    """stt.radio_voice's gain at f: raised-cosine edges (lo: eased in; top: eased off) and, not am, FM's de-emphasis."""
    g = np.ones_like(f)
    a, b = lo
    g[f < a] = 0.0
    m = (f >= a) & (f < b)
    g[m] = 0.5 - 0.5 * np.cos(np.pi * (f[m] - a) / (b - a))
    a, b = top
    g[f > b] = 0.0
    m = (f > a) & (f <= b)
    g[m] = 0.5 + 0.5 * np.cos(np.pi * (f[m] - a) / (b - a))
    if not am:
        g = g / np.sqrt(1 + (2 * np.pi * f * DEEMPH_TAU) ** 2)
    return g


def _fir(g_of, rate: int, taps: int, beta: float) -> np.ndarray:
    """A linear-phase FIR with gain g_of(f) (frequency sampling, Kaiser window)."""
    n = 8192
    h = np.fft.irfft(g_of(np.fft.rfftfreq(n, 1 / rate)), n)
    return np.roll(h, taps // 2)[:taps] * np.kaiser(taps, beta)


def _alias() -> np.ndarray:
    """16 kHz, before 2:1: flat to 3.5 kHz, eased off 3.7-4.3 kHz. What it leaves at 4.0-4.3 kHz folds onto
    3.7-4.0 kHz, which _band takes out: whatever is over 4 kHz comes out over 40 dB under the voice."""
    return _fir(lambda f: _gain(f, (-1.0, 0.0), (3700.0, 4300.0)), RATE, ALIAS_TAPS, 5.0)


def _band(am: bool) -> np.ndarray:
    """8 kHz, after 2:1: stt.radio_voice's band (BAND_TOP: flat to 3.3 kHz, eased off by 3.7; its bottom) and for
    FM its de-emphasis (the clip's: App._keep_clip de-emphasises FM traffic and paging, airband is deemph=False;
    rtl_fm runs with no de-emphasis of its own, only -E dc, so this is the only one). The clip's FFT zeroes
    everything under 200 Hz; a FIR resolves about rate / taps, so with 301 taps (37 ms: a delay of 19 ms) its edge
    starts at 225 Hz and is over 40 dB down (to 1 kHz, de-emphasis and all) at 200 Hz and over 70 under 180 Hz: the
    CTCSS tones (67-254 Hz) the old 127-tap filter at 16 kHz let through (#1008: 100 Hz only 15 dB down, a buzz under
    the voice). 250 Hz is 4.5 dB under the clip's; from 300 Hz up it is the clip's."""
    return _fir(lambda f: _gain(f, LOW_EDGE, BAND_TOP, am), OUT_RATE, BAND_TAPS, 5.0)


_ALIAS = _alias()
_BAND = {False: _band(False), True: _band(True)}


class Voice:
    """One stream's 16 kHz frames -> 8 kHz voice at the clip's loudness: stt.radio_voice's band and de-emphasis as two
    linear-phase FIRs (the anti-alias at 16 kHz, 2:1, the band at 8 kHz; continuous across chunks: chunk by chunk is
    the whole signal at once), then ONE gain for the stream, as the clip has one for the transmission (#1050: a running
    AGC's attack at a page's key-up and its pumping through the tones played as a compression turning on). An AM
    envelope is taken over its own carrier first, as radio/am.py agc.

    The gain: from the stream's first sample `gain`, the one its channel's clips were given (GainBook; a kind's default
    with no history). It never moves fast: once the stream has had DRIFT_AFTER_S of speech it drifts, only while
    speech is heard, at most DRIFT_DB_S toward what the clip would set for the speech heard so far (radio_voice's
    measure: the RMS of the 20 ms blocks 8 dB over the floor, not OUTLIER_DB over their median, plus the channel's
    `offset_db`, see clip_offset_db), never more than DRIFT_DB from the seed (plain_offset_db instead when no TONE_RUN
    of tone came: a paging channel's voice-only transmission). Tone blocks (a page's tones, a whine, a weak 990 Hz) are
    not speech: they never move it. A paging stream is seeded at the pages' gain, whose clips are set by their tones,
    the voice ~9 dB under TARGET (South 2); once it has had VOICE_AFTER_S of speech with no TONE_RUN (a voice-only
    key-up, or a stream joined after the tones), and its speech's levels spread as a voice's do (not steady hiss), it
    is a voice: its range moves to DRIFT_DB round the voice-only seed (voice_db: the seed less the pages' offset plus
    the voice-only one, when that is higher) and it comes up at VOICE_DB_S (capped at seed + DRIFT_DB, a South 2
    voice-only stream stayed 3-9 dB under its clip). A tone past the knee after that (a late page) is brought under it
    at once, and as a page it goes down at ESCAPE_HOT_DB_S to the pages' range, on the tone blocks themselves. The
    other fast move is down too: once ESCAPE_FRAC of the last 0.5 s of speech has been soft-clipped for ESCAPE_PERSIST
    speech blocks in a row (a hot seed; a static burst is over by then and left to the soft clip) it falls ESCAPE_DB_S,
    past the drift's range; its ceiling comes back up at DRIFT_DB_S after ESCAPE_COOL without clipping. The gain moves
    per 20 ms block of the output, from what came before it, so it is the same
    however the stream is cut into chunks (FM; AM's carrier is followed per chunk, from the first sample after the
    pre-roll). The pre-roll (`lead`, the hiss before the key-up, which the clip does not have) plays no louder than
    PRE_MAX. Peaks over the knee are soft-clipped as the clip's are (a key-up click, a too-loud tone): instant, so
    nothing pumps. Nothing is gated. `lines` (LiveAudio: by the stream's kind, NOTCH_RULE, airband and FM traffic,
    never paging, and only on a channel whose kind was given): the clip's steady-tone notches, streamed
    (radio/livenotch.py: an aircraft's heterodyne as radio/amtones.py detone finds it, FM's whine lines as
    stt.notch_lines does, never an FM line as loud as the voice: an alert tone), on the band's output before the gain,
    so the gain never hears a tone the clip has not got. A paging stream has none: South 2's weak periodic 990 Hz tone
    and a page's tones play as they are.

    About 0.08 ms per 50 ms frame on the dev Mac (numpy's direct convolution); a notch rule costs about as much again."""

    def __init__(self, am: bool = False, gain: float | None = None, offset_db: float | None = None,
                 plain_offset_db: float | None = None, lead: int = 0, lines: str | None = None,
                 memory: LineMemory | None = None):
        self.am, self.h = am, _BAND[am]
        self.notch = LineNotch(lines, memory) if lines else None   # the clip's steady-tone notch, streamed (radio/livenotch.py)
        self.hist: np.ndarray | None = None     # the last ALIAS_TAPS - 1 samples in (16 kHz)
        self.hist8: np.ndarray | None = None    # ... and BAND_TAPS - 1 after 2:1
        self.carrier: float | None = None   # AM: the carrier's level
        kind = "airband" if am else "fm"
        g_db = SEED[kind][0] if gain is None or gain <= 0 else 20 * np.log10(gain)
        self.seed_db = float(min(max(g_db, GAIN_DB[0]), GAIN_DB[1]))
        self.offset_db = SEED[kind][1] if offset_db is None else float(offset_db)
        self.plain_offset_db = self.offset_db if plain_offset_db is None else float(plain_offset_db)
        # the voice-only seed: the gain that puts the voice where the voice-only clips have it (other kinds: the seed)
        self.voice_db = float(min(max(self.seed_db - self.offset_db + self.plain_offset_db, GAIN_DB[0]), GAIN_DB[1]))
        self.voice = False                      # VOICE_AFTER_S of speech and no tones: a voice (its range: voice_db's)
        self._speech_n = 0                      # speech blocks heard
        self.ceiling_db = self.seed_db + DRIFT_DB   # (lowered by an escape: never back up into the clipping)
        if self.notch is not None:                  # FM: a line as loud as the voice is a signal, not whine; judged at
            self.notch.gain = 10 ** (self.seed_db / 20)    # the stream's seed (its clips' gain: the same however cut)
            self.notch.start = lead // (RATE // OUT_RATE) + DELAY if lead > 0 else 0   # (the carrier's first sample)
        self._run = 0                           # tone blocks in a row now
        self.page = False                       # a run of TONE_RUN heard: a page (its offset)
        self._clipped: deque = deque(maxlen=ESCAPE_BLOCKS)   # speech blocks' samples over the knee
        self._recent: deque = deque(maxlen=ESCAPE_NOW)        # ... the last few: clipped (ESCAPE_OVER) or not
        self._hot_run = 0                       # speech blocks in a row with the gain hot
        self._cool = 0                          # blocks since it last was
        self._prev = None                       # the last block's (dB, peak bin, fraction): a tone's steadiness
        self.gain_db = self.seed_db             # the gain at the end of the block now being played
        self._g0 = self._g1 = 10 ** (self.seed_db / 20)   # ... its ramp (linear), from the block before's
        self._part = np.zeros(0)                # the block now being played, so far
        self._n = np.zeros(LEVEL_BINS)          # blocks per level bin (0.5 dB): every block (the floor)
        self._ns = np.zeros(LEVEL_BINS)         # ... not tonal (speech)
        self._e2 = np.zeros(LEVEL_BINS)         # ... their energy
        self._blocks = 0                        # blocks counted
        self._blocks_in = 0                     # ... and all blocks
        self._out = 0                           # samples out so far
        # the pre-roll (lead: its samples in, before the squelch's start): the clip has none (FM: no hiss before the
        # key-up); played no louder than PRE_MAX, into the gain over PRE_RAMP at its end, and not counted as speech
        self._lead = lead // (RATE // OUT_RATE) + DELAY if lead > 0 else 0
        self._lead_in, self._in = max(lead, 0), 0  # (the same, samples in: AM's carrier is the transmission's)

    @property
    def gain(self) -> float:
        """The gain now (linear)."""
        return float(self._g1)

    def band(self, x: np.ndarray) -> np.ndarray:
        """16 kHz in -> 8 kHz voice band out (before the gain). len(x) even (frames are)."""
        if not len(x):
            return np.zeros(0)
        if self.hist is None:
            self.hist = np.full(ALIAS_TAPS - 1, x[0])     # (from the first sample: no step into the filter)
        buf = np.concatenate((self.hist, x))
        self.hist = buf[len(x):]
        y = np.convolve(buf, _ALIAS, mode="valid")[::RATE // OUT_RATE]
        if self.hist8 is None:
            self.hist8 = np.full(BAND_TAPS - 1, y[0])
        buf = np.concatenate((self.hist8, y))
        self.hist8 = buf[len(y):]
        return np.convolve(buf, self.h, mode="valid")

    def gains(self, y: np.ndarray) -> np.ndarray:
        """The gain for each sample of y (the band's output, next in the stream): each 20 ms block ramps from the
        block before's gain to its own, which the blocks before it set (so it is the same however y is cut)."""
        j0 = len(self._part)
        buf = np.concatenate((self._part, y)) if j0 else y
        nb = len(buf) // BLOCK
        if nb:
            blocks = buf[:nb * BLOCK].reshape(nb, BLOCK)
            e, tonal, self._prev = self._levels(blocks)
            peak = np.abs(blocks)
        ramp = np.arange(1, BLOCK + 1) / BLOCK
        out = np.empty((nb + 1) * BLOCK)
        for b in range(nb + 1):
            g = out[b * BLOCK:(b + 1) * BLOCK] = self._g0 + (self._g1 - self._g0) * ramp
            if b < nb:
                over = int(np.count_nonzero(peak[b] * g > ESCAPE_LEVEL))
                self._step(float(e[b]), bool(tonal[b]), over, float(peak[b].max()))
        self._part = buf[nb * BLOCK:].copy()
        g = out[j0:len(buf)]
        p0, self._out = self._out, self._out + len(y)
        if p0 < self._lead:
            m = min(len(y), self._lead - p0)
            cap = PRE_MAX / max(float(np.sqrt(np.mean(y[:m] ** 2))), 1e-9)
            g[:m] = np.minimum(g[:m], cap)
            k = min(PRE_RAMP, len(y) - m)
            if k > 0:
                g[m:m + k] = np.minimum(g[m:m + k], cap + (g[m:m + k] - cap) * np.arange(1, k + 1) / k)
        return g

    def _levels(self, blocks: np.ndarray) -> tuple:
        return block_levels(blocks, self._prev)

    def _step(self, e: float, tonal: bool, over: int = 0, peak: float = 0.0) -> None:
        """One 20 ms block heard (over: its samples over ESCAPE_LEVEL; peak: its largest, before the gain): counted,
        and the next block's gain (a step of at most DRIFT_DB_S per second up or down, a voice's VOICE_DB_S up; down
        ESCAPE_DB_S while speech is being soft-clipped)."""
        self._g0 = self._g1
        self._blocks_in += 1
        if self._blocks_in * BLOCK <= self._lead:
            return                                              # (the pre-roll: not the transmission's)
        i = min(max(int((20 * np.log10(e + 1e-12) - LEVEL_LO) * 2), 0), LEVEL_BINS - 1)
        self._n[i] += 1
        self._blocks += 1
        self._run = self._run + 1 if tonal else 0
        self.page = self.page or self._run >= TONE_RUN
        if not tonal:
            self._ns[i] += 1
            self._e2[i] += e * e
        if self.voice and self.page:
            self.voice = False                  # tones after all (a late page): the pages' range again
        if self.voice and tonal and self._run >= LATE_TONE_RUN and over >= ESCAPE_OVER and peak > 0:
            # a tone at the voice-only gain past the knee (a late page's, before it is TONE_RUN long): under the knee
            # over the next block, as the soft limiter would, on the tone itself (a tone's onset; never the voice's)
            self.gain_db = max(min(self.gain_db, 20 * np.log10(LATE_TONE_PEAK / peak)), GAIN_DB[0])
            self.ceiling_db = min(self.ceiling_db, self.gain_db)
            self._g1 = 10 ** (self.gain_db / 20)
            self._cool = 0
            return
        if self.gain_db > self._top() + 1e-9:
            self._fall(ESCAPE_HOT_DB_S, self._top())             # (a late page: down to the pages' range)
            return
        floor = int(np.searchsorted(np.cumsum(self._n), 0.05 * self._blocks))
        a = floor + int(SPEECH_OVER_DB * 2) + 1                  # (the bins over the floor + 8 dB)
        speech = not tonal and i >= a
        step = DRIFT_DB_S * BLOCK / OUT_RATE
        if speech:
            # a hot gain: soft-clipping in the last 0.5 s of speech, still now, and for ESCAPE_PERSIST speech blocks in
            # a row (a static burst, a mobile picket-fencing: over before that; the soft clip takes them)
            self._clipped.append(over)
            self._recent.append(over >= ESCAPE_OVER)
            hot = sum(self._clipped) / (ESCAPE_BLOCKS * BLOCK)
            now = hot >= ESCAPE_FRAC and sum(self._recent) >= ESCAPE_RECENT
            self._hot_run = self._hot_run + 1 if now else 0
            if now:
                self._cool = 0
            if self._hot_run >= ESCAPE_PERSIST:
                rate = ESCAPE_HOT_DB_S if hot >= ESCAPE_HOT else ESCAPE_DB_S
                self.gain_db = max(self.gain_db - rate * BLOCK / OUT_RATE, GAIN_DB[0])
                self.ceiling_db = min(self.ceiling_db, self.gain_db)
                self._g1 = 10 ** (self.gain_db / 20)
                return
        if not self._hot_run:
            self._cool += 1                                     # (no clipping this long: the ceiling comes back up)
            if self._cool >= ESCAPE_COOL and self.ceiling_db < self._top():
                self.ceiling_db = min(self.ceiling_db + step, self._top())
        if speech:
            self._speech_n += 1
            if (not self.page and not self.voice and self._speech_n >= VOICE_AFTER_S * 50
                    and self.voice_db > self.seed_db + 0.1 and self._spread(a) >= VOICE_SPREAD_DB):
                self.voice = True                               # (no tones: a voice; its range moves, never the gain)
                if self.ceiling_db >= self.seed_db + DRIFT_DB - 1e-9:
                    self.ceiling_db = self._top()               # (never escaped: no clipping to keep under)
        ns = self._ns[a:]
        n = ns.sum()
        if not speech or n < DRIFT_AFTER_S * 50:
            return                                              # (it moves only while speech is heard)
        top = int(np.searchsorted(np.cumsum(ns), n / 2)) + int(OUTLIER_DB * 2) + 1    # (over the median + 8 dB: a
        n = ns[:top].sum()                                                       # burst, not the voice)
        off = self.offset_db if self.page else self.plain_offset_db
        want = 20 * np.log10(TARGET / np.sqrt(self._e2[a:a + top].sum() / n)) + off
        want = min(max(want, self._top() - 2 * DRIFT_DB), self._top(), self.ceiling_db)
        up = VOICE_DB_S * BLOCK / OUT_RATE if self.voice else step
        self.gain_db += min(max(want - self.gain_db, -step), up)
        self._g1 = 10 ** (self.gain_db / 20)

    def _spread(self, a: int) -> float:
        """The speech blocks' levels (bins from a): their interquartile range, dB (a voice's syllables: 6 dB or more;
        steady hiss holding the squelch, louder than the floor it started on: 1 dB or so)."""
        c = np.cumsum(self._ns[a:])
        if not len(c) or c[-1] <= 0:
            return 0.0
        q1, q3 = np.searchsorted(c, (0.25 * c[-1], 0.75 * c[-1]))
        return float(q3 - q1) / 2

    def _top(self) -> float:
        """The drift's top: DRIFT_DB over the seed (a voice: over the voice-only seed)."""
        return (self.voice_db if self.voice else self.seed_db) + DRIFT_DB

    def _fall(self, rate_db_s: float, floor_db: float) -> None:
        """Down at rate_db_s, to floor_db at most, the ceiling with it."""
        self.gain_db = max(self.gain_db - rate_db_s * BLOCK / OUT_RATE, floor_db, GAIN_DB[0])
        self.ceiling_db = min(self.ceiling_db, max(self.gain_db, floor_db))
        self._g1 = 10 ** (self.gain_db / 20)

    def _over_carrier(self, x: np.ndarray) -> np.ndarray:
        """AM: the envelope over its carrier, followed per piece (0.7 / 0.3), ramped across it (no step at a chunk's
        edge: a fading carrier clicked). The carrier is the transmission's: followed from the first samples after the
        pre-roll (which has none: seeded from it, the start played several dB hot), the pre-roll over that too."""
        k = max(0, min(len(x), self._lead_in - self._in))
        self._in += len(x)
        if k:
            pre, x = x[:k], x[k:]
            cp = float(np.mean(x)) if len(x) else max(float(np.mean(pre)), 1e-4)    # (held under PRE_MAX anyway)
            pre = (pre - cp) / max(abs(cp), 1e-4)
            self.carrier = None                         # (the carrier: from the first sample after the pre-roll)
            if not len(x):
                return pre
        lvl = float(np.mean(x))
        c0 = self.carrier
        self.carrier = lvl if c0 is None else 0.7 * c0 + 0.3 * lvl
        c = np.linspace(self.carrier if c0 is None else c0, self.carrier, len(x))
        x = (x - c) / np.maximum(np.abs(c), 1e-4)
        return np.concatenate((pre, x)) if k else x

    def __call__(self, x: np.ndarray) -> np.ndarray:
        x = np.asarray(x, np.float64)
        if self.am and len(x):
            x = self._over_carrier(x)
        y = self.band(x)
        if not len(y):
            return y
        if self.notch is not None:
            y = self.notch(y)
        z = y * self.gains(y)
        return soft_clip(z)


def soft_clip(z: np.ndarray, knee: float = KNEE) -> np.ndarray:
    """stt.radio_voice's limiter: over the knee a peak is eased toward 1 (tanh), never the gain turned down."""
    a = np.abs(z)
    over = a > knee
    z[over] = np.sign(z[over]) * (knee + (1 - knee) * np.tanh((a[over] - knee) / (1 - knee)))
    return z


def block_levels(blocks: np.ndarray, prev: tuple | None = None) -> tuple[np.ndarray, np.ndarray, tuple]:
    """Per 20 ms block (rows, at 8 kHz): its RMS, and whether it is a tone (a page's tones, a whine, South 2's weak
    990 Hz; a voice's harmonics spread wider and its pitch and level move): TONAL_FRAC of its power within
    +/-TONAL_BINS bins of its strongest, or STEADY_FRAC in it and in the block before at the same pitch and level.
    prev: the block before the first's (dB, bin, fraction), returned for the next call."""
    e = np.sqrt((blocks ** 2).mean(axis=1))
    p = np.abs(np.fft.rfft(blocks * _HANN, axis=1)) ** 2
    k = np.argmax(p, axis=1)
    cs = np.concatenate((np.zeros((len(p), 1)), np.cumsum(p, axis=1)), axis=1)
    r = np.arange(len(p))
    hi = np.minimum(k + TONAL_BINS + 1, p.shape[1])
    lo = np.maximum(k - TONAL_BINS, 0)
    frac = (cs[r, hi] - cs[r, lo]) / (cs[:, -1] + 1e-30)
    db = 20 * np.log10(e + 1e-12)
    pd, pk, pf = prev if prev is not None else (np.nan, -9, 0.0)
    db0, k0, f0 = np.concatenate(([pd], db[:-1])), np.concatenate(([pk], k[:-1])), np.concatenate(([pf], frac[:-1]))
    steady = (frac > STEADY_FRAC) & (f0 > STEADY_FRAC) & (np.abs(k - k0) <= 1) & (np.abs(db - db0) < STEADY_DB)
    tonal = (frac > TONAL_FRAC) | steady
    return e, tonal, (float(db[-1]), int(k[-1]), float(frac[-1]))


def speech_level(blocks: np.ndarray) -> float | None:
    """radio_voice's speech level (the RMS of the blocks 8 dB over the floor, the 5th percentile) over the blocks that
    are not a steady tone; None with under DRIFT_AFTER_S / 2 of them (no voice to go by)."""
    if len(blocks) < 3:
        return None
    e, tonal, _ = block_levels(blocks)
    db = 20 * np.log10(e + 1e-12)
    act = (db > np.percentile(db, 5) + SPEECH_OVER_DB) & ~tonal
    if act.sum() < DRIFT_AFTER_S * 25:
        return None
    act &= db <= np.median(db[act]) + OUTLIER_DB                       # (a burst is not the voice)
    return float(np.sqrt(np.mean(e[act] ** 2)))


def clip_offset_db(clip: np.ndarray, rate: int = RATE) -> float | None:
    """A clip (stt.radio_voice's output) -> its voice's level by Voice's measure (tones left out), over TARGET: the
    offset Voice drifts to (a page's clip is set by its tones and voice alike, so its voice sits under TARGET). None
    without voice in it."""
    z = np.asarray(clip, np.float64)[::max(1, rate // OUT_RATE)]
    n = len(z) // BLOCK
    lv = speech_level(z[:n * BLOCK].reshape(n, BLOCK)) if n else None
    return None if not lv else float(20 * np.log10(lv / TARGET))


class GainBook:
    """Each channel's gain, from its clips (#1050): the live domain's gain each clip was given (stt.radio_voice's,
    App: x the AM carrier its input was scaled by) and its offset (clip_offset_db), the last HIST_N clips of each
    sort. A paging channel keeps its pages with tones apart from its voice-only transmissions (a unit keying up on
    it): a page's clip is set by its tones and voice together, 7 dB or so under a voice-only one, so a new stream (it
    can't know at its key-up whether tones follow) starts at the pages' gain, the safe, quieter one; Voice drifts
    toward the voice-only offset only when no tones came (plain_offset).

    A seed is ONE clip's gain and offset (the median clip by gain, weighted by age: halved every HALF_LIFE_S), pulled
    toward the kind's SEED until MIN_CLIPS clips' worth of weight is behind it: one new clip, or a few old ones, never
    set it alone. Kept in `path` (JSON) when given, written at most every SAVE_S."""

    def __init__(self, path=None, clock: Callable[[], float] = time.time):
        self.path, self.clock = path, clock
        self._lock = threading.Lock()
        self._save_lock = threading.Lock()
        self._h: dict[str, dict[str, list]] = {}       # key (label, "#voice" after it) -> clip id -> [time, gain, offset]
        self._saved = 0.0
        self._dirty = False
        if path is not None:
            try:
                with open(path) as f:
                    got = json.load(f)
                h = {str(k): {str(c): [float(e[0]), float(e[1]), float(e[2])] for c, e in v.items()}
                     for k, v in got.items() if isinstance(v, dict)}
                # (a clip whose numbers are none would leave its channel without live audio until it is forgotten)
                self._h = {k: {c: e for c, e in v.items() if np.isfinite(e).all()} for k, v in h.items()}
            except Exception:  # noqa: BLE001 - none yet or unreadable: the defaults
                self._h = {}

    @staticmethod
    def key(label: str, voice_only: bool = False) -> str:
        return f"{label}#voice" if voice_only else label

    def add(self, label: str, cid: str, gain_db: float, offset_db: float, voice_only: bool = False) -> None:
        now = self.clock()
        with self._lock:
            h = self._h.setdefault(self.key(label, voice_only), {})
            h.pop(cid, None)                            # (a page's clip grows: its latest)
            h[cid] = [now, float(gain_db), float(offset_db)]
            while len(h) > HIST_N:
                del h[next(iter(h))]
            for k in [k for k, v in self._h.items() if all(now - e[0] > MAX_AGE_S for e in v.values())]:
                del self._h[k]
            self._dirty = True
            save = self.path is not None and now - self._saved >= SAVE_S
            if save:
                self._saved, self._dirty = now, False
                snap = {k: dict(v) for k, v in self._h.items()}
        if save:
            self._save(snap)

    def flush(self) -> None:
        with self._lock:
            if self.path is None or not self._dirty:
                return
            self._saved, self._dirty = self.clock(), False
            snap = {k: dict(v) for k, v in self._h.items()}
        self._save(snap)

    def _save(self, snap: dict) -> None:
        """Written to a temp file of its own beside it, then moved over it: one at a time, never a half-written one."""
        with self._save_lock:
            tmp = None
            try:
                fd, tmp = tempfile.mkstemp(prefix=".live_gains.", dir=os.path.dirname(os.path.abspath(self.path)))
                with os.fdopen(fd, "w") as f:
                    json.dump(snap, f)
                os.replace(tmp, self.path)
                tmp = None
            except OSError:
                pass
            finally:
                if tmp is not None:
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass

    def _one(self, key: str, default: tuple[float, float], now: float) -> tuple[float, float]:
        with self._lock:
            got = [e for e in self._h.get(key, {}).values() if now - e[0] <= MAX_AGE_S]
        if not got:
            return default
        got.sort(key=lambda e: e[1])
        w = np.array([0.5 ** (max(now - e[0], 0.0) / HALF_LIFE_S) for e in got])
        c = np.cumsum(w)
        _t, g, o = got[int(np.searchsorted(c, c[-1] / 2))]        # (the median clip: its gain and its offset)
        a = min(float(c[-1]) / MIN_CLIPS, 1.0)
        return default[0] + a * (g - default[0]), default[1] + a * (o - default[1])

    def seed(self, label: str, kind: str) -> tuple[float, float, float]:
        """(gain, offset dB, plain offset dB) for a new stream on this channel: plain_offset, the drift's when the
        stream has no tones (a paging channel's voice-only transmissions; other kinds: the offset)."""
        now = self.clock()
        g, o = self._one(label, SEED.get(kind, SEED["fm"]), now)
        plain = self._one(self.key(label, True), (0.0, 0.0), now)[1] if kind == "paging" else o
        return 10 ** (g / 20), o, plain

    def mean(self, label: str, kind: str, spread: float) -> tuple[float, float, float]:
        """(gain, offset dB, how far apart its clips' gains are: their standard deviation, dB) for a stream that corrects
        itself early (P25: a talkgroup's talkers come at levels of their own, so the median clip is one talker's): the
        clips' means, weighed and pulled toward SEED as _one's. spread: that of a channel with no clips, worth MIN_CLIPS."""
        now = self.clock()
        with self._lock:
            got = [e for e in self._h.get(label, {}).values() if now - e[0] <= MAX_AGE_S]
        w = np.array([0.5 ** (max(now - e[0], 0.0) / HALF_LIFE_S) for e in got] + [0.0])
        g, o = (np.array([e[i] for e in got] + [d]) for i, d in ((1, SEED[kind][0]), (2, SEED[kind][1])))
        w[-1] = max(MIN_CLIPS - w.sum(), 0.0)
        g0, o0 = float((w * g).sum() / w.sum()), float((w * o).sum() / w.sum())
        var = ((w[:-1] * (g[:-1] - g0) ** 2).sum() + MIN_CLIPS * spread ** 2) / (w[:-1].sum() + MIN_CLIPS)
        return 10 ** (g0 / 20), o0, float(np.sqrt(var))


_HANN = np.hanning(BLOCK)


# -- the streams ---------------------------------------------------------------------------------------------------------

@dataclass
class _Stream:
    sid: str
    label: str
    kind: str                       # fm | paging | airband
    start: float                    # the squelch's start (air time, epoch s)
    voice: Voice
    frames: list = field(default_factory=list)      # waiting for a whole chunk (and, before keyed, all of it)
    t0: float = 0.0                 # air time of frames[0]
    seq: int = 0
    started: bool = False           # announced to the lane (keyed and admitted)
    refused: bool = False           # the lane would not take it (its cap, paused, cut): nothing more is encoded
    closed: bool = False            # the squelch closed (a paging channel may still bring it back: holding)
    final: bool = False             # ... for good
    closed_at: float = 0.0
    waiting: set = field(default_factory=set)       # id() of its transmissions not handled yet
    clips: dict = field(default_factory=dict)       # clip id -> [start, end]
    ended: bool = False
    codec: str = CODEC              # fixed at the stream's start (a hub's caps changing never mixes codecs in one stream)
    ab: bool = False                # sampled for the live-vs-clip A/B (radio/liveab.py): its chunks held till its end
    why: str = ""                   # refused: the lane's reason (LiveLane.last_refusal), for the "no stream" line
    phones: bool = False            # (#1291) its key was wanted by phones alone when the lane last took or refused it
    again: bool = False             # refused or cut as a phone's, or for the phones: a console's want offers it again
    tried: float = 0.0              # ... when last refused


@dataclass
class _Chan:
    pre: deque = field(default_factory=lambda: deque(maxlen=PRE_FRAMES))
    stream: _Stream | None = None
    was_open: bool = False
    sids: dict = field(default_factory=dict)        # sid -> times used (a stream ended and wanted again on one carrier)


def mark_clip(seg, cid: str, start: float, end: float) -> None:
    """App: this transmission became the clip cid (start..end, air time). Nothing unless it was streamed."""
    if getattr(seg, "live_sid", None):
        clips = getattr(seg, "live_clips", None)
        if clips is None:
            clips = seg.live_clips = []
        clips.append((cid, float(start), float(end)))


class LiveAudio:
    """The capture side of the live lane: frame() from each receiver's reader (via the live tap), settle() from its
    channel's segment worker. sink: the lane (admit / chunk / end; None: no hub link, nothing is streamed); wanted:
    key -> the hub wants it now (LiveWant.wants)."""

    def __init__(self, kind: Callable[[str], str], record: Callable[[str], bool],
                 clock: Callable[[], float] = time.time, log: Callable[[str], None] | None = None, gains_path=None,
                 kind_set: Callable[[str], bool] | None = None):
        self.kind, self.record, self.clock, self.log = kind, record, clock, log
        # the channel's kind was given (App: in the config; None: `kind` is): only then its streams get a tone notch
        self.kind_set = kind_set
        self.memories: dict[str, LineMemory] = {}       # each channel's confirmed lines (radio/livenotch.py, #1143)
        self.gains = GainBook(gains_path, clock)    # each channel's gain, from its clips (learn): a stream starts at it
        self.sink = None
        self.wanted: Callable[[str], bool] | None = None
        self.codec: Callable[[], str] = lambda: CODEC     # the station: pcm16_8k once the hub has live_pcm16
        self.ab = None              # radio/liveab.py LiveAB: live vs clip, measured on a sample (None: off)
        self._ch: dict[str, _Chan] = {}
        self._by_sid: dict[str, _Stream] = {}
        self._pref: dict[str, tuple[float, bool]] = {}
        self._locks: dict[str, threading.Lock] = {}     # one per channel: its frames, its stream, its end
        self._locks_lock = threading.Lock()
        self._errors = 0
        self.missed: dict[str, int] = {}                # "live wanted, no stream", by MISS_WHY key (stats)
        self._miss_at: dict[str, float] = {}            # label -> the squelch start of the last transmission noted
        self._pend: dict[str, tuple] = {}               # label -> (start, key, detail): said when the carrier ends
        self._miss_log: dict[tuple[str, str], list] = {}    # (label, key) -> [last line at, not said since]
        self.chunks = 0             # encoded
        self.encode_s = 0.0         # ... the time it took (the reader thread's)

    def _codec(self) -> str:
        try:
            return CODEC_PCM16 if self.codec() == CODEC_PCM16 else CODEC
        except Exception:  # noqa: BLE001 - never breaks the reader
            return CODEC

    def _lock_of(self, label: str) -> threading.Lock:
        lk = self._locks.get(label)
        if lk is None:
            with self._locks_lock:
                lk = self._locks.setdefault(label, threading.Lock())
        return lk

    # -- what may be streamed ----------------------------------------------------------------------------------------

    def _kind(self, label: str) -> str:
        return KINDS.get(self.kind(label), "")

    def _notch_rule(self, label: str, kind: str) -> str | None:
        """The stream's tone notch (radio/livenotch.py): by its kind (NOTCH_RULE: never paging), and only on a channel
        whose kind was given (a channel left to the default "traffic" may be anything: nothing is cut)."""
        try:
            given = self.kind_set is None or bool(self.kind_set(label))
        except Exception:  # noqa: BLE001 - unknown: no notch
            given = False
        return NOTCH_RULE.get(kind) if given else None

    def wants(self, label: str) -> bool:
        """Stream this channel now: a hub link that takes it, the hub wants it, and its Record switch is on."""
        return not self._why_not(label)[0]

    def _why_not(self, label: str) -> tuple[str, str]:
        """("", "") when wants(label); else (why, detail): "no_link", "not_wanted" (the hub doesn't ask: no line), or a
        MISS_WHY key of this station's own while the hub does ask (_missed says those)."""
        w, s = self.wanted, self.sink
        if w is None or s is None:
            return "no_link", ""
        kind = self._kind(label)
        if not w(want_key(kind or "fm", label)):
            return "not_wanted", ""
        if not kind:
            return "unknown_kind", repr(self.kind(label))
        if not s.on():
            return "lane_off", self._lane_why(s)
        now = self.clock()
        p = self._pref.get(label)
        if p is None or abs(now - p[0]) > PREF_TTL_S:
            try:
                rec = bool(self.record(label))
            except Exception:  # noqa: BLE001 - unknown: not streamed
                rec = False
            p = self._pref[label] = (now, rec)
        return ("", "") if p[1] else ("record_off", "")

    @staticmethod
    def _lane_why(s) -> str:
        try:
            got = getattr(s, "why_off", None)
            return str(got() if callable(got) else "") or "?"
        except Exception:  # noqa: BLE001
            return "?"

    def _missed(self, label: str, start: float, key: str, detail: str = "") -> None:
        """A transmission the hub wanted made no stream (start: its squelch start; key: MISS_WHY's): noted once for it,
        said when its carrier ends (_flush_miss), unless a stream starts in it first (_late)."""
        try:
            if self._miss_at.get(label) == start or key not in MISS_WHY:
                return                                      # (this transmission: noted already)
            self._flush_miss(label)                         # (one before it, never said yet)
            self._miss_at[label] = start
            self._pend[label] = (start, key, detail)
        except Exception:  # noqa: BLE001 - a log line never stops the reader
            pass

    def _late(self, label: str, start: float, at: float) -> None:
        """A stream started at air time `at` in a transmission noted as missed: it started late, it wasn't missed."""
        p = self._pend.get(label)
        if p is not None and p[0] == start:
            del self._pend[label]
            self._say(label, "late", f"live started {max(0.0, at - start):.1f} s late: {MISS_WHY[p[1]]}"
                      + (f" ({d})" if (d := self._detail(p[2])) else ""))

    def _flush_miss(self, label: str) -> None:
        p = self._pend.pop(label, None)
        if p is not None:
            _start, key, detail = p
            detail = self._detail(detail)
            self._say(label, key, f"live wanted, no stream: {MISS_WHY[key]}" + (f" ({detail})" if detail else ""))

    def _detail(self, d) -> str:
        """A miss's detail; the lane's refusal (LiveLane.last_refused) as it tells it now (#1494)."""
        if not isinstance(d, tuple):
            return d
        try:
            return self.sink.refusal_text(d)
        except Exception:  # noqa: BLE001 - (no lane any more)
            return str(d[0])

    def _say(self, label: str, key: str, text: str) -> None:
        """Counted under key; one line per channel and key every MISS_LOG_S, the rest counted into the next."""
        try:
            self.missed[key] = self.missed.get(key, 0) + 1
            now = self.clock()
            k = (label, key)
            m = self._miss_log.get(k)
            if m is not None and now - m[0] < MISS_LOG_S:
                m[1] += 1
                return
            more = m[1] if m is not None else 0
            self._miss_log[k] = [now, 0]
            if self.log is not None:
                self.log(f"{label}: {text}" + (f" (+{more} more since the last line)" if more else ""))
        except Exception:  # noqa: BLE001 - a log line never stops the reader
            pass

    def _carrier_up(self, sq, kind: str = "") -> bool:
        """The squelch has a transmission now, not a noise opening: FM keyed (min_open_s of carrier); AM open with
        AIRBAND_MIN_S of its carrier (as a stream would start: _frame)."""
        try:
            if not sq.open or not bool(getattr(sq, "keyed", True)):
                return False
            if kind != "airband":
                return True
            lv = getattr(sq, "_levels", None)
            held = len(lv) * FRAME / RATE if lv is not None else self.clock() - float(getattr(sq, "_start", 0.0))
            return held >= AIRBAND_MIN_S
        except Exception:  # noqa: BLE001
            return False

    # -- the reader's side ---------------------------------------------------------------------------------------------

    def frame(self, label: str, frame: np.ndarray, sq, seg=None) -> None:
        """One frame after squelch.feed(frame) (seg: the transmission that feed finished). Never raises."""
        if self._pend and label in self._pend and not sq.open:
            self._flush_miss(label)                     # (its carrier ended: the missed transmission is said now)
        c = self._ch.get(label)
        if c is None or (c.stream is None and not c.pre):
            why, detail = self._why_not(label)
            if why:
                if c is not None:
                    c.was_open = bool(sq.open)
                if why in MISS_WHY and self._carrier_up(sq, self._kind(label)):
                    self._missed(label, float(getattr(sq, "_start", 0.0)), why, detail)   # (the hub asks: never silent)
                return                                  # (the idle path: nothing kept, nothing encoded)
        try:
            with self._lock_of(label):
                self._frame(label, frame, sq, seg)
        except Exception as e:  # noqa: BLE001 - the live lane never stops the receiver
            self._failed(e)

    def stopped(self, label: str, seg=None) -> None:
        """The receiver's audio stopped (TapSquelch.flush; seg: what the squelch held, delivered now). Never raises."""
        try:
            with self._lock_of(label):
                c = self._ch.get(label)
                if c is None:
                    return
                c.pre.clear()
                c.was_open = False
                st = c.stream
                if st is not None:
                    if seg is not None and st.started:
                        seg.live_sid = st.sid
                    self._end(c, st, "lost")
            self._flush_miss(label)
        except Exception as e:  # noqa: BLE001
            self._failed(e)

    def _failed(self, e: Exception) -> None:
        self._errors += 1
        if self.log is not None and self._errors in (1, 10, 100):
            self.log(f"live audio error ({self._errors}): {errkind(e)}")

    def _frame(self, label: str, frame: np.ndarray, sq, seg) -> None:
        c = self._ch.setdefault(label, _Chan())
        why, detail = self._why_not(label)
        want = not why
        st = c.stream
        is_open = bool(sq.open)
        if st is not None and st.refused and st.again and is_open and want and self._console_now(st):
            if st.started:                              # (cut: the hub takes no more under that sid)
                self._end(c, st, "lost")
                st, c.was_open = None, True             # (joined mid-transmission: from this frame)
            else:
                st.refused = False
        if st is not None and seg is not None and st.started and not st.refused and not st.ended:
            seg.live_sid = st.sid                       # a transmission this carrier made: its end waits for it
            st.waiting.add(id(seg))
        if st is not None and not want and not st.ended:
            rec = self._pref.get(label, (0, True))[1]
            self._end(c, st, "dropped" if not rec and st.started else "lost")
            st = None
        if not want:
            c.pre.clear()
            c.was_open = is_open
            if why in MISS_WHY and self._carrier_up(sq, self._kind(label)):
                self._missed(label, float(getattr(sq, "_start", 0.0)), why, detail)   # (the hub asks: never silent)
            if st is not None:
                self._settled(c, st)
            return
        dt = FRAME / RATE
        if is_open:
            frames = getattr(sq, "_frames", None) or [frame]
            t = float(getattr(sq, "_start", 0.0)) + (len(frames) - 1) * dt   # this frame's air time
            if st is None or st.ended:
                start = float(getattr(sq, "_start", t))
                sid = sid_of(label, start)
                k = c.sids.get(sid, 0)
                c.sids = {s: n for s, n in c.sids.items() if s == sid}
                c.sids[sid] = k + 1
                kind = self._kind(label)
                lead = list(c.pre) if not c.was_open else []        # (joined mid-transmission: from this frame)
                rule = self._notch_rule(label, kind)
                memory = self.memories.setdefault(label, LineMemory(self.clock)) if rule else None
                st = c.stream = _Stream(sid if not k else f"{sid}.{k + 1}", label, kind, start,
                                        Voice(kind == "airband", *self.gains.seed(label, kind), lead=len(lead) * FRAME,
                                              lines=rule, memory=memory))
                st.codec = self._codec()
                st.frames, st.t0 = lead, t - len(lead) * dt
                c.pre.clear()
            elif st.closed:
                st.closed = False                       # back within the continuation window: the same stream
            if st.refused:
                if st.started and self._carrier_up(sq) and float(getattr(sq, "_start", st.start)) != st.start:
                    self._missed(label, float(getattr(sq, "_start", 0.0)), "folded", st.sid)
                c.was_open = True
                return
            if st.frames and abs(st.t0 + len(st.frames) * dt - t) > dt / 2:
                self._chunk(st)                         # the audio jumped (a continuation): a shorter chunk first
            if not st.frames:
                st.t0 = t
            st.frames.append(frame)
            if not st.started:
                ok = bool(getattr(sq, "keyed", True))
                if st.kind == "airband":
                    lv = getattr(sq, "_levels", None)           # (the carrier's own frames: not the pre-roll, not the hang)
                    carrier = len(lv) * dt if lv is not None else t - st.start
                    ok = ok and carrier >= AIRBAND_MIN_S        # (an AM opening is "keyed" only once the carrier lasted)
                if not ok:
                    if len(st.frames) > HOLD_FRAMES:
                        del st.frames[0]
                        st.t0 += dt
                    c.was_open = True
                    return
                self._announce(st)
                if st.refused:
                    self._missed(label, st.start, "refused", getattr(self.sink, "last_refused", None) or st.why or "?")
                    c.was_open = True
                    return
                if self._pend:
                    self._late(label, st.start, t)      # (noted missed earlier in this transmission: it started late)
                self._miss_at[label] = st.start         # (streamed: never "no stream" for it, whatever comes after)
            while len(st.frames) >= CHUNK_FRAMES and not st.refused:
                self._chunk(st, CHUNK_FRAMES)
            c.was_open = True
            return
        c.pre.append(frame)
        c.was_open = False
        if st is None:
            return
        if not st.closed:
            if not st.started:
                self._forget(c, st)                     # closed before it keyed: a noise opening, never announced
                return
            if st.frames and not st.refused:
                self._chunk(st)
            st.closed, st.closed_at = True, self.clock()
        if not st.final and not bool(getattr(sq, "holding", False)):
            st.final = True
        self._settled(c, st)

    def _announce(self, st: _Stream) -> None:
        meta = {"sid": st.sid, "kind": st.kind, "key": want_key(st.kind, st.label), "source": st.label,
                "system": "airband" if st.kind == "airband" else "fm", "channel": st.label, "start": round(st.start, 3),
                "provisional": st.kind != "airband"}
        st.why = ""
        st.phones = self._is_phones(meta["key"])
        if self.sink is not None and self.sink.admit(meta):
            st.started = True
            self._by_sid[st.sid] = st
            if self.ab is not None:
                st.ab = self.ab.begin(st.label, st.kind, st.sid, getattr(st, "codec", CODEC))
        else:
            st.refused, st.frames = True, []
            st.why = "no hub link" if self.sink is None else self._lane_why_admit(self.sink)
            st.again = st.again or st.phones or bool(getattr(self.sink, "blames_phones", lambda: False)())
            st.tried = self.clock()

    def _standing(self, key: str) -> float | None:
        got = getattr(self.sink, "standing", None)
        return None if got is None else got(key)

    def _gave_way(self, sid: str) -> bool:
        return bool(getattr(self.sink, "gave_way", lambda _s: False)(sid))

    def _is_phones(self, key: str) -> bool:
        level = self._standing(key)
        return level is not None and 0 < level < NORMAL

    def _console_now(self, st: _Stream) -> bool:
        level = self._standing(want_key(st.kind, st.label))
        return level is not None and level >= NORMAL and self.clock() - st.tried >= AGAIN_S

    @staticmethod
    def _lane_why_admit(s) -> str:
        try:
            got = getattr(s, "last_refusal", "")
            return str(got() if callable(got) else got or "")
        except Exception:  # noqa: BLE001
            return ""

    def _chunk(self, st: _Stream, n: int | None = None) -> None:
        frames = st.frames[:n] if n else st.frames
        st.frames = st.frames[len(frames):]
        t0 = st.t0
        st.t0 += len(frames) * FRAME / RATE
        if not frames or st.refused:
            return
        a = time.perf_counter()
        data = encode(st.voice(np.concatenate(frames)), st.codec)
        self.encode_s += time.perf_counter() - a
        self.chunks += 1
        doc = {"seq": st.seq, "t0": round(t0, 3), "ms": int(round(len(frames) * FRAME * 1000 / RATE)), "codec": st.codec,
               "data": data}
        st.seq += 1
        key = want_key(st.kind, st.label)
        phones = self._is_phones(key)
        if self.sink is None or not self.sink.chunk(st.sid, doc):
            st.refused, st.frames = True, []            # (the lane cut it: its end is the lane's "lost")
            st.again, st.tried = st.phones or self._gave_way(st.sid), self.clock()
            return
        st.phones = phones
        if st.ab and self.ab is not None:
            self.ab.add(st.sid, t0, data, doc["codec"])  # (what the listener got, held for the A/B: a bytes append)

    # -- the worker's side ---------------------------------------------------------------------------------------------

    def learn(self, label: str, cid: str, gain: float | None, clip: np.ndarray, rate: int = RATE,
              carrier_dbfs: float | None = None, voice_only: bool = False) -> None:
        """App: the clip cid on this channel was made with this gain (stt.radio_voice_gain's). An AM clip's input is
        radio/am.py agc's, the envelope over its carrier x the transmission's median carrier (carrier_dbfs); the live
        voice's is the envelope over its carrier: its gain in the live domain is the clip's x that carrier. Clips with
        no voice in them (clip_offset_db None) teach nothing. voice_only: a paging channel's transmission with no tones
        (kept apart from its pages, see GainBook). Never raises."""
        try:
            if not gain or gain <= 0:
                return
            if carrier_dbfs is not None:
                gain *= 10 ** (carrier_dbfs / 20)
            off = clip_offset_db(clip, rate)
            if off is not None:
                self.gains.add(label, cid, 20 * np.log10(gain), off, voice_only)
        except Exception as e:  # noqa: BLE001
            self._failed(e)

    def settle(self, seg) -> None:
        """App: this transmission has been handled (its clips marked with mark_clip, or none). Never raises."""
        sid = getattr(seg, "live_sid", None)
        if not sid:
            return
        try:
            st = self._by_sid.get(sid)
            if st is None:
                return
            with self._lock_of(st.label):
                st = self._by_sid.get(sid)
                if st is None:
                    return
                st.waiting.discard(id(seg))
                for cid, a, b in getattr(seg, "live_clips", None) or []:
                    have = st.clips.get(cid)
                    st.clips[cid] = [min(a, have[0]), max(b, have[1])] if have else [a, b]
                c = self._ch.get(st.label)
                if c is not None:
                    self._settled(c, st)
        except Exception as e:  # noqa: BLE001
            self._failed(e)

    def _settled(self, c: _Chan, st: _Stream) -> None:
        """Ended when closed for good and every transmission it made is handled (or SETTLE_MAX_S went by)."""
        if st.ended:
            if not st.waiting or self.clock() - st.closed_at > SETTLE_MAX_S:
                self._forget(c, st)
            return
        if not st.final:
            return
        if st.waiting and self.clock() - st.closed_at <= SETTLE_MAX_S:
            return
        self._end(c, st, "lost" if st.waiting else "clip" if st.clips else "dropped")

    def _end(self, c: _Chan, st: _Stream, outcome: str) -> None:
        if not st.ended and st.started and not st.refused and self.sink is not None:
            clips = [{"id": cid, "offset_s": round(a - st.start, 3), "dur_s": round(b - a, 3)}
                     for cid, (a, b) in sorted(st.clips.items(), key=lambda x: x[1][0])]
            self.sink.end(st.sid, {"outcome": outcome, "clips": clips if outcome == "clip" else []})
        if st.ab and self.ab is not None:
            st.ab = False
            self.ab.end(st.sid, "lost" if st.refused else outcome, [(cid, a, b) for cid, (a, b) in st.clips.items()])
        st.ended = True
        st.frames = []
        st.closed_at = st.closed_at or self.clock()
        self._forget(c, st)

    def _forget(self, c: _Chan, st: _Stream) -> None:
        if c.stream is st:
            c.stream = None
        if self._by_sid.get(st.sid) is st and (not st.waiting or not st.started):
            del self._by_sid[st.sid]

    def stats(self) -> dict:
        open_ = sum(1 for c in list(self._ch.values()) if c.stream is not None and c.stream.started)
        return {"streams": open_, "chunks": self.chunks, "encode_ms": round(self.encode_s * 1000, 1),
                "missed": dict(self.missed)}
