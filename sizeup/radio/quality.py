"""How well a station heard each transmission (#1071 S1): a small `q` block on every recorded copy, so a hub that gets
the same transmission from two stations can keep the better one. Optional and additive: nothing on the station or the
hub acts on it yet (contracts/schemas/station-events.schema.json `q`).

Analog (FM traffic, paging, AM airband), from what the squelch already measured per 50 ms frame (Segment.qs: FM the
quieting under the idle hiss, AM the carrier over the noise floor, both dB) and the clip as demodulated:

    q20, q50          the 20th percentile and the median of the frames' level (a fade spoils words: the low tail)
    q_open, q_close   the median over the first / last 0.3 s; q_max the strongest frame
    hiss              the reference it is measured from: FM the idle hiss (relative dB), AM the floor (dBFS)
    quieted           the fraction of frames at or over the squelch's open level
    dropouts          the fraction of frames under its close level (the carrier gone inside the transmission)
    clip              the fraction of samples at or over CLIP_FS of full scale, before radio_voice sets the level
    vsnr              FM: the energy in the voice band (300-3000 Hz) over that in the hiss band (4-7.5 kHz) on the
                      carrier's frames, dB; AM: the voice's SNR as am.voice_snr_db measured it
    span              a page's part only: where it lies in the page's clip, s (a transmission's is its start and end)

P25, from trunk-recorder (its call JSON's freqList, or the per-transmission part's sidecar, #997): `err` and `spk` (its
voice-frame error and spike counts), `samples` (the part's, at 8 kHz), `freq` (Hz), `slot` (TDMA), `call_num`, `src`
(the radio ID the voice channel decoded; a talker named from a grant is not one), `sig` / `noise` (the call's, dB).

Never in a recording's way: the recording paths call the safe forms (segment_q, page_q, p25_q, part_stats), which
return None on any error (no `q`, the transmission recorded as before) and log the 1st, 10th and 100th error of each
kind. All of it is made on the segment's worker (FM) or in the AGC's deferred work (AM, radio/am.py), never on a reader
thread: the reader only keeps the per-frame levels it had already. Numbers are rounded (dB to 0.1, fractions to 0.001;
the clipped fraction to 0.0001: it is rare per sample), and a value that could not be measured is left out, never NaN."""
from __future__ import annotations

import math
import threading
from typing import Callable

import numpy as np

from sizeup.logerr import kind as errkind
from sizeup.radio.fm import FRAME, HF_BAND, LEVEL_FRAMES, RATE, VOICE_BAND

CLIP_FS = 0.98                 # a sample this close to full scale is clipped
LOG: Callable[[str], None] = print   # where an error is said (sizeup/app.py sets its own log)
_errors: dict[str, int] = {}
_errors_lock = threading.Lock()
FFT_ROWS = 256                 # frames per FFT block (vsnr): bounds the memory a long page takes

_F = np.fft.rfftfreq(FRAME, 1 / RATE)
_VB = (_F >= VOICE_BAND[0]) & (_F <= VOICE_BAND[1])
_HF = (_F >= HF_BAND[0]) & (_F <= HF_BAND[1])
_WIN = np.hanning(FRAME)


def _r1(x) -> float | None:
    return None if x is None or not math.isfinite(float(x)) else round(float(x), 1)


def _r3(x) -> float:
    return round(float(x), 3)


def _r4(x) -> float:
    return round(float(x), 4)


def _db(num: float, den: float) -> float | None:
    return 10 * math.log10(num / den) if num > 0 and den > 0 else None


