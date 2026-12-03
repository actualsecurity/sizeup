"""Speech-to-text through a persistent whisper.cpp server (model stays loaded on the GPU).

Same client as shortfinal. The model for fire radio is a general English one (large-v3-turbo
on the Mac); the ATC fine-tune is the wrong vocabulary here. An area prompt (streets, units,
incident types) can be passed per request.
"""

from __future__ import annotations

import io
import itertools
import json
import math
import queue
import re
import threading
import time
import urllib.request
import uuid
import wave
from collections import deque
from typing import Callable

import numpy as np

from sizeup import stt_time

NOISE_LABEL = re.compile(r"^[\[(*].*[\])*]$")  # "(static)", "[MUSIC]" — not speech
# What whisper says about a short burst of noise (a mic click, a squelch tail).
# What whisper says for dead air / a mic click (FG1 bench: "Thank you." or "Yes." on 6 of 6
# dead-air cuts). Rejected only when the audio has no voice energy or is very short.
HALLUCINATIONS = {"thank you", "thanks", "thank you very much", "yes", "you", "bye", "bye bye", "okay",
                  "ok", "thanks for watching", "thank you for watching", "so", "oh", "the end"}
SHORT_S = 1.5
# A prompt with a term list in it (sizeup/stt_terms.py; only then: the item's vocab_v says so) can be read back on dead
# air or noise. prompt_noise(): no speech when the text is mostly a run of PROMPT_ECHO_TERMS or more of the prompt's
# items in its order and the clip is short or holds more words than anyone says in that time (PROMPT_ECHO_WPS), or
# the run is PROMPT_ECHO_LONG items and 90% of the text (no one recites the list in its order); or a
# short clip's text is nothing but PROMPT_ONLY_ITEMS or more of the prompt's items, in any order; or, short or quiet
# like HALLUCINATIONS, one of PROMPT_HALLUCINATIONS (large-v3-turbo with a term list, on dead air). Real traffic that
# says a few of the same words with anything else keeps its text; so does any clip of SHORT_S or more at a speaking pace.
PROMPT_ECHO_TERMS = 3
PROMPT_ECHO_COVER = 0.7
PROMPT_ECHO_WPS = 4.5
PROMPT_ECHO_LONG = 6              # ... and a run this long that is nearly all the text, at any length or pace
PROMPT_ONLY_ITEMS = 3            # (2 dropped a real "Engine 61, Port Chester." at 1.3 s: a talker and a town)
PROMPT_ONLY_FILLER = {"and", "the", "a", "to", "on", "of", "uh", "um"}
PROMPT_HALLUCINATIONS = {"well be right back", "and well see you next time", "well see you next time", "see you next time"}
# Queue priority (SttQueue), strict: a class is served only when every class above it is empty (#300). Pages,
# Fire/EMS 15 and the firegrounds first, the airband pre-alerts next, other live traffic, a person's re-run, then
# the talkgroups heard only as context (not "main" in Settings > Radios: other towns' fire, county police). #195:
# the station's whisper fell 9 h behind and the newest clips were refused and lost; #300: it fell 60-80 min behind
# because the context talkgroups alone bring more clips than it can do (each costs the same ~16 s, however short).
URGENT, HIGH, LIVE, RERUN, LOW = -2, -1, 0, 1, 2
# Another P25 system's `alert` talkgroups (#409, sizeup/tiers.py: police dispatch on MTA MRRS): a class of their own,
# under every class of ours (pages, Fire/EMS 15, the firegrounds, the airband, the Main talkgroups, a person's re-run)
# and shed when it waits: fire traffic never queues behind police. Their `text` talkgroups are LOW.
CONTEXT = 1.5
CONTEXT_MAX_WAIT_S = 600.0  # a context system's alert clip waiting this long is shed: a late pre-alert is no use
# ... unless it is on whisper only because AWS can't take it (its own budget used up, radio-intel PR 3): then it is the
# pre-alerts' only text, so it goes before the other context clips (still under every class of ours, re-runs included)
# and waits longer before it is shed.
CONTEXT_FALLBACK = 1.25
CONTEXT_FALLBACK_MAX_WAIT_S = 1800.0
STALE = 3                   # (kept for callers: a class's stale items now go after its fresh ones, not after all)
QUEUE_MAX = 2000            # items waiting at most: past it the worst one goes (lowest priority, then oldest)
CHANNEL_CAP = 400           # one channel's items waiting at most: past it that channel's worst one goes
STALE_S = 600.0             # a live item waiting this long goes behind the fresh ones of its class (newest stale first) ...
MAX_WAIT_S = 3 * 3600.0     # ... and one waiting this long is skipped (said on it), never transcribed hours late
HIGH_MAX_WAIT_S = 300.0     # an airband clip waiting this long is shed: a late pre-alert is no use, and heavy airband
                            # (the AWS breaker open) must never hold up the live talkgroups below it for hours
LOW_MAX_WAIT_S = 900.0      # a context talkgroup's clip waiting this long is shed (skipped, said on it): whisper
                            # never falls further behind than this on traffic nobody acts on
BEHIND_S = 120.0            # the oldest live clip waiting this long: "behind" (context clips get one greedy pass)
RATE_WINDOW_S = 1800.0      # clips in / out per hour are counted over this long
LIVE_CLASSES = (URGENT, HIGH, LIVE)
SHED_AFTER = {HIGH: HIGH_MAX_WAIT_S, CONTEXT: CONTEXT_MAX_WAIT_S, CONTEXT_FALLBACK: CONTEXT_FALLBACK_MAX_WAIT_S,
              LOW: LOW_MAX_WAIT_S}
