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

One stream per carrier: key-up cuts inside it (radio/fm.py keyups) and a paging continuation (back within continue_s,
the same page or the next page's tones: PageHold) stay in the same stream, each piece a clip of its own in the end.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from sizeup.radio.fm import FRAME, RATE

OUT_RATE = 8000
CODEC = "mulaw8k"           # the old hub's (and the default): 8-bit G.711
CODEC_PCM16 = "pcm16_8k"    # the clip's format: 16-bit little-endian PCM, mono, 8 kHz (sent only to a hub with live_pcm16)
CHUNK_FRAMES = 5            # 250 ms
PRE_FRAMES = 4              # 0.2 s before the open (the FM pre-roll: the start of a key-up)
HOLD_FRAMES = 20            # opened, not keyed yet: at most this much kept (a squelch keys within min_open_s or closes)
SETTLE_MAX_S = 30.0         # closed, a transmission still not handled this long after: ended "lost"
PREF_TTL_S = 1.0            # a channel's Record switch, looked at again this often (only while it is wanted)
AIRBAND_MIN_S = 0.5         # the AM squelch has no `keyed`: an opening streams only once it has lasted this long
KINDS = {"traffic": "fm", "paging": "paging", "airband": "airband"}    # the channel's kind -> the stream's
ALIAS_TAPS = 63             # the anti-alias before 2:1 (16 kHz): flat to 3.5 kHz, out by 4.3 (see _alias)
BAND_TAPS = 301             # the voice filter after it (8 kHz): stt.radio_voice's band and de-emphasis (see _band)
LOW_EDGE = (225.0, 300.0)   # its bottom's raised cosine (stt.radio_voice: 200-300 Hz; see _band)
BAND_TOP = (3300.0, 3700.0)  # its top's (stt.BAND_TOP)
TARGET = 10 ** (-16.0 / 20)  # the speech loudness (stt.radio_voice's TARGET_DBFS)
P90_OVER = 10 ** (4.5 / 20)  # the level followed (the 90th percentile of 20 ms blocks, held on peaks) over the clip's
                            # speech RMS (its blocks 8 dB over the floor): 4.2-5.1 dB on synthetic speech, so live
                            # plays as loud as the clip (#1008: it was 4-5 dB quieter)
DEEMPH_TAU = 750e-6         # FM de-emphasis (stt.DEEMPH_TAU)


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
    """One stream's 16 kHz frames -> 8 kHz voice at a steady loudness: stt.radio_voice's band and de-emphasis as two
    linear-phase FIRs (the anti-alias at 16 kHz, 2:1, the band at 8 kHz; continuous across chunks: chunk by chunk is
    the whole signal at once), then a slow AGC on the speech level (an AM envelope: over its own carrier first,
    as radio/am.py agc). About 0.03 ms per 50 ms frame on the dev Mac (numpy's direct convolution). Not done live:
    the clip's whole-transmission tone notches (stt.notch_lines: FM's whine, 1.5-5.5 kHz; radio/amtones.py: an
    aircraft's heterodyne), found only over the whole transmission, each one its own pitch."""

    def __init__(self, am: bool = False):
        self.am, self.h = am, _BAND[am]
        self.hist: np.ndarray | None = None     # the last ALIAS_TAPS - 1 samples in (16 kHz)
        self.hist8: np.ndarray | None = None    # ... and BAND_TAPS - 1 after 2:1
        self.speech: float | None = None    # the speech level followed (RMS of the louder 20 ms blocks)
        self.gain: float | None = None
        self.carrier: float | None = None   # AM: the carrier's level

    def band(self, x: np.ndarray) -> np.ndarray:
        """16 kHz in -> 8 kHz voice band out (before the AGC). len(x) even (frames are)."""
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

    def __call__(self, x: np.ndarray) -> np.ndarray:
        x = np.asarray(x, np.float64)
        if self.am and len(x):
            lvl = float(np.mean(x))
            c0 = self.carrier
            self.carrier = lvl if c0 is None else 0.7 * c0 + 0.3 * lvl
            c = np.linspace(self.carrier if c0 is None else c0, self.carrier, len(x))   # (no step at a chunk's edge:
            x = (x - c) / np.maximum(np.abs(c), 1e-4)                                   # a fading carrier clicked)
        y = self.band(x)
        blk = OUT_RATE // 50
        n = len(y) // blk
        if n:
            e = np.sqrt((y[:n * blk].reshape(n, blk) ** 2).mean(axis=1))
            lvl = float(np.percentile(e, 90))
            if lvl > 1e-6:
                s = self.speech
                self.speech = lvl if s is None else (0.5 * s + 0.5 * lvl if lvl > s else 0.95 * s + 0.05 * lvl)
        g = TARGET * P90_OVER / self.speech if self.speech else 1.0
        g = float(min(max(g, 0.05), 400.0))
        g0 = g if self.gain is None else self.gain
        self.gain = g
        z = y * np.linspace(g0, g, len(y)) if len(y) else y
        knee = 0.6
        a = np.abs(z)
        over = a > knee
        z[over] = np.sign(z[over]) * (knee + (1 - knee) * np.tanh((a[over] - knee) / (1 - knee)))
        return z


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
                 clock: Callable[[], float] = time.time, log: Callable[[str], None] | None = None):
        self.kind, self.record, self.clock, self.log = kind, record, clock, log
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

    def wants(self, label: str) -> bool:
        """Stream this channel now: a hub link that takes it, the hub wants it, and its Record switch is on."""
        w, s = self.wanted, self.sink
        if w is None or s is None:
            return False
        kind = self._kind(label)
        if not kind or not w(want_key(kind, label)) or not s.on():
            return False
        now = self.clock()
        p = self._pref.get(label)
        if p is None or abs(now - p[0]) > PREF_TTL_S:
            try:
                rec = bool(self.record(label))
            except Exception:  # noqa: BLE001 - unknown: not streamed
                rec = False
            p = self._pref[label] = (now, rec)
        return p[1]

    # -- the reader's side ---------------------------------------------------------------------------------------------

    def frame(self, label: str, frame: np.ndarray, sq, seg=None) -> None:
        """One frame after squelch.feed(frame) (seg: the transmission that feed finished). Never raises."""
        c = self._ch.get(label)
        if c is None or (c.stream is None and not c.pre):
            if not self.wants(label):
                if c is not None:
                    c.was_open = bool(sq.open)
                return                                  # (the idle path: nothing kept, nothing encoded)
        try:
            with self._lock_of(label):
                self._frame(label, frame, sq, seg)
        except Exception as e:  # noqa: BLE001 - the live lane never stops the receiver
            self._error(e)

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
        except Exception as e:  # noqa: BLE001
            self._error(e)

    def _error(self, e: Exception) -> None:
        self._errors += 1
        if self.log is not None and self._errors in (1, 10, 100):
            self.log(f"live audio error ({self._errors}): {type(e).__name__}: {e}")

    def _frame(self, label: str, frame: np.ndarray, sq, seg) -> None:
        c = self._ch.setdefault(label, _Chan())
        want = self.wants(label)
        st = c.stream
        is_open = bool(sq.open)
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
                st = c.stream = _Stream(sid if not k else f"{sid}.{k + 1}", label, kind, start, Voice(kind == "airband"))
                st.codec = self._codec()
                lead = list(c.pre) if not c.was_open else []        # (joined mid-transmission: from this frame)
                st.frames, st.t0 = lead, t - len(lead) * dt
                c.pre.clear()
            elif st.closed:
                st.closed = False                       # back within the continuation window: the same stream
            if st.refused:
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
                    c.was_open = True
                    return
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
        if self.sink is not None and self.sink.admit(meta):
            st.started = True
            self._by_sid[st.sid] = st
            if self.ab is not None:
                st.ab = self.ab.begin(st.label, st.kind, st.sid, getattr(st, "codec", CODEC))
        else:
            st.refused, st.frames = True, []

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
        if self.sink is None or not self.sink.chunk(st.sid, doc):
            st.refused, st.frames = True, []            # (the lane cut it: its end is the lane's "lost")
        elif st.ab and self.ab is not None:
            self.ab.add(st.sid, t0, data, doc["codec"])  # (what the listener got, held for the A/B: a bytes append)

    # -- the worker's side ---------------------------------------------------------------------------------------------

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
            self._error(e)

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
        return {"streams": open_, "chunks": self.chunks, "encode_ms": round(self.encode_s * 1000, 1)}