def stats(seg) -> dict | None:
    """One segment's raw numbers (cached on it as seg.q_stats), from which blocks are made and pages' parts are summed:
    None when its squelch kept no per-frame levels (Segment.qs). FM: the clip and the band powers measured here (one
    windowed FFT per 50 ms frame); AM: what radio/am.py measured before its AGC (q_clip, snr_db)."""
    got = getattr(seg, "q_stats", None)
    if got is not None:
        return got
    qs = getattr(seg, "qs", None)
    levels = getattr(seg, "q_levels", None)
    if qs is None or not len(qs) or levels is None:
        return None
    qs = np.asarray(qs, np.float64)
    open_db, close_db = float(levels[0]), float(levels[1])
    am = getattr(seg, "q_clip", None) is not None
    st = {"qs": qs, "open": open_db, "close": close_db, "hiss": getattr(seg, "hiss_db", None),
          "dur": float(seg.end - seg.start)}
    if am:
        st.update(clip=float(seg.q_clip), vsnr=getattr(seg, "snr_db", None), vb=0.0, hf=0.0, am=True)
    else:
        x = np.asarray(seg.audio, np.float64) if seg.audio is not None else np.zeros(0)
        st.update(clip=float(np.count_nonzero(np.abs(x) >= CLIP_FS)) / len(x) if len(x) else 0.0, am=False)
        n = min(len(qs), len(x) // FRAME)
        vb = hf = 0.0
        on = qs[:n] >= close_db
        for a in range(0, n, FFT_ROWS):
            b = min(n, a + FFT_ROWS)
            m = on[a:b]
            if not m.any():
                continue
            rows = x[a * FRAME:b * FRAME].reshape(b - a, FRAME)[m]
            s = np.abs(np.fft.rfft(rows * _WIN, axis=1)) ** 2
            vb += float(s[:, _VB].sum())
            hf += float(s[:, _HF].sum())
        st.update(vb=vb, hf=hf, vsnr=_db(vb, hf))
    try:
        seg.q_stats = st
    except AttributeError:
        pass
    return st


def _block(qs: np.ndarray, open_db: float, close_db: float, clip: float, vsnr, hiss=None) -> dict:
    q = {"q20": _r1(np.percentile(qs, 20)), "q50": _r1(np.median(qs)),
         "q_open": _r1(np.median(qs[:LEVEL_FRAMES])), "q_close": _r1(np.median(qs[-LEVEL_FRAMES:])),
         "q_max": _r1(np.max(qs)), "hiss": _r1(hiss),
         "quieted": _r3(np.count_nonzero(qs >= open_db) / len(qs)),
         "dropouts": _r3(np.count_nonzero(qs < close_db) / len(qs)),
         "clip": _r4(clip), "vsnr": _r1(vsnr)}
    return {k: v for k, v in q.items() if v is not None}


def block(seg) -> dict | None:
    """The `q` block of one FM or AM transmission (module doc), or None without the squelch's levels."""
    st = stats(seg)
    if st is None:
        return None
    return _block(st["qs"], st["open"], st["close"], st["clip"], st["vsnr"], st["hiss"])


def page_block(page) -> dict | None:
    """A page's `q` (module doc): over all its parts' frames together (a page joined after a fade, PageHold), and with
    more than one part each part's own block and span in `parts`. None when no part has the squelch's levels."""
    parts = [(p, p.get("q_stats")) for p in getattr(page, "parts", None) or []]
    if not parts or any(st is None for _p, st in parts):
        return None
    sts = [st for _p, st in parts]
    qs = np.concatenate([st["qs"] for st in sts])
    n = sum(st["dur"] for st in sts) or 1.0
    clip = sum(st["clip"] * st["dur"] for st in sts) / n
    vb, hf = sum(st["vb"] for st in sts), sum(st["hf"] for st in sts)
    vsnr = sts[-1]["vsnr"] if sts[-1]["am"] else _db(vb, hf)
    q = _block(qs, sts[-1]["open"], sts[-1]["close"], clip, vsnr, sts[-1]["hiss"])
    if len(parts) > 1:
        q["parts"] = []
        for p, st in parts:
            one = _block(st["qs"], st["open"], st["close"], st["clip"], st["vsnr"])
            one["span"] = [round(max(0.0, p["start"] - page.start), 2), round(max(0.0, p["end"] - page.start), 2)]
            q["parts"].append(one)
    return q


def p25_block(turns, call) -> dict | None:
    """The `q` of one P25 piece (module doc): the turns it holds (a fragment merged into it adds its counts) and the
    call's own numbers. None when there is nothing (no turn)."""
    turns = [t for t in turns if t is not None]
    if not turns:
        return None
    q: dict = {"err": int(sum(int(t.errors or 0) for t in turns)),
               "spk": int(sum(int(getattr(t, "spikes", 0) or 0) for t in turns))}
    samples = [getattr(t, "samples", None) for t in turns]
    if all(isinstance(s, int) for s in samples):
        q["samples"] = int(sum(samples))
    freq = next((getattr(t, "freq", None) for t in turns if getattr(t, "freq", None)), None) or getattr(call, "freq", None)
    if freq:
        q["freq"] = int(round(float(freq)))
    if getattr(call, "slot", None) is not None:
        q["slot"] = int(call.slot)
    if getattr(call, "call_num", None) is not None:
        q["call_num"] = int(call.call_num)
    src = next((t.src for t in turns if t.src and t.via == "srclist"), "")
    if src.isdigit():
        q["src"] = int(src)
    for k, attr in (("sig", "signal"), ("noise", "noise")):
        v = _r1(getattr(call, attr, None))
        if v is not None:
            q[k] = v
    return q


# -- the forms the recording paths call: never raise ---------------------------------------------------------------------

def _safe(kind: str, fn, *args):
    """fn(*args), or None when it raises: the copy goes without `q` (or a page part without its numbers), recorded as
    before. The 1st, 10th and 100th error of each kind are logged."""
    try:
        return fn(*args)
    except Exception as e:  # noqa: BLE001 - a quality number never stops a recording
        with _errors_lock:
            n = _errors[kind] = _errors.get(kind, 0) + 1
        if n in (1, 10, 100):
            try:
                LOG(f"quality ({kind}): not measured ({n} so far): {errkind(e)}")
            except Exception:  # noqa: BLE001
                pass
        return None


def segment_q(seg, kind: str = "fm") -> dict | None:
    """block(seg) that never raises (kind: fm | airband, for the log)."""
    return _safe(kind, block, seg)


def part_stats(seg) -> dict | None:
    """stats(seg) for a page's part (radio/page.py), never raising."""
    return _safe("page", stats, seg)


def page_q(page) -> dict | None:
    """page_block(page) that never raises."""
    return _safe("page", page_block, page)


def p25_q(turns, call) -> dict | None:
    """p25_block(turns, call) that never raises."""
    return _safe("p25", p25_block, turns, call)


def errors() -> dict[str, int]:
    """The errors so far, by kind."""
    with _errors_lock:
        return dict(_errors)