CONTEXT_CLASSES = (CONTEXT_FALLBACK, CONTEXT)
RAISABLE = (HIGH, LIVE, *CONTEXT_CLASSES, LOW)   # what raise_channel moves up: never a re-run, a catch-up (or a late clip)
SHED = "skipped: busy"      # what a shed clip's reason starts with: its status is "skipped", not "error" (re-runnable)
# A shed clip caught up later (sizeup/sttcatchup.py): under every other class, and started only once no clip of ours
# (URGENT, HIGH, LIVE; one that went to AWS counts too) has come in for CATCHUP_QUIET_S, nor since the start, so fire
# traffic never waits behind one. One greedy pass each, one try, CATCHUP_TIMEOUT_S at most, CATCHUP_MAX_CLIP_S of audio
# at most: it can never hold the one worker for minutes.
CATCHUP = 3
CATCHUP_QUIET_S = 90.0
CATCHUP_TIMEOUT_S = 20.0
CATCHUP_MAX_CLIP_S = 30.0
CATCHUP_NOTE = "catch-up"  # its re-run result's note ("changed; catch-up"): what Settings > Station > Health counts
CLASS_NAMES = {URGENT: "urgent", HIGH: "high", LIVE: "live", RERUN: "rerun", CONTEXT_FALLBACK: "context-fallback",
               CONTEXT: "context", LOW: "low", CATCHUP: "catchup"}
NOT_LIVE = (RERUN, CATCHUP)  # asked for again, not heard now: never stale, not counted as arriving


def wav_bytes(audio: np.ndarray, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    pcm = audio if audio.dtype == np.int16 else (np.clip(audio, -1, 1) * 32767).astype("<i2")
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.astype("<i2").tobytes())
    return buf.getvalue()


DEEMPH_TAU = 750e-6     # land-mobile NFM de-emphasis (6 dB/octave, corner ~212 Hz)
TARGET_DBFS = -16.0     # loudness of the speech after processing
PEAK_LIMIT = 0.9
LINE_BAND = (1500.0, 5500.0)   # where the whine lives (FG1 bench: 2.5-5.4 kHz)
LINE_OVER_DB = 15.0            # a bin this far over its +/-40 Hz neighbourhood is a steady tone
LINE_HALF_HZ = 5.0             # notch width each side of a tone (voice harmonics move; tones don't)
PROTECT_HZ = 15.0              # no notch within this of a protected (page tone) frequency
BAND_TOP = (3300.0, 3700.0)    # flat to 3.3 kHz, eased off by 3.7 kHz (3.0/3.4 sounded like a tin can)


def notch_lines(X: np.ndarray, f: np.ndarray, protect: tuple[float, ...] = ()) -> tuple[np.ndarray, list[float]]:
    """Notch steady tones out of a whole-clip spectrum.

    FG1 bench: a comb of pure tones 100 Hz apart (sidebands of the 100 Hz CTCSS on a beat,
    2.5-5.4 kHz, the same for the whole transmission) whined through every clip. Over a whole
    clip each tone is a line a few Hz wide, far above its neighbourhood; speech harmonics move
    with pitch and smear, so only the tones are cut (+/-5 Hz each). Spectral subtraction was
    tried first and made the voice sound like a tin can (musical noise, lost top end).

    protect: frequencies never notched (a paging clip's page tones: a page tone is a steady line too)."""
    protect = protect or ()
    df = f[1] - f[0] if len(f) > 1 else 1.0
    mag_db = 20 * np.log10(np.abs(X) + 1e-12)
    w = max(3, int(40.0 / df))
    c = np.concatenate([[0.0], np.cumsum(mag_db)])
    lo = np.clip(np.arange(len(f)) - w, 0, len(f))
    hi = np.clip(np.arange(len(f)) + w + 1, 0, len(f))
    baseline = (c[hi] - c[lo]) / (hi - lo)
    cand = (f >= LINE_BAND[0]) & (f <= LINE_BAND[1]) & (mag_db - baseline > LINE_OVER_DB)
    lines: list[float] = []
    gain = np.ones(len(f))
    h = int(LINE_HALF_HZ / df) + 2         # (the bins are evenly spaced: none further out can be within LINE_HALF_HZ)
    for i in np.where(cand)[0]:
        if mag_db[i] < mag_db[max(0, i - 2):i + 3].max():
            continue                       # only the peak bin of each line
        if any(abs(f[i] - p) <= PROTECT_HZ for p in protect):
            continue                       # a page tone, not whine
        lines.append(float(f[i]))
        a, b = max(0, i - h), min(len(f), i + h + 1)
        gain[a:b][np.abs(f[a:b] - f[i]) <= LINE_HALF_HZ] = 0.0   # the same test, on the bins round the line only
    return X * gain, lines


def radio_voice(audio: np.ndarray, rate: int = 16000, deemph: bool = True, nr: bool = True,
                protect: tuple[float, ...] = ()) -> np.ndarray:
    """FM discriminator output -> what a radio's speaker plays (radio_voice_gain's audio)."""
    return radio_voice_gain(audio, rate, deemph, nr, protect)[0]


def radio_voice_gain(audio: np.ndarray, rate: int = 16000, deemph: bool = True, nr: bool = True,
                     protect: tuple[float, ...] = ()) -> tuple[np.ndarray, float | None]:
    """FM discriminator output -> what a radio's speaker plays, at a steady loudness.

    De-emphasis (transmitters pre-emphasise voice), the whine's steady tones notched out (nr),
    300-3300 Hz band-pass (drops the CTCSS tone + DC drift below and the FM hiss above, which
    otherwise dominate the level), then
    set the *speech* loudness: RMS of the louder half of 20 ms blocks to TARGET_DBFS, with
    a peak limit. Used for both the clips people play and the audio speech-to-text gets.
    deemph=False for already-decoded digital voice (P25 calls from trunk-recorder). protect: frequencies the whine
    notch leaves alone (notch_lines: a paging clip's page tones).
    Returns (the audio, the one gain it set: None if none was). The live voice (radio/liveaudio.py) starts each stream
    at the gain its channel's clips were given (#1050)."""
    protect = protect or ()
    x = audio.astype(np.float64)
    if len(x) < 64:
        return x.astype(np.float32), None
    X = np.fft.rfft(x - x.mean())
    f = np.fft.rfftfreq(len(x), 1 / rate)
    if deemph:
        X = X / (1 + 1j * 2 * np.pi * f * DEEMPH_TAU)
    if nr:
        X, _ = notch_lines(X, f, protect)    # the whine (steady tones), nothing else
    # Gentle (raised-cosine) band edges: a brick wall rings audibly on short clips.
    gain = np.ones_like(f)
    t0, t1 = BAND_TOP
    gain[f < 200] = 0.0
    m = (f >= 200) & (f < 300)
    gain[m] = 0.5 - 0.5 * np.cos(np.pi * (f[m] - 200) / 100)
    gain[f > t1] = 0.0
    m = (f > t0) & (f <= t1)
    gain[m] = 0.5 + 0.5 * np.cos(np.pi * (f[m] - t0) / (t1 - t0))
    y = np.fft.irfft(X * gain, len(x))
    blk = rate // 50
    n = len(y) // blk
    if n >= 3:
        # Loudness of the speech itself: blocks 8 dB over the clip's dead-air floor (radio clips are
        # mostly dead air between words; averaging that in would leave the voice too quiet).
        e = np.sqrt((y[: n * blk].reshape(n, blk) ** 2).mean(axis=1)) + 1e-12
        db = 20 * np.log10(e)
        active = e[db > np.percentile(db, 5) + 8]
        speech_rms = float(np.sqrt(np.mean((active if len(active) else e) ** 2)))
    else:
        speech_rms = float(np.sqrt(np.mean(y ** 2)))
    if speech_rms <= 1e-9:
        return np.zeros(len(y), np.float32), None
    # Gain from the speech level; clicks (key-up, squelch crash) are soft-clipped instead of
    # being allowed to turn the whole clip down. Only real speech peaks limit the gain.
    g = 10 ** (TARGET_DBFS / 20) / speech_rms
    body = float(np.percentile(np.abs(y), 99.5)) * g
    if body > PEAK_LIMIT:
        g *= PEAK_LIMIT / body
    z = y * g
    knee = 0.6
    over = np.abs(z) > knee
    z[over] = np.sign(z[over]) * (knee + (1 - knee) * np.tanh((np.abs(z[over]) - knee) / (1 - knee)))
    return z.astype(np.float32), float(g)


voice_band = radio_voice  # older name


def _said_words(text: str) -> list[str]:
    return re.sub(r"[^a-z0-9' ]", " ", str(text or "").lower()).split()


def prompt_echo(text: str, prompt: str, min_terms: int = PROMPT_ECHO_TERMS, cover: float = PROMPT_ECHO_COVER) -> bool:
    """The text is the prompt read back: a run of at least min_terms of the prompt's items (split at , . ; :), one after
    the other in the prompt's order, makes up at least `cover` of the text's words."""
    items = [w for w in (_said_words(x) for x in re.split(r"[,.;:]", str(prompt or ""))) if w]
    out = _said_words(text)
    if len(items) < min_terms or not out:
        return False
    best = 0
    for i, first in enumerate(items):
        for p in range(len(out) - len(first) + 1):
            if out[p:p + len(first)] != first:
                continue
            k, q = 1, p + len(first)
            while i + k < len(items) and out[q:q + len(items[i + k])] == items[i + k]:
                q += len(items[i + k])
                k += 1
            if k >= min_terms:
                best = max(best, q - p)
    return best >= cover * len(out)


def prompt_only(text: str, prompt: str) -> int:
    """How many of the prompt's items the text is made of, when it is nothing else (in any order; PROMPT_ONLY_FILLER
    words aside); 0 when any other word is in it."""
    items = sorted({tuple(w) for w in (_said_words(x) for x in re.split(r"[,.;:]", str(prompt or ""))) if w},
                   key=len, reverse=True)
    out = _said_words(text)
    found, i = set(), 0
    while i < len(out):
        hit = next((it for it in items if tuple(out[i:i + len(it)]) == it), None)
        if hit is not None:
            found.add(hit)
            i += len(hit)
        elif out[i] in PROMPT_ONLY_FILLER:
            i += 1
        else:
            return 0
    return len(found)


def prompt_noise(raw: str, prompt: str, seconds: float, low_energy: bool = False) -> bool:
    """whisper read its prompt back (no speech). Only for a prompt that has a term list in it (the caller's say)."""
    if not raw or not prompt:
        return False
    if re.sub(r"[^a-z0-9 ]", "", raw.lower()).strip() in PROMPT_HALLUCINATIONS and (seconds < SHORT_S or low_energy):
        return True
    n = len(_said_words(raw))
    if prompt_echo(raw, prompt) and (seconds < SHORT_S or n > PROMPT_ECHO_WPS * max(seconds, 0.5)):
        return True
    if prompt_echo(raw, prompt, PROMPT_ECHO_LONG, 0.9):
        return True
    if seconds < SHORT_S and prompt_only(raw, prompt) >= PROMPT_ONLY_ITEMS:   # short: nothing but the prompt's items
        return True
    # ... or, with no voice energy too, only a number, one of the prompt's or a piece of it (with a term list in front of
    # it, large-v3-turbo wrote the talker's ID from the prompt, or part of it, on dead-air FG1 key-ups it otherwise
    # called nothing; a short real "191 responding" can come back as "191." alone: never on the length alone)
    digits = re.sub(r"\D", "", raw)
    if not low_energy or not digits or re.search(r"[a-z]", raw.lower()):
        return False
    return any(digits in re.sub(r"\D", "", x) for x in re.split(r"[,.;:]", prompt))


def judge(raw: str, seconds: float, low_energy: bool = False, prompt: str = "", vocab_v: str = "") -> tuple[str, str]:
    """whisper's words -> (text, status): "" and "no_speech" for a noise label, nothing said ("." = a squelch tail) or
    a stock hallucination on a short or quiet clip, or (vocab_v: a term list went in its prompt, sizeup/stt_terms.py)
    the prompt read back (prompt_noise); else (raw, "done"). The station's whisper and the GPU workers
    (sizeup/sttpool.py) judge alike."""
    said = re.sub(r"[^a-z0-9 ]", "", raw.lower()).strip()
    if (not raw or NOISE_LABEL.match(raw) or not said
            or (said in HALLUCINATIONS and (seconds < SHORT_S or low_energy))
            or (vocab_v and prompt_noise(raw, prompt, seconds, low_energy))):
        return "", "no_speech"
    return raw, "done"


class WhisperClient:
    def __init__(self, url: str, timeout_s: float = 60.0):
        self.url, self.timeout_s = url, timeout_s

    def transcribe(self, audio16k: np.ndarray, prompt: str = "", fast: bool = False,
                   timeout_s: float | None = None) -> tuple[str, float | None]:
        """fast: one greedy pass, no temperature fallback (whisper-server decodes a hard clip up to 5 more times at
        higher temperatures): the context talkgroups' clips while the queue is behind (#300)."""
        pad = np.zeros(8000, dtype=np.float32)  # whisper likes a little silence around speech
        out = self.transcribe_wav(wav_bytes(np.concatenate([pad, audio16k.astype(np.float32), pad])), prompt, fast,
                                  timeout_s)
        text = " ".join(str(out.get("text", "")).split())
        probs = [w.get("probability") for s in out.get("segments", []) for w in s.get("words", [])
                 if isinstance(w.get("probability"), (int, float))]
        return text, (round(float(np.mean(probs)), 2) if probs else None)

    def transcribe_wav(self, body_wav: bytes, prompt: str = "", fast: bool = False,
                       timeout_s: float | None = None) -> dict:
        """A WAV as whisper-server takes it (16 kHz, padded) -> its verbose_json answer, as it gave it (the station's
        whisper as a pool worker sends the hub its segments and words, #639 phase 2)."""
        boundary = uuid.uuid4().hex
        parts = []
        # language=en: no language detection (small.en is English-only anyway; the same fields as the GPU worker's)
        fields = [("response_format", "verbose_json"), ("temperature", "0.0"), ("language", "en")]
        if prompt:
            fields.append(("prompt", prompt))
        if fast:
            fields.append(("temperature_inc", "0.0"))
        for name, value in fields:
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
        parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="tx.wav"\r\n'
                      "Content-Type: audio/wav\r\n\r\n").encode() + body_wav + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        req = urllib.request.Request(self.url, data=b"".join(parts), method="POST",
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        with urllib.request.urlopen(req, timeout=timeout_s or self.timeout_s) as r:
            out = json.load(r)
        return out if isinstance(out, dict) else {}


class SttQueue:
    """The whisper queue (#195, #300): strict priority, and never refuses the newest clip silently. put() past
    QUEUE_MAX (or past a channel's CHANNEL_CAP) drops the worst item instead (the lowest class, in it a stale clip
    before a fresh one, then the oldest), the new one only when it is the worst; get() takes URGENT, then HIGH, LIVE,
    RERUN, LOW: a class only when every class above it is empty. In a class the fresh items go in order, then the ones
    that waited STALE_S (the newest first). A live item that waited MAX_WAIT_S is skipped, a LOW one (a context
    talkgroup) LOW_MAX_WAIT_S and a HIGH one (airband) HIGH_MAX_WAIT_S: shed, so whisper never falls far behind on traffic nobody acts on. Every item dropped
    or skipped goes to on_drop(item, why): nothing is lost without a word on it."""

    def __init__(self, on_drop: Callable[[object, str], None] = lambda item, why: None,
                 clock: Callable[[], float] = time.time, maxsize: int = QUEUE_MAX, channel_cap: int = CHANNEL_CAP):
        self.on_drop, self.clock, self.maxsize, self.channel_cap = on_drop, clock, maxsize, channel_cap
        self._items: list[list] = []              # [priority, seq, item, audio, channel, at, fallback(, shed at)]
        self._cv = threading.Condition()
        self._seq = itertools.count()
        self.dropped = self.skipped = self.shed = 0
        self.shed_context = 0                     # of those shed, another P25 system's alert clips (police dispatch)
        self._shed_ctx_at: deque = deque()        # ... when, over RATE_WINDOW_S x 2 (the last hour)
        self.last_drop: dict | None = None
        self._in: deque = deque()                 # (at, channel, priority, fallback) of each clip put, RATE_WINDOW_S
        self._ours_at = self.clock()              # the last clip of ours heard (from the start on): catch-up waits
        self._hold_until = 0.0                    # a catch-up clip held for quiet until then (get() wakes for it)

    def _key(self, e: list, now: float) -> tuple:
        prio, seq, at = e[0], e[1], e[5]
        if prio not in NOT_LIVE and now - at >= STALE_S:
            return (prio, 1, -seq)                # waited too long: after its class's fresh ones, the newest first
        return (prio, 0, seq)

    def _worst(self, items: list[list], now: float) -> list:
        """The one to drop: the lowest class, in it a stale one before a fresh one, then the oldest."""
        def rank(x: list) -> tuple:
            k = self._key(x, now)
            return (k[0], k[1], -x[1])
        return max(items, key=rank)

    def qsize(self, catchup: bool = True) -> int:
        """Items waiting (catchup=False: not counting the catch-up's)."""
        with self._cv:
            return sum(1 for e in self._items if catchup or e[0] != CATCHUP)

    def ours_heard(self) -> None:
        """A clip of ours was just heard, whichever engine takes it (one that went to AWS never enters this queue):
        the catch-up's quiet spell starts again."""
        with self._cv:
            self._ours_at = self.clock()

    def promote(self, match: Callable[[object], bool], priority: int = RERUN):
        """A waiting catch-up item a person asked for now: moved to `priority`. The item, or None (not waiting)."""
        with self._cv:
            for e in self._items:
                if e[0] == CATCHUP and match(e[2]):
                    e[0] = priority
                    self._cv.notify()
                    return e[2]
        return None

    def raise_channel(self, channel: str, priority: int = URGENT, since: float | None = None) -> int:
        """A channel's waiting live and context clips heard since `since` (the move to it) raised to `priority` (a county
        talkgroup an incident of ours is now worked on, sizeup/cad/opchannel.py: no longer shed as context; another
        system's talkgroup a crash pre-alert promotes, sizeup/intel/engine.py: HIGH), each behind what already waits in
        that class (a fresh seq: never ahead of Fire/EMS 15's). Live, HIGH, LOW and the context classes (an alert-tier
        talkgroup's, CONTEXT / CONTEXT_FALLBACK); never a late clip (#747/#753: after every live one), a re-run, a
        catch-up, or anything when `since` isn't known. Raised into a class that sheds (HIGH), a clip is shed at the
        later of its old class's horizon and the new one's counted from now (_shed_at): never sooner than before (a
        LIVE clip never), never for the minutes it waited as context. How many."""
        if since is None:
            return 0
        n = 0
        with self._cv:
            for e in sorted(self._items, key=lambda x: x[1]):
                item = e[2]
                start = getattr(item, "start", None)
                if e[4] != channel or e[0] not in RAISABLE or e[0] <= priority or getattr(item, "late", False) \
                        or not isinstance(start, (int, float)) or start < since:
                    continue
                was = self._shed_at(e)
                e[0], e[1] = priority, next(self._seq)
                if priority in SHED_AFTER:            # the later horizon: never shed sooner than in its old class
                    at = max(was, self.clock() + SHED_AFTER[priority])
                    e[7:] = [at]
                n += 1
            if n:
                self._cv.notify()
        return n

    def withdraw(self, priority: int = CATCHUP) -> list:
        """Every waiting item of that class taken out (the station is about to update): the items."""
        with self._cv:
            out = [e for e in self._items if e[0] == priority]
            for e in out:
                self._items.remove(e)
        return [e[2] for e in out]

    def withdraw_all(self, priority: float | None = None, ids=None) -> list[tuple]:
        """Every waiting item (of that class; None: of every class; ids: only the items with those ids) taken out, the
        best first (the station stopping: handed on, #549, #639 phase 2; the hub's pool taking clips, #927):
        [(priority, item, audio, channel)]."""
        with self._cv:
            now = self.clock()
            out = sorted((e for e in self._items if (priority is None or e[0] == priority)
                          and (ids is None or getattr(e[2], "id", None) in ids)), key=lambda e: self._key(e, now))
            for e in out:
                self._items.remove(e)
        return [(e[0], e[2], e[3], e[4]) for e in out]

    def put(self, entry: tuple, fallback: bool = False) -> bool:
        """entry (priority, seq-or-None, item, audio[, channel]). fallback: the hub's, for a clip AWS couldn't do.
        False: this item was the one dropped."""
        prio, _seq, item, audio = entry[:4]
        channel = entry[4] if len(entry) > 4 else None
        now = self.clock()
        e = [prio, next(self._seq), item, audio, channel, now, bool(fallback)]
        out: list[tuple[object, str]] = []
        with self._cv:
            self._items.append(e)
            if prio in LIVE_CLASSES:
                self._ours_at = now
            if prio not in NOT_LIVE:
                self._in.append((now, channel, prio, bool(fallback)))
                while self._in and now - self._in[0][0] > RATE_WINDOW_S:
                    self._in.popleft()
            mine = [x for x in self._items if channel is not None and x[4] == channel]
            if channel is not None and len(mine) > self.channel_cap:
                worst = self._worst(mine, now)
                self._items.remove(worst)
                out.append((worst[2], f"{channel}: {self.channel_cap} clips already waiting for speech-to-text"))
            if len(self._items) > self.maxsize:
                worst = self._worst(self._items, now)
                self._items.remove(worst)
                out.append((worst[2], f"speech-to-text queue full ({self.maxsize} waiting)"))
            self._cv.notify()
        self._dropped(out, "dropped")
        return all(x is not item for x, _ in out)

    def _dropped(self, out: list[tuple[object, str]], kind: str) -> None:
        for item, why in out:
            if kind == "dropped":
                self.dropped += 1
            elif kind == "shed":
                self.shed += 1
            else:
                self.skipped += 1
            self.last_drop = {"at": self.clock(), "why": why}
            try:
                self.on_drop(item, why)
            except Exception:  # the caller's trouble must not stop the queue
                pass

    @staticmethod
    def _shed_at(e: list) -> float:
        """When the item is shed: its class's horizon from when it was queued, or the one raise_channel set (e[7]);
        inf for a class that never sheds."""
        if len(e) > 7:
            return e[7]
        return e[5] + SHED_AFTER[e[0]] if e[0] in SHED_AFTER else math.inf

    def _take(self, now: float, skips: list, sheds: list) -> tuple | None:
        shed = [e for e in self._items if e[0] in SHED_AFTER and now >= self._shed_at(e)]
        old = [e for e in self._items if e[0] in LIVE_CLASSES and now - e[5] >= MAX_WAIT_S and e not in shed]
        for e in old + shed:
            self._items.remove(e)
        for e in shed:
            if e[0] in CONTEXT_CLASSES:           # lost recall on the police pre-alerts: counted, never just quiet
                self.shed_context += 1
                self._shed_ctx_at.append(now)
        skips.extend((e[2], f"waited {int((now - e[5]) // 60)} min for speech-to-text: skipped, "
                                    "too far behind (Re-transcribe it if it matters)") for e in old)
        sheds.extend((e[2], f"{SHED}: speech-to-text {int((now - e[5]) // 60)} min behind, "
                            + ("an airband clip is no use late" if e[0] == HIGH else
                               "another system's talkgroup" if e[0] in CONTEXT_CLASSES else "a context talkgroup")
                            + " (Re-transcribe it if it matters)") for e in shed)
        self._hold_until = 0.0
        if not self._items:
            return None
        e = min(self._items, key=lambda x: self._key(x, now))
        if e[0] == CATCHUP and now - self._ours_at < CATCHUP_QUIET_S:
            self._hold_until = self._ours_at + CATCHUP_QUIET_S     # fire traffic just came in: more may follow
            return None
        self._items.remove(e)
        return (e[0], e[1], e[2], e[3])

    def get(self, timeout: float | None = None) -> tuple:
        """(priority, seq, item, audio): the best item; queue.Empty after timeout (None: wait for one)."""
        skips: list[tuple[object, str]] = []
        sheds: list[tuple[object, str]] = []
        end = None if timeout is None else time.monotonic() + timeout
        try:
            with self._cv:
                while True:
                    got = self._take(self.clock(), skips, sheds)
                    if got is not None:
                        return got
                    left = None if end is None else end - time.monotonic()
                    if left is not None and left <= 0:
                        raise queue.Empty
                    if self._hold_until:          # only a held catch-up clip: look again once it is quiet
                        hold = max(0.05, self._hold_until - self.clock())
                        left = hold if left is None else min(left, hold)
                    self._cv.wait(left)
        finally:
            self._dropped(skips, "skipped")
            self._dropped(sheds, "shed")

    def get_nowait(self) -> tuple:
        return self.get(timeout=0)

    def _shed_context_h(self, now: float) -> int:
        """Context alert clips shed in the last hour."""
        with self._cv:
            while self._shed_ctx_at and now - self._shed_ctx_at[0] > 3600.0:
                self._shed_ctx_at.popleft()
            return len(self._shed_ctx_at)

    def behind(self) -> bool:
        """The oldest live clip (any class but re-runs) has waited BEHIND_S."""
        now = self.clock()
        with self._cv:
            return any(e[0] not in NOT_LIVE and now - e[5] >= BEHIND_S for e in self._items)

    def behind_live(self) -> bool:
        """The oldest clip of ours (URGENT, HIGH, LIVE: not a context class, a re-run or the catch-up's) has waited
        more than BEHIND_S. Thread-safe."""
        now = self.clock()
        with self._cv:
            return any(e[0] in LIVE_CLASSES and now - e[5] > BEHIND_S for e in self._items)

    def stats(self) -> dict:
        """Depth by kind, the oldest clip's wait, where they come from: station status and health (the backlog
        alert says how many wait and why, sizeup/cloud/health.py). oldest_s: the oldest clip that matters
        (urgent, high, live); a context talkgroup's (low) is oldest_low_s."""
        now = self.clock()
        with self._cv:
            items = list(self._items)
            arrived = [x for x in self._in if now - x[0] <= RATE_WINDOW_S]
        live = [e for e in items if e[0] in LIVE_CLASSES]
        low = [e for e in items if e[0] == LOW]
        oldest = min((e[5] for e in live), default=None)
        oldest_low = min((e[5] for e in low), default=None)
        waiting: dict[str, int] = {}
        for e in items:
            if e[0] not in NOT_LIVE:
                waiting[e[4] or "?"] = waiting.get(e[4] or "?", 0) + 1
        per_h = 3600.0 / RATE_WINDOW_S
        came: dict[str, int] = {}
        for _at, ch, _p, _f in arrived:
            came[ch or "?"] = came.get(ch or "?", 0) + 1
        return {"queued": len(items), "urgent": sum(1 for e in live if e[0] == URGENT),
                "context": sum(1 for e in items if e[0] in CONTEXT_CLASSES),   # another P25 system's alert clips (#409)
                "high": sum(1 for e in live if e[0] == HIGH), "live": len(live), "low": len(low),
                "ours_ago_s": round(now - self._ours_at, 1),     # since a clip of ours was last heard (or the start)
                "rerun": sum(1 for e in items if e[0] == RERUN),
                "catchup": sum(1 for e in items if e[0] == CATCHUP),       # shed clips caught up (sizeup/sttcatchup.py)
                "fallback": sum(1 for e in items if e[6]),
                "stale": sum(1 for e in live if now - e[5] >= STALE_S),
                "oldest_at": oldest, "oldest_s": round(now - oldest, 1) if oldest is not None else None,
                "oldest_low_s": round(now - oldest_low, 1) if oldest_low is not None else None,
                "top": sorted(waiting.items(), key=lambda kv: -kv[1])[:3],
                "in_h": round(len(arrived) * per_h),
                "in_low_h": round(sum(1 for x in arrived if x[2] == LOW) * per_h),
                "in_fallback_h": round(sum(1 for x in arrived if x[3]) * per_h),
                "in_top": [(ch, round(n * per_h)) for ch, n in sorted(came.items(), key=lambda kv: -kv[1])[:3]],
                "dropped": self.dropped, "skipped": self.skipped, "shed": self.shed, "last_drop": self.last_drop,
                "shed_context": self.shed_context, "shed_context_h": self._shed_context_h(now),
                "max": self.maxsize, "stale_s": STALE_S, "max_wait_s": MAX_WAIT_S, "low_max_wait_s": LOW_MAX_WAIT_S,
                "high_max_wait_s": HIGH_MAX_WAIT_S}


class Transcriber:
    """One worker thread: items with an `audio_for_stt()`-style accessor are transcribed in
    order and handed to on_done. whisper-server restarting -> retry with backoff. on_drop(item, why):
    an item the queue dropped or skipped (SttQueue), never transcribed."""

    RETRY_S = (2, 5, 8)                           # the backoff after each failed try (three tries)

    def __init__(self, client: WhisperClient, on_done: Callable[[object], None],
                 prompt: Callable[[object], str] = lambda item: "",
                 on_drop: Callable[[object, str], None] = lambda item, why: None):
        self.client, self.on_done, self.prompt = client, on_done, prompt
        self._q = SttQueue(self._dropped)
        self.on_drop = on_drop
        self._drops: queue.Queue = queue.Queue()
        self._drop_thread: threading.Thread | None = None
        self.last_error = ""
        self._working = False
        self._prio = LIVE                         # the class of the item being transcribed
        self._took: deque = deque(maxlen=50)      # (finished at, seconds) of the last transcriptions: whisper's pace
        self._queued: dict[int, float] = {}       # id(item) -> when it was queued (its wait, #639)
        self._current: tuple | None = None        # (priority, item, audio, channel) being transcribed now
        self._channels: dict[int, str | None] = {}   # id(item) -> its channel key, while queued
        self._stopping = False                    # stop(): nothing more is taken from the queue
        self.timed: deque = deque(maxlen=2000)    # (done at, class, wait s, run s, audio s) of each transcript (station
                                                  # metrics; the station's pace as a pool worker)

    def busy(self, catchup: bool = True) -> int:
        """Transcriptions queued or running (the station's auto-update waits for none before a restart;
        catchup=False: not counting the catch-up's, which never hold an update up)."""
        working = self._working and (catchup or self._prio != CATCHUP)
        return self._q.qsize(catchup) + (1 if working else 0)

    def ours_heard(self) -> None:
        self._q.ours_heard()

    def promote(self, match: Callable[[object], bool], priority: int = RERUN):
        return self._q.promote(match, priority)

    def raise_channel(self, channel: str, priority: int = URGENT, since: float | None = None) -> int:
        return self._q.raise_channel(channel, priority, since)

    def withdraw_catchup(self) -> list:
        return self._q.withdraw(CATCHUP)

    def withdraw(self, priority: float | None = None, ids=None) -> list[tuple]:
        """Waiting items taken out (priority None: every class, the best first; else that class only; ids: only the
        items with those ids, the hub's pool taking them, #927): [(priority, item, audio, channel, queued at)]. Nothing
        of them is said to on_drop: the caller hands them on (the station stopping: to the hub's pool, or saved for its
        next start; #549, #639 phase 2). One being transcribed now is not among them (current())."""
        got = self._q.withdraw_all(priority, None if ids is None else frozenset(ids))
        out = []
        for prio, item, audio, ch in got:
            out.append((prio, item, audio, ch if ch is not None else self._channels.get(id(item)),
                        self._queued.pop(id(item), None)))
            self._channels.pop(id(item), None)
        return out

    def behind_live(self) -> bool:
        """True when the oldest clip in a live class (URGENT, HIGH, LIVE; not LOW, CONTEXT / CONTEXT_FALLBACK, a re-run
        or the catch-up's) has waited more than BEHIND_S: fire traffic is behind (behind() counts the context classes
        too, which are behind most evenings). Thread-safe: what other threads read (the STT input's encoder pauses its
        normal and low work meanwhile)."""
        return self._q.behind_live()

    def current(self) -> tuple | None:
        """The item being transcribed now: (priority, item, audio, channel), None when whisper is idle."""
        cur = self._current
        return cur if cur is not None and self._working else None

    def stop(self, timeout: float = 0.0) -> tuple | None:
        """Stopping: nothing more is taken from the queue (what waits stays there: withdraw() it); the item being
        transcribed gets `timeout` seconds to finish. The one still running then, handed back: (priority, item, audio,
        channel), else None. (Its text, if whisper still gives it before the exit, is the same clip's: whoever has it
        then takes the first.)"""
        self._stopping = True
        end = time.monotonic() + max(0.0, timeout)
        while self.current() is not None and time.monotonic() < end:
            time.sleep(0.05)
        return self.current()

    def submit(self, item, audio: np.ndarray, priority: int = LIVE, channel: str | None = None,
               fallback: bool = False) -> bool:
        """Queue it. False: it was dropped at once (the queue full of better items): on_drop has it already.
        fallback: the hub asked for it because Amazon Transcribe couldn't (counted: the backlog's cause)."""
        self._queued[id(item)] = time.time()
        self._channels[id(item)] = channel
        return self._q.put((priority, None, item, audio, channel), fallback=fallback)

    def stats(self) -> dict:
        out = dict(self._q.stats(), working=self._working, last_error=self.last_error)
        took = list(self._took)
        if took:
            out["service_s"] = round(sum(s for _t, s in took) / len(took), 1)       # seconds per clip, lately
            now = time.time()
            out["out_h"] = round(sum(1 for t, _s in took if now - t <= 600) * 6) if len(took) >= 5 else None
        return out

    def _dropped(self, item, why: str) -> None:
        """on_drop on its own thread: never in the context of submit(), whose caller may hold its own locks."""
        self._queued.pop(id(item), None)
        self._channels.pop(id(item), None)
        self._drops.put((item, why))
        if self._drop_thread is None:
            self._drop_thread = threading.Thread(target=self._drop_loop, name="stt-drops", daemon=True)
            self._drop_thread.start()

    def _timing(self, item, prio, queued: float | None, began: float, seconds: float = 0.0) -> None:
        """Its wait in the queue and its run (#639: what the hub keeps with each transcript, and the station metrics'
        minute): on the item (stt_wait_s, stt_run_s, stt_class: sent with a transmission) and in `timed`."""
        done = time.time()
        wait = round(began - queued, 2) if queued is not None else None
        run = round(done - began, 2)
        self.timed.append((done, prio, wait, run, round(seconds, 2)))
        try:
            item.stt_wait_s, item.stt_run_s, item.stt_class = wait, run, CLASS_NAMES.get(prio, str(prio))
        except AttributeError:      # (an item that takes no attributes: the numbers are in `timed` all the same)
            pass

    @property
    def prompt(self) -> Callable[[object], str]:
        """whisper's prompt for an item (the function given), which also marks on the item whether it carried the
        clip's own time (stt_prompt_time: sent with a transmission; the hub's trailing-time check never counts such a
        run, sizeup/stt_time.py)."""
        return self._prompt_of

    @prompt.setter
    def prompt(self, fn: Callable[[object], str]) -> None:
        self._prompt_fn = fn

    def _prompt_of(self, item) -> str:
        prompt = self._prompt_fn(item)
        try:
            item.stt_prompt_time = stt_time.prompted(prompt, getattr(item, "end", None) or getattr(item, "start", None))
        except AttributeError:      # (an item that takes no attributes)
            pass
        return prompt

    def _drop_loop(self) -> None:
        while True:
            item, why = self._drops.get()
            try:
                self.on_drop(item, why)
            except Exception:  # the caller's trouble must not stop the next one
                pass

    def start(self) -> Transcriber:
        threading.Thread(target=self._run, name="stt", daemon=True).start()
        return self

    def _run(self) -> None:
        while True:
            self._working = False
            if self._stopping:                    # stopped for good (nothing restarts it): the thread ends, so it
                return                            # never keeps the app alive after its stop (#984)
            try:
                prio, _n, item, audio = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            if self._stopping:                    # (taken just as it stopped: back in, for withdraw())
                self._q.put((prio, None, item, audio, self._channels.get(id(item))))
                continue
            self._current = (prio, item, audio, self._channels.pop(id(item), None))
            self._prio, self._working = prio, True
            began = time.time()
            queued = self._queued.pop(id(item), None)
            # behind: a context talkgroup's clip gets one greedy pass (no temperature fallback), #300
            fast = {"fast": True} if prio in (LOW, *CONTEXT_CLASSES) and self._q.behind() else {}
            tries = 3
            try:
                prompt = self.prompt(item)
            except Exception as e:  # noqa: BLE001 - no prompt is better than no transcript
                self.last_error, prompt = f"prompt: {type(e).__name__}: {e}"[:160], ""
            if prio == CATCHUP:
                # a shed clip caught up: one greedy pass, one try, a short timeout, no backoff: never minutes of whisper
                fast, tries = {"fast": True, "timeout_s": CATCHUP_TIMEOUT_S}, 1
            for attempt in range(tries):
                try:
                    t0 = time.monotonic()
                    # No noise reduction for the model: on the FG1 bench it cut the whine 15 dB for listening
                    # but changed 1 of 4 real transcripts ("Testing one two" -> "Nothing wanted").
                    raw, conf = self.client.transcribe(radio_voice(audio, deemph=getattr(item, "fm", True), nr=False),
                                                      prompt, **fast)
                    self._took.append((time.time(), time.monotonic() - t0))
                    break
                except Exception as e:
                    self.last_error = f"{type(e).__name__}: {e}"[:160]
                    if tries > 1:
                        time.sleep(self.RETRY_S[attempt])
            else:
                item.status = "error"
                self.on_done(item)
                continue
            raw, status = judge(raw, len(audio) / 16000, getattr(item, "low_energy", False), prompt,
                                getattr(item, "vocab_v", ""))   # (vocab_v: a term list went in its prompt)
            self._timing(item, prio, queued, began, len(audio) / 16000)
            item.raw, item.confidence = raw, conf
            item.status = status                # last: a reader that sees "done" sees its text (and read_twice)
            self.on_done(item)
