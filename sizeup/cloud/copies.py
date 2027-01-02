"""Which station hears a channel better (#1071 H5a): pairs the stations' copies of one transmission and scores each.
It only measures. Nothing on the hub acts on it.

    note()      the ingest path hands over each event: a bounded queue, nothing else; a worker thread ("copies") does the rest
    best()      the station that receives a channel better, or None and why not
    report()    the rows for an admin's table

Channel keys: fm:<label>, airband:<label>, p25:<system>:<talkgroup>, compared exactly (two labels that only look alike
are two channels: report() says when a key exists on one station only).

Pairing (times are hub time: the event's + the station's skew). A pair of copies is looked at when their starts are
within TOL of each other, or one lies at least half inside the other (one station's one transmission may be another's
two). What settles it, in order:
    the same tone pair at the same moment (a page); the same radio id, start and length: the same, no audio needed
    else the audio: correlated over up to 4 windows of 2 s, which must agree on the lag. r >= MIN_R, or STRONG_R when
    the ids or tones differ, the clip is short, or only one lies inside the other
    no audio on one: the times alone, and only with both clocks good
A group (one transmission) closes WAIT_S after its end, on the hub's clock: a transmission comes with its text, so its
copies can be a minute apart.

A miss is counted only when all of this is known, MISS_S after the group closed; anything else is "unsure":
    another station heard a real transmission: page tones, or its words came (the event's own, a retext / page_text, or
    texted()), or a radio id; loud and long enough. Speech-to-text that found no words: noise, nobody's miss
    running(station, key) said True without a break from RUN_MARGIN_S before it to as long after (sampled every
    RUN_EVERY_S), and it began at least START_S after this process did
    the clocks of both were good when its group closed and still are
    nothing the station sent lies over it, and no event of its on that channel was lost round then
A copy that comes later still takes its miss back.
Without speech-to-text on a channel only page tones and radio ids say what was real: a level alone doesn't (one station's
own interference quiets the receiver too), so its misses stay unsure and best() says "no text".

Scores (higher is better), from the event's `q`; a copy without it counts as heard, never as better or worse:
    fm       q20 + 0.5 (q50 - q20) - 15 dropouts - 30 clip - 10 (1 - coverage)                  dB over its own hiss
    airband  carrier + 0.5 snr - 10 (1 - coverage), a weak one - 10                             dB over its own floor
    p25      -(err + 0.5 spk) / voice seconds - 5 (1 - coverage) - 2 without a radio id         errors/s
A number only some of the copies have is left out for all of them.

Audio is held in memory only (HOLD_BYTES, 60 s a clip, as 8 kHz), until its group closes. CPU (measured on a Mac):
16 ms to prepare a 60 s clip, once, and 10-20 ms a pair (4 windows whatever the length); in all at most CPU_SHARE of
one core over time, past which pairs go by their keys. Kept: one small row per channel, station and hour (hub.sqlite station_copies, KEEP_H)
with counts and histograms: no ids, no words, no radio ids."""

from __future__ import annotations

import io
import json
import math
import re
import sqlite3
import threading
import time
import wave
from collections import Counter, OrderedDict, deque
from pathlib import Path
from typing import Callable, Iterable

import numpy as np

from sizeup.logerr import kind as errkind
from sizeup.radio.liveab import align
from sizeup.sourcekeys import COUNTY

KINDS = frozenset(("traffic", "page"))
TEXTS = frozenset(("page_text", "retext"))
Q = ("q20", "q50", "dropouts", "clip", "vsnr", "err", "spk", "samples", "src")
WORDS = "words"                 # the queue's own kind: what speech-to-text made of a clip
QUEUE_N = 1000                  # events waiting for the worker ...
QUEUE_BYTES = 16 << 20          # ... and their audio: past it the oldest audio goes, past QUEUE_N the oldest event
HOLD_BYTES = 24 << 20           # audio of the open groups (8 kHz, 16-bit): past it the oldest copies lose theirs
OPEN_N = 2000                   # copies in open groups
KEYS_N = 1000                   # channels kept
WAIT_S = 120.0                  # a group closes this long after its end
MISS_S = 600.0                  # ... and a miss is counted this long after it (a station catching up)
RUN_EVERY_S, RUN_MARGIN_S, RUN_GAP_S = 10.0, 30.0, 30.0   # running() asked this often; True this long round a miss
START_S = 120.0                 # a transmission from before this long after the start is nobody's miss
STOP_S = 1.0
AHEAD_S = 60.0                  # an event that ends this far ahead of now is refused
BACK_N = 5000                   # counted misses a late copy can still take back
KEEP_H = 7 * 24
FLUSH_S = 300.0

TOL = {"fm": 1.0, "airband": 1.0, "p25": 1.5}   # starts this close, s (p25: a call cut afterwards, its times rounded)
TOL_PAGE = 2.0
TOL_PER_TX = 0.75               # ... p25 handed over transmission by transmission
TOL_MORE = 2.0                  # ... and widened by the clocks' error, at most this
MIN_R, STRONG_R = 0.4, 0.5
WIDE_S = 6.0                    # a copy left alone is tried once against other lone ones this far off (a wrong clock)
OUT = 8000
MAX_AUDIO_S = 60
REACH_S = 1.2                   # the correlation's reach round the expected lag
WIN = 2 * OUT                   # one window (longer ones lose to the dongles' different sample clocks)
WINS = 4
LAG_AGREE = OUT // 100          # windows of one transmission agree on the lag within 10 ms
CPU_SHARE, CPU_BURST_S = 0.03, 5.0

CLOCK_OK_S = 0.1                # clock error up to this: the times alone may settle a pair
CLOCK_BAD_S = 1.0               # past this: no miss is counted, and best() is None
SKEW_KEEP_S = WAIT_S + MISS_S + 180.0

SAME = {"fm": 1.0, "airband": 1.0, "p25": 0.5}          # scores this close are the same
MARGIN = {"fm": 3.0, "airband": 2.0, "p25": 0.5}        # best(): the lead it takes (p25: and 25 % fewer errors)
MISS_COST = {"fm": 20.0, "airband": 20.0, "p25": 10.0}  # a missed transmission in a lead
SURE = 5.0                      # ... and this many standard errors: with 3, equal stations differed by chance
MIN_N, MIN_SPAN_S = 10, 300.0   # ... over at least this many transmissions and this long
WINDOW_N = 60                   # best() looks back hour by hour until it has this many
HOLDS = (300.0, 600.0, 1800.0)  # a challenger leads this long before it takes over: after 0, 1, 2+ changes in ...
FLAP_S = 6 * 3600.0
STEP = {"d": 0.5, "v": 0.5, "t": 0.5, "o": 0.1, "r": 0.05}   # histogram bins: score difference, score, arrival, start, r
LIMIT = {"d": 40.0, "v": 80.0, "t": 120.0, "o": 10.0, "r": 1.0}

TABLE = "station_copies"
BEST_KEY = "station_copies_best"
SCHEMA = (f"CREATE TABLE IF NOT EXISTS {TABLE} (key TEXT NOT NULL, station TEXT NOT NULL, hour INTEGER NOT NULL, "
          "doc TEXT NOT NULL, PRIMARY KEY (key, station, hour)) WITHOUT ROWID")


def _num(x) -> float | None:
    try:
        return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) else None
    except OverflowError:
        return None


def _words(status, text) -> bool | None:
    """Did speech-to-text find words: None while it is not done with it."""
    if status == "no_speech":
        return False
    return bool(isinstance(text, str) and text.strip()) if status == "done" else None


# -- one copy ----------------------------------------------------------------------------------------------------------

class _Copy:
    __slots__ = ("station", "key", "path", "page", "start", "end", "err", "came", "tones", "ids", "per_tx", "nums",
                 "cid", "loud", "words", "raw", "sig", "size", "group")

    @property
    def dur(self) -> float:
        return max(0.05, self.end - self.start)


def channel_key(kind: str, d: dict) -> str:
    """The channel a page or a transmission was on (module doc). ValueError when the event does not say."""
    if kind == "page":
        name, path = d.get("label"), "fm"
    else:
        tg = d.get("talkgroup")
        if tg is not None:
            system = d.get("system") or COUNTY
            if isinstance(tg, bool) or not isinstance(tg, int) or not isinstance(system, str) or len(system) > 40:
                raise ValueError("talkgroup")
            return f"p25:{system}:{tg}"
        air = d.get("mhz") is not None or d.get("carrier_db") is not None or d.get("fm") is False
        name, path = d.get("source"), "airband" if air else "fm"
    if not isinstance(name, str) or not name or len(name) > 80:
        raise ValueError("label")
    return f"{path}:{name}"


def _channel(kind: str, d) -> str | None:
    """channel_key(), None when it does not say."""
    try:
        return channel_key(kind, d)
    except (ValueError, AttributeError):
        return None


def _slim(d: dict) -> dict:
    """What is read of an event, and no more of it: what waits is bounded whatever a station sends."""
    def text(k: str, most: int):
        v = d.get(k)
        return v[:most] if isinstance(v, str) else None
    out = {k: _num(d.get(k)) for k in ("start", "end", "mhz", "carrier_db", "snr_db", "quieting_db")}
    out.update({k: d[k] for k in ("fm", "low_energy") if isinstance(d.get(k), bool)})
    out.update({k: text(k, n) for k, n in (("label", 81), ("source", 81), ("radio_id", 300), ("status", 40), ("model", 40))})
    out["id"] = _id(d.get("id"))
    said = next((v for v in (d.get("raw"), d.get("text")) if v), None)
    out["text"] = said.strip()[:1] if isinstance(said, str) else None
    tg, system = d.get("talkgroup"), d.get("system")
    out["talkgroup"] = tg if tg is None or type(tg) is int and abs(tg) < 1 << 40 else True      # (True: refused as unreadable)
    out["system"] = system[:41] if isinstance(system, str) else True if system else None
    q, tones = d.get("q"), d.get("tones")
    out["q"] = {k: _num(q.get(k)) for k in Q} if isinstance(q, dict) else None
    out["tones"] = [{k: _num(t.get(k)) for k in ("a_hz", "b_hz", "start")} for t in tones[:50] if isinstance(t, dict)] \
        if isinstance(tones, list) else None
    return out


def _id(v) -> str | None:
    return v if isinstance(v, str) and len(v) <= 200 else None


def _read(station: str, kind: str, d: dict, audio, skew: float, now: float) -> _Copy:
    c = _Copy()
    start, end, skew = _num(d.get("start")), _num(d.get("end")), _num(skew)
    if start is None or end is None or skew is None or not 0 <= end - start <= 3600:
        raise ValueError("times")
    c.station, c.key, c.page = station, channel_key(kind, d), kind == "page"
    c.path = c.key.split(":", 1)[0]
    c.start, c.end, c.came, c.err = start + skew, end + skew, now, 0.0
    c.raw = bytes(audio) if isinstance(audio, (bytes, bytearray)) and audio else None
    c.sig, c.size, c.group = None, len(c.raw or b""), None
    q = d.get("q") if isinstance(d.get("q"), dict) else {}
    c.tones = []
    for t in d.get("tones") if isinstance(d.get("tones"), list) else ():
        if isinstance(t, dict) and (a := _num(t.get("a_hz"))) is not None:
            c.tones.append((a, _num(t.get("b_hz")), c.start + (_num(t.get("start")) or 0.0)))
    c.ids = {x for x in re.split(r"[,\s]+", d["radio_id"]) if x} if isinstance(d.get("radio_id"), str) else set()
    src = _num(q.get("src"))
    if src:
        c.ids.add(str(int(src)))
    c.per_tx = c.path == "p25" and _num(q.get("samples")) is not None
    n = {k: _num(q.get(k)) for k in Q if k != "src"}
    n["src"] = bool(src)
    c.cid = d["id"] if isinstance(d.get("id"), str) else ""
    c.words = _words(d.get("status"), d.get("raw") or d.get("text"))
    loud = d.get("low_energy") is not True and c.dur >= 1.0     # (enough of it to take the words' word)
    if c.path == "airband":
        n["carrier"] = _num(d.get("carrier_db")) if _num(d.get("carrier_db")) is not None else n["q50"]
        n["snr"] = _num(d.get("snr_db")) if _num(d.get("snr_db")) is not None else n["vsnr"]
        n["weak"] = (n["carrier"] is not None and n["carrier"] < 3.0) or str(d.get("model") or "").startswith("weak signal")
        loud = loud and not n["weak"] and (n["carrier"] is None or n["carrier"] >= 6.0)
    elif c.path == "fm":
        level = n["q50"] if n["q50"] is not None else _num(d.get("quieting_db"))
        loud = loud and (level is None or level >= 10.0)
    c.nums, c.loud = n, loud
    return c


def scores(path: str, stations: dict[str, tuple[list[tuple[dict, float]], float]]) -> dict[str, float]:
    """{station: score} (module doc) for one transmission, higher is better: stations = {id: ([(a piece's numbers, its
    seconds)], coverage 0-1)}. A station one of whose pieces was not measured is left out; a number that only some of
    the others have counts for none."""
    need = {"fm": "q50", "airband": "carrier", "p25": "err"}[path]
    who = {s: v for s, v in stations.items() if v[0] and all(n.get(need) is not None for n, _d in v[0])}
    every = [n for v in who.values() for n, _d in v[0]]

    def all_have(k: str) -> bool:
        return bool(every) and all(n.get(k) is not None for n in every)

    out = {}
    if path == "p25":
        by_samples = all_have("samples") and all(n["samples"] > 0 for n in every)
        spikes = all_have("spk")
        for s, (pieces, cov) in who.items():
            errs = sum(n["err"] + (0.5 * n["spk"] if spikes else 0.0) for n, _d in pieces)
            secs = sum(n["samples"] / OUT if by_samples else d for n, d in pieces)
            out[s] = -errs / max(0.1, secs) - 5 * (1 - cov) - (0 if any(n.get("src") for n, _d in pieces) else 2)
        return out
    low, drop, clip, snr = all_have("q20"), all_have("dropouts"), all_have("clip"), all_have("snr")
    for s, (pieces, cov) in who.items():
        total = 0.0
        for n, d in pieces:
            if path == "fm":
                v = n["q20"] + 0.5 * (n["q50"] - n["q20"]) if low else n["q50"]
                v -= (15 * n["dropouts"] if drop else 0) + (30 * n["clip"] if clip else 0)
            else:
                v = n["carrier"] + (0.5 * n["snr"] if snr else 0) - (10 if n.get("weak") else 0)
            total += v * d
        out[s] = total / sum(d for _n, d in pieces) - 10 * (1 - cov)
    return out


# -- the audio ---------------------------------------------------------------------------------------------------------

def signal(wav: bytes) -> np.ndarray | None:
    """A clip as 8 kHz int16, 300-3000 Hz, its first MAX_AUDIO_S; None when it can't be read."""
    try:
        with wave.open(io.BytesIO(wav)) as w:
            rate, ch = w.getframerate(), w.getnchannels()
            if w.getsampwidth() != 2 or not 8000 <= rate <= 48000 or rate % 4 or not 1 <= ch <= 2:
                return None
            x = np.frombuffer(w.readframes(rate * MAX_AUDIO_S), "<i2")
    except (wave.Error, EOFError, ValueError):
        return None
    x = x[:len(x) // ch * ch].reshape(-1, ch)[:, 0].astype(np.float32)
    if len(x) < rate // 4:
        return None
    k = -(-len(x) // (rate // 4))                   # quarter seconds: a length that divides well at both rates
    s = np.fft.rfft(x, k * (rate // 4))
    f = np.arange(len(s)) * (4.0 / k)
    s[(f < 300) | (f > 3000)] = 0
    m = k * (OUT // 4)
    y = np.fft.irfft(s[:m // 2 + 1], m)[:len(x) * OUT // rate]
    peak = float(np.max(np.abs(y))) if len(y) else 0.0
    return (y * (30000 / peak)).astype(np.int16) if peak > 0 else None


def correlate(x: np.ndarray, y: np.ndarray, at: float, reach_s: float = REACH_S, wins: int = WINS) -> tuple[float, float]:
    """(r, dt) of the shorter y in x: y is expected to begin `at` seconds into x and does begin at + dt. r is the mean
    of its loudest windows' own correlations, a window that disagrees on the lag counting 0."""
    starts = list(range(0, max(1, len(y) - WIN // 2), WIN))
    if len(starts) > wins:
        energy = [float(np.mean(y[o:o + WIN].astype(np.float32) ** 2)) for o in starts]
        starts = [starts[i] for i in np.argsort(energy)[::-1][:wins]]
    reach, first = int(reach_s * OUT), int(round(at * OUT))
    rng = np.random.default_rng(1)
    got = []
    for o in starts:
        w = y[o:o + WIN].astype(np.float64)
        rms = math.sqrt(float(np.mean(w ** 2)))
        if rms <= 0:
            got.append((0, 0.0))
            continue
        seg = rng.standard_normal(len(w) + 2 * reach) * rms * 1e-3       # (past x's ends: next to nothing, never zero)
        lo = first + o - reach
        a, b = max(0, lo), min(len(x), lo + len(seg))
        if b > a:
            seg[a - lo:b - lo] += x[a:b]
        lag, r = align(seg, w, reach, reach)
        got.append((lag - reach, r))
    top = max(got, key=lambda g: g[1])
    return sum(r for lag, r in got if abs(lag - top[0]) <= LAG_AGREE) / len(got), top[0] / OUT


# -- one channel, station and hour ---------------------------------------------------------------------------------------
# h heard, p in a pair, x alone and a real transmission, m missed, a heard what another missed, b/w/s better, worse,
# same, u unsure; d v t o r histograms
# (STEP); t0, t1 the first and last outcome (better, worse, same, missed, alone)

# ... and by the other station: "d|<station>" the difference from that one, "m|<station>" missed while that one heard it;
# n: of u, those no text came for; "n|<station>" misses but for that: that one heard it, loud enough, and has no text

def _add(b: dict, name: str, value: float) -> None:
    what = name[0]
    value = max(-LIMIT[what], min(LIMIT[what], value))
    h = b.setdefault(name, {})
    k = str(round(value / STEP[what]))
    h[k] = h.get(k, 0) + 1


def _median(b: dict, name: str) -> float | None:
    rows = sorted((int(k), n) for k, n in (b.get(name) or {}).items())
    total, seen = sum(n for _k, n in rows), 0
    for i, (k, n) in enumerate(rows):
        seen += n
        if seen * 2 > total:
            return round(k * STEP[name[0]], 2)
        if seen * 2 == total:
            return round((k + rows[i + 1][0]) / 2 * STEP[name[0]], 2)
    return None


def _merge(into: dict, b: dict) -> dict:
    for k, v in b.items():
        if isinstance(v, dict):
            h = into.setdefault(k, {})
            for i, n in v.items():
                h[i] = h.get(i, 0) + n
        elif k == "t0":
            into[k] = min(into.get(k, v), v)
        elif k == "t1":
            into[k] = max(into.get(k, v), v)
        else:
            into[k] = into.get(k, 0) + v
    return into


def _versus(win: dict[str, dict], s: str, o: str, path: str) -> tuple[float, float, int]:
    """(s's lead over o, its standard error, transmissions): their differences, and the misses of either that the other
    heard, at their cost. What only o heard and no text came for counts against s: with text for s's clips alone, o's
    misses are known and s's are not."""
    cost, name = MISS_COST.get(path, 20.0), f"d|{o}"
    rows = [(int(k) * STEP["d"], n) for k, n in (win[s].get(name) or {}).items()]
    cmp_ = sum(n for _v, n in rows)
    won, lost = win[o].get(f"m|{s}", 0), win[s].get(f"m|{o}", 0) + win[s].get(f"n|{o}", 0)
    rows += [(cost, won), (-cost, lost)]
    n = cmp_ + won + lost
    if n < 2:
        return 0.0, math.inf, n
    mean = sum(v * k for v, k in rows) / n
    return (((_median(win[s], name) or 0.0) * cmp_ + cost * (won - lost)) / n,
            math.sqrt(sum(k * (v - mean) ** 2 for v, k in rows) / (n - 1) / n), n)


def _margin(win: dict[str, dict], o: str, path: str) -> float:
    """The lead it takes over o, however sure."""
    m = MARGIN.get(path, 3.0)
    return max(m, 0.25 * abs(_median(win[o], "v") or 0.0)) if path == "p25" else m


def _outcomes(b: dict) -> int:
    return sum(b.get(k, 0) for k in "bwsma")


class _Group:
    __slots__ = ("copies", "edges", "probed")

    def __init__(self, c: _Copy):
        self.copies, self.edges, self.probed = [c], [], False


class _Due:
    """A closed group one or more stations did not send: judged at `when`. missed, alone: whom it was counted for."""
    __slots__ = ("when", "key", "start", "end", "gone", "heard", "copies", "bad", "missed", "alone", "mute")


class Copies:
    """See the module's doc. mdb: the hub's MonitorDb, or a path for a file of its own.

    running(station, key): would a transmission on that channel now reach the hub from that station, soon? True only when
    that is known. It must be False or None while the channel's Record is off, the station is unheard, its receiver is
    down or held, or its outbox is behind. Asked on the worker thread only, every RUN_EVERY_S for every channel and
    station; it must not wait on the hub's ingest lock. Without it no miss is counted.
    stations(): every station the hub knows (the same thread and rule), so one that sends nothing at all is seen to miss;
    without it, those that sent something. thread False: the owner calls step() (tests)."""

    def __init__(self, mdb, log: Callable[[str], None] = print, clock: Callable[[], float] = time.time,
                 running: Callable[[str, str], bool | None] | None = None,
                 stations: Callable[[], Iterable[str]] | None = None, thread: bool = True):
        self._own = isinstance(mdb, (str, Path))
        if self._own:
            from sizeup.cloud.hubstore import MonitorDb
            mdb = MonitorDb(mdb)
        self.mdb, self.log, self.clock, self.running, self.stations = mdb, log, clock, running, stations
        self._q: deque = deque()                    # (_qlock: held for a few operations only)
        self._q_bytes = 0
        self._qlock = threading.Lock()
        self._wake = threading.Event()
        self._stopping = False
        self._q_audio: deque = deque()              # ... its items that carry audio
        self._dropped = self._bad_notes = self._stripped = 0
        self._lost: dict[tuple, list[float]] = {}   # (station, channel | None) -> from when to when those dropped were
        # the worker's own
        self._open: dict[str, list[_Group]] = {}
        self._recent: dict[str, deque] = {}         # key -> (station, start, end, slack) of the last MISS_S and more
        self._due: deque[_Due] = deque()
        self._back: dict[str, deque[_Due]] = {}     # key -> the misses counted, for a late copy to take back
        self._said: OrderedDict = OrderedDict()     # clip id -> did it have words (None: the engines disagree)
        self._blind: OrderedDict = OrderedDict()    # (station, channel | None: any) -> [[from, to, noted]]: events lost
        self._keys: OrderedDict = OrderedDict()     # the channels running() is asked about
        self._runs: dict[tuple[str, str], deque] = {}   # (station, key) -> [from, to] while running() said True
        self._names: set[str] = set()
        self._asked = -math.inf
        self._touched: set[str] = set()
        self._ids: OrderedDict = OrderedDict()
        self._held: deque[_Copy] = deque()          # the copies with audio, oldest first
        self._held_bytes = 0
        self._skews: dict[str, deque] = {}
        self._offs: dict[str, deque] = {}
        self._cpu, self._cpu_at = CPU_BURST_S, None
        self._began = clock()
        self._hour: Counter = Counter()
        self._logged = self._flushed = self._began
        self._load_tries = 0
        # shared with best() and report() (_lock: never held over a correlation or the database)
        self._lock = threading.Lock()
        self._loaded = False
        self._rows: dict[tuple[str, str], dict[int, dict | str]] = {}   # hour -> its numbers (as JSON once written)
        self._dirty: set[tuple[str, str, int]] = set()
        self._best: dict[str, dict] = {}            # key -> {"best", "changes": [t]}
        self._best_dirty = False
        self._lead: dict[str, tuple[str, float]] = {}   # key -> the challenger, since when
        self._seen: dict[str, float] = {}
        self._on: dict[tuple[str, str], bool | None] = {}   # running()'s last answers
        self._primary = ""
        self._clocks: dict[str, tuple[float, str]] = {}  # station -> (error, why it is off or "")
        self._thread = threading.Thread(target=self._run, name="copies", daemon=True) if thread else None
        if self._thread is not None:
            self._thread.start()

    # -- the ingest path ---------------------------------------------------------------------------------------------

    def note(self, station: str, primary: bool, kind: str, data: dict, audio: bytes | None, skew: float,
             now: float) -> None:
        """One event as it came. Queued, never more; never raises."""
        try:
            if kind in KINDS:
                self._put([station, primary, kind, _slim(data), audio, skew, now, len(audio) if audio else 0])
            elif kind in TEXTS:
                said = _words(data.get("status", "done"), data.get("raw") if kind == "page_text" else data.get("text"))
                self._put([station, primary, WORDS, (_id(data.get("id")), said), None, 0.0, now, 0])
        except Exception:  # noqa: BLE001 - a measurement: never in the way of an event
            self._bad_notes += 1

    def texted(self, id: str, status: str, words: bool) -> None:
        """The hub's own speech-to-text (its pool, Amazon Transcribe) is done with a clip: `status` as on the row, words:
        did it find any. Queued like note(); never raises. Without it such a clip is nobody's miss."""
        try:
            self._put([None, False, WORDS, (_id(id), _words(status, "x" if words else "")), None, 0.0, 0.0, 0])
        except Exception:  # noqa: BLE001
            self._bad_notes += 1

    def _put(self, item: list) -> None:
        with self._qlock:
            self._q.append(item)
            if item[7]:
                self._q_audio.append(item)
                self._q_bytes += item[7]
                while self._q_bytes > QUEUE_BYTES and self._q_audio:
                    old = self._q_audio.popleft()
                    self._q_bytes -= old[7]
                    old[4], old[7] = None, 0
                    self._stripped += 1
            if len(self._q) > QUEUE_N:
                self._forget(self._pop())
        if not self._wake.is_set():
            self._wake.set()

    def _pop(self) -> list:
        """(_qlock held)"""
        item = self._q.popleft()
        if item[7]:
            self._q_audio.popleft()                     # (the queue's order: the first with audio)
            self._q_bytes -= item[7]
        return item

    def _forget(self, item: list) -> None:
        """(_qlock held) An event let go unread: no miss of its station is counted round it, on its channel."""
        self._dropped += 1
        if item[2] == WORDS:
            return                                      # (its clip stays without words: unsure)
        start, end, skew = _num(item[3].get("start")), _num(item[3].get("end")), _num(item[5])
        if start is None or end is None or skew is None:
            start, end, skew = item[6] - WAIT_S, item[6], 0.0
        who = item[0], _channel(item[2], item[3])
        lo, hi = self._lost.get(who, (math.inf, -math.inf))
        self._lost[who] = [min(lo, start + skew), max(hi, end + skew)]

    def _blinded(self, who: tuple, a: float, b: float, now: float) -> None:
        """An event of this station (and channel, None: not known which) from a-b isn't there."""
        spans = self._blind.setdefault(who, [])
        self._blind.move_to_end(who)
        if spans and a <= spans[-1][1] and b >= spans[-1][0]:
            spans[-1] = [min(a, spans[-1][0]), max(b, spans[-1][1]), now]
        else:
            spans.append([a, b, now])
        del spans[:-50]
        while len(self._blind) > 2 * KEYS_N:
            self._blind.popitem(last=False)

    def _was_blind(self, station: str, key: str, start: float, end: float) -> bool:
        return any(min(end, b) >= max(start, a) - 1.0 for who in ((station, key), (station, None))
                   for a, b, _t in self._blind.get(who, ()))

    def stop(self) -> None:
        """What was counted is written; the thread ends."""
        self._stopping = True
        self._wake.set()
        if self._thread is not None:
            self._thread.join(STOP_S)                   # (held up longer: it still writes them when it gets there)
        else:
            self._flush(self.clock())
        if self._own and (self._thread is None or not self._thread.is_alive()):
            self.mdb.db.close()

    # -- the worker --------------------------------------------------------------------------------------------------

    def _run(self) -> None:
        while not self._stopping:
            self._wake.wait(5.0)
            self._wake.clear()
            try:
                self.step()
            except Exception as e:  # noqa: BLE001 - said, and on with the next
                self._hour["errors"] += 1
                if self._hour["errors"] <= 3:
                    self.log(f"copies: {errkind(e)}")
                time.sleep(0.5)
        self._flush(self.clock())

    def step(self, now: float | None = None) -> None:
        """One round of the worker: the queue, what is due, the database, the hour's line."""
        now = self.clock() if now is None else now
        if not self._loaded and not self._load(now):
            return
        self._ask_running(now)
        while True:
            with self._qlock:
                lost, self._lost = self._lost, {}
                item = self._pop() if self._q else None
            for who, span in lost.items():
                self._blinded(who, *span, now)
            if item is None:
                break
            try:
                self._take(*item[:7])
            except Exception as e:  # noqa: BLE001 - one event of a shape not known
                self._hour["malformed"] += 1
                self._blinded((item[0], _channel(item[2], item[3])), now - WAIT_S, now, now)   # (from when isn't known)
                if not isinstance(e, ValueError) and self._hour["malformed"] <= 3:
                    self.log(f"copies: an event not read: {errkind(e)}")
            del item
            if self._stopping:
                return                                  # (what still waits is not counted)
        self._close_ripe(now)
        self._count_misses(now)
        touched, self._touched = self._touched, set()
        for key in touched:
            self._decide(key, now)
        if now - self._flushed >= FLUSH_S or now < self._flushed:
            self._flush(now)
        if now - self._logged >= 3600 or now < self._logged:
            self._say(now)

    def _take(self, station, primary, kind, d, audio, skew, now) -> None:
        if kind == WORDS:
            self._heard_words(*d)
            return
        if not isinstance(station, str) or not station or len(station) > 80 or _num(now) is None:
            raise ValueError("station")
        with self._lock:
            self._seen[station] = now
            if primary:
                self._primary = station
        c = _read(station, kind, d, audio, skew, now)
        if c.end > now + AHEAD_S:
            self._clock(station, skew, c.end - now, now)        # (its clock, for the next SKEW_KEEP_S)
            self._hour["ahead"] += 1
            raise ValueError("ahead of now")
        cid = d.get("id")
        if isinstance(cid, str) and cid:
            if (station, cid) in self._ids:
                return                                  # (sent again)
            self._ids[(station, cid)] = None
            while len(self._ids) > 5000:
                self._ids.popitem(last=False)
        self._hour["copies"] += 1
        self._keys[c.key] = None
        self._keys.move_to_end(c.key)
        while len(self._keys) > KEYS_N:
            self._keys.popitem(last=False)
        c.err = self._clock(station, skew, c.end - now, now)[0]
        slack = 0.5 + min(c.err, TOL_MORE)
        recent = self._recent.setdefault(c.key, deque(maxlen=2000))
        if len(self._recent) > KEYS_N:
            self._recent.pop(next(k for k in self._recent if k != c.key))
        while recent and recent[0][2] < now - 3 * MISS_S:
            recent.popleft()
        recent.append((station, c.start, c.end, slack))
        if now > c.end + WAIT_S:                        # its group is closed: heard, never compared
            self._hour["late"] += 1
            c.raw = None
            self._bucket(c.key, station, c.start, lambda b: _merge(b, {"h": 1}))
            self._take_back(c, slack)
            return
        if len(self._known(now)) > 1 or now - self._began < 600:
            self._hold(c)
        else:
            c.raw = None                                # (one station: nothing to compare)
        g = c.group = _Group(c)
        groups = self._open.setdefault(c.key, [])
        groups.append(g)
        others = sorted((o for x in groups for o in x.copies if o.station != station), key=lambda o: abs(o.start - c.start))
        for o in others:
            if o.group is not c.group:
                got = self._pair(o, c)
                if got is not None:
                    self._join(o, c, *got)
        n = sum(len(x.copies) for gs in self._open.values() for x in gs)
        if n > OPEN_N:
            key, old = min(((k, x) for k, gs in self._open.items() for x in gs), key=lambda kx: kx[1].copies[0].came)
            self._hour["closed early"] += 1
            self._close(key, old, now, early=True)

    def _heard_words(self, cid, said: bool | None) -> None:
        self._hour["texts"] += 1
        if not isinstance(cid, str) or not cid or said is None:
            return
        self._said[cid] = said if self._said.get(cid, said) is said else None    # (two engines that disagree: not known)
        while len(self._said) > 5000:
            self._said.popitem(last=False)

    def _known(self, now: float) -> set[str]:
        return {s for s, t in self._seen.items() if now - t < 86400} | self._names

    def _ask_running(self, now: float) -> None:
        """running() for every channel and station, kept as the spans in which it said True."""
        if 0 <= now - self._asked < RUN_EVERY_S:
            return
        self._asked = now
        if self.stations is not None:
            try:
                self._names = {s for s in self.stations() if isinstance(s, str) and s}
            except Exception:  # noqa: BLE001 - then those known before
                self._hour["errors"] += 1
        if self.running is None:
            return
        on, failed = {}, False
        for station in self._known(now):
            for key in self._keys:
                try:
                    v = self.running(station, key)
                except Exception:  # noqa: BLE001 - not known
                    v, failed = None, True
                on[(station, key)] = v = v if isinstance(v, bool) else None
                spans = self._runs.get((station, key))
                if v is True:
                    if spans is None:
                        spans = self._runs[(station, key)] = deque(maxlen=200)
                    if spans and spans[-1][2] and 0 <= now - spans[-1][1] <= RUN_GAP_S:
                        spans[-1][1] = now
                    else:
                        spans.append([now, now, True])
                elif spans:
                    spans[-1][2] = False                # (over: the next True begins another)
                while spans and spans[0][1] < now - 2 * SKEW_KEEP_S:
                    spans.popleft()
        if failed:
            self._hour["errors"] += 1
        self._on = on
        for sk in [sk for sk in self._runs if sk not in on]:
            del self._runs[sk]

    def _ran(self, station: str, key: str, start: float, end: float) -> bool | None:
        """Did it run the channel all through start-end (RUN_MARGIN_S round it): None when only for some of it."""
        a, b = start - RUN_MARGIN_S, end + RUN_MARGIN_S
        spans = self._runs.get((station, key), ())
        if any(x[0] <= a and x[1] >= b for x in spans):
            return True
        return None if any(x[0] <= b and x[1] >= a for x in spans) else False

    # -- clocks

    def _clock(self, station: str, skew: float | None, ahead: float, now: float) -> tuple[float, str]:
        """(error in s, why the clock is off or ""): from how much its skew moves (SKEW_KEEP_S), an event that ended in
        the future, and its starts against the other stations' for the same transmissions."""
        d = self._skews.setdefault(station, deque(maxlen=400))
        if skew is not None and (not d or d[-1][1] != skew or ahead > 0.5):
            d.append((now, float(skew), max(0.0, ahead)))
        while d and now - d[0][0] > SKEW_KEEP_S:
            d.popleft()
        err, why = 0.0, ""
        if d:
            v = sorted(x[1] for x in d)
            cut = max(len(v) // 20, int(len(v) >= 5))   # (one slow post is the network, not the clock)
            err = max(v[len(v) - 1 - cut] - v[cut], max(x[2] for x in d))
            if err > CLOCK_BAD_S:
                why = f"{station}'s clock moves by {err:.1f} s"
        offs = self._offs.get(station)
        while offs and now - offs[0][0] > 3600:
            offs.popleft()
        if offs and len(offs) >= 3:
            off = float(np.median([o for _t, o in offs]))
            if abs(off) > CLOCK_BAD_S and not why:
                err, why = max(err, abs(off)), f"{station}'s times are {off:+.1f} s off the others'"
        with self._lock:
            self._clocks[station] = (err, why)
        return err, why

    def _clock_bad(self, station: str, now: float) -> bool:
        return bool(self._clock(station, None, 0.0, now)[1])

    # -- audio

    def _hold(self, c: _Copy) -> None:
        if c.raw is None:
            return
        self._held.append(c)
        self._held_bytes += c.size
        while self._held_bytes > HOLD_BYTES and len(self._held) > 1:
            self._drop(self._held[0])
            self._hour["audio let go"] += 1

    def _drop(self, c: _Copy) -> None:
        if c.size:
            self._held_bytes -= c.size
            c.raw, c.sig, c.size = None, None, 0
        try:
            self._held.remove(c)
        except ValueError:
            pass

    def _signal(self, c: _Copy) -> np.ndarray | None:
        if c.sig is None and c.raw is not None:
            c.sig = signal(c.raw)
            size = c.sig.nbytes if c.sig is not None else 0
            self._held_bytes += size - c.size
            c.raw, c.size = None, size
        return c.sig

    def _correlate(self, a: _Copy, b: _Copy, reach: float, wins: int = WINS) -> tuple[float, float] | None:
        """(r, what to add to b's times to lie on a's); None without both audios or past the CPU budget."""
        if (a.raw is None and a.sig is None) or (b.raw is None and b.sig is None):
            return None
        now = self.clock()
        if self._cpu_at is not None:
            self._cpu = min(CPU_BURST_S, self._cpu + max(0.0, now - self._cpu_at) * CPU_SHARE)
        self._cpu_at = now
        if self._cpu <= 0:
            self._hour["over budget"] += 1
            return None
        t = time.thread_time()
        x, y = self._signal(a), self._signal(b)
        out = None
        if x is not None and y is not None:
            if len(y) <= len(x):
                out = correlate(x, y, b.start - a.start, reach, wins)
            else:
                r, dt = correlate(y, x, a.start - b.start, reach, wins)
                out = r, -dt
        used = time.thread_time() - t
        self._cpu -= used
        self._hour["compared"] += 1
        self._hour["cpu"] += used
        return out

    # -- pairs

    def _pair(self, a: _Copy, b: _Copy) -> tuple[float | None, float | None] | None:
        """(what to add to b's times to lie on a's, r) when they are one transmission (None: not measured), else None."""
        err = a.err + b.err
        base = TOL_PAGE if a.page or b.page else TOL_PER_TX if a.per_tx and b.per_tx else TOL[a.path]
        near = abs(b.start - a.start) <= base + min(err, TOL_MORE)
        over = (min(a.end, b.end) - max(a.start, b.start)) / min(a.dur, b.dur)
        if not near and over < 0.5:
            return None
        alike = abs(a.dur - b.dur) <= max(1.0, 0.3 * max(a.dur, b.dur))
        differ = bool(a.ids and b.ids and not a.ids & b.ids)
        same_id = bool(a.ids & b.ids)
        if a.tones and b.tones:
            if any(_tone(x, y) and abs(x[2] - y[2]) <= TOL_PAGE + min(err, TOL_MORE) for x in a.tones for y in b.tones):
                return None, None
            differ = True
        if same_id and not differ and near and alike and over >= 0.5:
            return None, None
        got = self._correlate(a, b, REACH_S + min(err, TOL_MORE))
        if got is None:
            if differ:
                return None
            whole = (near and alike and over >= 0.5) or over >= 0.8
            return (None, None) if whole and (same_id or err <= CLOCK_OK_S) else None
        r, dt = got
        strong = differ or not near or min(a.dur, b.dur) < 1.5
        if r >= (STRONG_R if strong else MIN_R):
            return dt, r
        return (None, None) if same_id and not differ and over >= 0.8 else None

    def _join(self, a: _Copy, b: _Copy, dt: float | None, r: float | None) -> None:
        g, h = a.group, b.group
        g.edges += [*h.edges, (a, b, dt, r)]
        g.copies += h.copies
        for c in h.copies:
            c.group = g
        self._open[a.key].remove(h)

    # -- closing

    def _close_ripe(self, now: float) -> None:
        for key in list(self._open):
            for g in list(self._open.get(key, ())):
                if g in self._open.get(key, ()) and now > max(c.end for c in g.copies) + WAIT_S:
                    self._close(key, g, now)

    def _close(self, key: str, g: _Group, now: float, early: bool = False) -> None:
        if not g.probed and not early:
            g.probed = True
            if self._probe(key, g, now) and now <= max(c.end for c in g.copies) + WAIT_S:
                return                                  # (what joined is still open: it closes with it)
        self._open[key].remove(g)
        if not self._open[key]:
            del self._open[key]
        for c in g.copies:
            self._drop(c)
        self._tally(key, g, now, early)

    def _probe(self, key: str, g: _Group, now: float) -> bool:
        """A group some station is missing from, against the ones near it (WIDE_S) that only others sent: the same audio
        there is a wrong clock. One copy of each is compared."""
        found = False
        if len({c.station for c in g.copies}) >= len(self._known(now)):
            return found
        at = min(c.start for c in g.copies)
        near = sorted((h for h in self._open[key] if h is not g), key=lambda h: abs(min(c.start for c in h.copies) - at))
        for h in near[:4]:
            if {c.station for c in g.copies} & {c.station for c in h.copies}:
                continue
            a, b = min(((x, y) for x in g.copies for y in h.copies), key=lambda xy: abs(xy[0].dur - xy[1].dur))
            if abs(a.start - b.start) > WIDE_S or min(a.dur, b.dur) < 1.5 or (a.ids and b.ids and not a.ids & b.ids) \
                    or abs(a.dur - b.dur) > max(1.0, 0.3 * max(a.dur, b.dur)):
                continue
            got = self._correlate(a, b, WIDE_S + 1.0, 2)
            if got is not None and got[0] >= STRONG_R:
                self._join(a, b, got[1], got[0])
                found = True
        return found

    def _tally(self, key: str, g: _Group, now: float, early: bool) -> None:
        by: dict[str, list[_Copy]] = {}
        for c in g.copies:
            by.setdefault(c.station, []).append(c)
        at = min(c.start for c in g.copies)
        self._hour["transmissions"] += 1
        if len(by) > 1:
            self._hour["paired"] += 1
            add = _on_one_clock(g)
            spans = {s: _union([(c.start + add[c], c.end + add[c]) for c in cs]) for s, cs in by.items()}
            whole = _length(_union([x for v in spans.values() for x in v]))
            path = g.copies[0].path
            got = scores(path, {s: ([(c.nums, c.dur) for c in cs], min(1.0, _length(spans[s]) / whole))
                                for s, cs in by.items()})
            offs = _offsets(g)
        for s, cs in by.items():
            one: dict = {"h": 1}
            if len(by) > 1:
                one["p"] = 1
                if s in offs and len(offs) > 1:         # (of two: how far apart; of more: how far from the middle one)
                    off = offs[s] - float(np.median([o for x, o in offs.items() if len(offs) > 2 or x != s]))
                    _add(one, "o", off)
                    self._offs.setdefault(s, deque(maxlen=20)).append((now, off))
                _add(one, "t", min(c.came for c in cs) - min(c.came for c in g.copies if c.station != s))
                rs = [r for a, b, _dt, r in g.edges if r is not None and s in (a.station, b.station)]
                if rs:
                    _add(one, "r", max(rs))
                if s in got:
                    _add(one, "v", got[s])
                    if len(got) > 1:
                        diff = got[s] - max(v for x, v in got.items() if x != s)
                        _add(one, "d", diff)
                        for x, v in got.items():
                            if x != s:
                                _add(one, f"d|{x}", got[s] - v)
                        one["b" if diff > SAME[path] else "w" if diff < -SAME[path] else "s"] = 1
                        one["t0"] = one["t1"] = round(at)
            self._bucket(key, s, at, lambda b, one=one: _merge(b, one))
        self._touched.add(key)
        gone = self._known(now) - set(by)
        if early or not (gone or len(by) == 1):
            return
        d = _Due()
        d.when, d.key, d.start, d.end, d.gone, d.heard = now + MISS_S, key, at, max(c.end for c in g.copies), gone, set(by)
        d.copies = [(c.cid, bool(c.tones), bool(c.ids), c.loud, c.words, c.station) for c in g.copies]
        d.bad = {s for s in gone | d.heard if self._clock_bad(s, now)}
        d.missed, d.alone = set(), set()
        d.mute = {}                                     # station -> those whose clip has no text, its miss but for that
        self._due.append(d)

    def _real(self, d: _Due) -> bool | None:
        """A real transmission (True), noise (False), or not known."""
        got = set()
        for cid, tones, ids, loud, words, _s in d.copies:
            said = self._said.get(cid, words)
            if words is not None and said is not None and said is not words:
                said = None                             # (two engines that disagree)
            got.add(True if tones else False if said is False else None if not loud else True if said or ids else None)
        return True if True in got else None if None in got else False

    def _count_misses(self, now: float) -> None:
        while self._blind and next(iter(self._blind.values()))[-1][2] < now - 2 * SKEW_KEEP_S:
            self._blind.popitem(last=False)
        while self._due and (self._due[0].when <= now or len(self._due) > 5000):
            d = self._due.popleft()
            real = self._real(d)
            if real is False:
                self._hour["noise"] += 1
                continue
            mute = real is None and any(w is None and self._said.get(cid) is None for cid, _t, _i, _l, w, _s in d.copies)
            loud = {s for cid, _t, _i, big, w, s in d.copies if big and w is None and self._said.get(cid) is None}
            self._touched.add(d.key)
            if real and len(d.heard) == 1:
                self._bucket(d.key, next(iter(d.heard)), d.start, lambda b: _merge(b, {"x": 1}))
            bad = d.bad | {s for s in d.gone | d.heard if self._clock_bad(s, now)}
            well = d.when <= now and d.start >= self._began + START_S and bool(d.heard - bad)
            for s in sorted(d.gone):
                ran = self._ran(s, d.key, d.start, d.end)
                if ran is False:
                    continue
                if well and ran and s not in bad and not self._was_blind(s, d.key, d.start, d.end) and not any(
                        st == s and _over(d.start, d.end, b, e, pad) for st, b, e, pad in self._recent.get(d.key, ())):
                    if real:
                        d.missed.add(s)
                    elif mute and loud - bad:
                        d.mute[s] = loud - bad
                self._hour["missed" if s in d.missed else "unsure"] += 1
                one = {"m": 1, **{f"m|{h}": 1 for h in d.heard - bad}, "t0": round(d.start), "t1": round(d.start)} \
                    if s in d.missed else {"u": 1, **({"n": 1} if mute else {}), **{f"n|{h}": 1 for h in d.mute.get(s, ())}}
                self._bucket(d.key, s, d.start, lambda b, one=one: _merge(b, one))
            if d.missed:
                d.alone = d.heard - bad
                one = {"a": 1, "t0": round(d.start), "t1": round(d.start)}
                for s in d.alone:
                    self._bucket(d.key, s, d.start, lambda b, one=one: _merge(b, one))
            if d.missed or d.mute:
                self._back.setdefault(d.key, deque(maxlen=BACK_N // 10)).append(d)
                while len(self._back) > 200:
                    self._back.pop(next(iter(self._back)))

    def _take_back(self, c: _Copy, pad: float) -> None:
        """A copy long after its time: a miss counted for its station there was none, nor was another alone with it."""
        for d in self._back.get(c.key, ()):
            if c.station in d.mute and _over(d.start, d.end, c.start, c.end, pad):
                one = {f"n|{h}": -1 for h in d.mute.pop(c.station)}
                self._bucket(c.key, c.station, d.start, lambda b, one=one: _merge(b, one))
                self._touched.add(c.key)
            if c.station in d.missed and _over(d.start, d.end, c.start, c.end, pad):
                d.missed.discard(c.station)
                self._hour["taken back"] += 1
                self._bucket(c.key, c.station, d.start,
                             lambda b: _merge(b, {"m": -1, "u": 1, **{f"m|{h}": -1 for h in d.alone}}))
                if not d.missed:
                    for s in d.alone:
                        self._bucket(c.key, s, d.start, lambda b: _merge(b, {"a": -1}))
                self._touched.add(c.key)
                self._unfounded(c.key)

    def _unfounded(self, key: str) -> None:
        """A best station chosen by misses there were none of is no choice any more."""
        with self._lock:
            one = self._best.get(key)
            if one is not None and _outcomes(self._sum(key, 0).get(one["best"], {})) < MIN_N:
                del self._best[key]
                self._lead.pop(key, None)
                self._best_dirty = True

    # -- the rows --------------------------------------------------------------------------------------------------------

    def _bucket(self, key: str, station: str, at: float, change: Callable[[dict], object]) -> None:
        hour = int(at // 3600)
        with self._lock:
            hours = self._rows.get((key, station))
            if hours is None:
                if len(self._rows) >= KEYS_N * 2:
                    self._hour["channels over"] += 1
                    return
                hours = self._rows[(key, station)] = {}
            b = hours.get(hour, {})
            if isinstance(b, str):
                b = json.loads(b)
            hours[hour] = b
            change(b)
            self._dirty.add((key, station, hour))

    def _load(self, now: float) -> bool:
        self._load_tries += 1
        rows, best = [], {}
        try:
            with self.mdb._lock:
                try:
                    rows = self.mdb.db.execute(f"SELECT key, station, hour, doc FROM {TABLE} WHERE hour > ?",
                                               (int(now // 3600) - KEEP_H,)).fetchall()
                except sqlite3.OperationalError as e:
                    if "no such table" not in str(e):
                        raise
            best = json.loads(self.mdb.get(BEST_KEY, "") or "{}")
        except Exception as e:  # noqa: BLE001 - tried again; then without them
            self.log(f"copies: the kept rows not read: {errkind(e)}")
            if self._load_tries < 5:
                return False
        with self._lock:
            for key, station, hour, doc in rows:
                try:
                    if isinstance(json.loads(doc), dict):
                        self._rows.setdefault((key, station), {})[int(hour)] = doc
                except ValueError:
                    pass
            for key, v in best.items() if isinstance(best, dict) else ():
                if isinstance(v, dict) and isinstance(v.get("best"), str) and isinstance(v.get("changes"), list):
                    self._best[key] = {"best": v["best"], "changes": [t for t in v["changes"] if _num(t) is not None]}
            self._loaded = True
        for key in sorted({k for k, _s in self._rows})[-KEYS_N:]:
            self._keys.setdefault(key)
        self._began = max(self._began, now)
        return True

    def _flush(self, now: float) -> None:
        self._flushed = now
        if not self._loaded:
            return
        oldest, this = int(now // 3600) - KEEP_H, int(now // 3600)
        try:
            if not self.mdb.may_write():
                return                                  # (not the leader: kept in memory)
        except Exception:  # noqa: BLE001 - a store without a fence
            pass
        with self._lock:
            dirty, self._dirty = self._dirty, set()
            out = [(k, s, h, json.dumps(b, separators=(",", ":")) if isinstance(b, dict) else b)
                   for k, s, h in dirty if (b := self._rows.get((k, s), {}).get(h)) is not None]
            best = json.dumps(self._best, separators=(",", ":"), sort_keys=True) if self._best_dirty else None
            self._best_dirty = False
        try:
            if out:
                with self.mdb._lock:
                    db = self.mdb.db
                    db.execute(SCHEMA)
                    db.execute("BEGIN IMMEDIATE")
                    try:
                        db.executemany(f"INSERT INTO {TABLE} (key, station, hour, doc) VALUES (?, ?, ?, ?) "
                                       "ON CONFLICT(key, station, hour) DO UPDATE SET doc = excluded.doc", out)
                        db.execute(f"DELETE FROM {TABLE} WHERE hour <= ?", (oldest,))
                        db.execute("COMMIT")
                    except BaseException:
                        if db.in_transaction:
                            db.execute("ROLLBACK")
                        raise
            if best is not None:
                self.mdb.put(BEST_KEY, best)
        except Exception as e:  # noqa: BLE001 - kept, and written the next time
            self.log(f"copies: not written: {errkind(e)}")
            with self._lock:
                self._dirty |= dirty
                self._best_dirty = self._best_dirty or best is not None
            return
        with self._lock:                                # past hours as JSON (a tenth of the memory), old ones gone
            for (k, s), hours in list(self._rows.items()):
                for h in list(hours):
                    if h <= oldest:
                        del hours[h]
                    elif h < this and isinstance(hours[h], dict) and (k, s, h) not in self._dirty:
                        hours[h] = json.dumps(hours[h], separators=(",", ":"))
                if not hours:
                    del self._rows[(k, s)]

    def _say(self, now: float) -> None:
        self._logged = now
        h, self._hour = self._hour, Counter()
        with self._qlock:
            dropped, self._dropped = self._dropped, 0
            bad, self._bad_notes = self._bad_notes, 0
            h["audio let go"] += self._stripped
            self._stripped = 0
        h["malformed"] += bad
        if not h["copies"] and not dropped and not h["malformed"] and not h["errors"]:
            return
        extra = {**{k: h[k] for k in ("late", "taken back", "noise", "unsure", "ahead", "malformed", "errors",
                                      "over budget", "audio let go",
                                      "closed early", "channels over")}, "dropped": dropped}
        self.log(f"copies: the last hour: {h['copies']} copies, {h['texts']} texts; {h['transmissions']} transmissions, "
                 f"{h['paired']} heard by more than one station, {h['missed']} missed; {h['compared']} compared by audio "
                 f"({h['cpu']:.1f} s CPU)" + "".join(f", {n} {k}" for k, n in extra.items() if n))

    # -- which is better -------------------------------------------------------------------------------------------------

    def _sum(self, key: str, since: int) -> dict[str, dict]:
        """(_lock held) {station: its numbers since that hour}."""
        out = {}
        for (k, s), hours in self._rows.items():
            if k == key:
                t: dict = {}
                for h, b in hours.items():
                    if h >= since:
                        _merge(t, json.loads(b) if isinstance(b, str) else b)
                if t:
                    out[s] = t
        return out

    def _window(self, key: str, now: float, off: set[str]) -> dict[str, dict]:
        """(_lock held) The newest hours that hold WINDOW_N outcomes (at least 2, at most all kept), and more of them
        while a lead is large enough but not sure yet."""
        rows = {s: hours for (k, s), hours in self._rows.items() if k == key}
        out: dict[str, dict] = {s: {} for s in rows}
        this = int(now // 3600)
        for h in sorted({h for hours in rows.values() for h in hours if h > this - KEEP_H}, reverse=True):
            if h < this - 1 and out and max(_outcomes(t) for t in out.values()) >= WINDOW_N \
                    and not self._unsure(key, {s: t for s, t in out.items() if t and s not in off}):
                break
            for s, hours in rows.items():
                b = hours.get(h)
                if b is not None:
                    _merge(out[s], json.loads(b) if isinstance(b, str) else b)
        return {s: t for s, t in out.items() if t and s not in off}

    def _unsure(self, key: str, win: dict[str, dict]) -> bool:
        """(_lock held) Is someone ahead by enough (of the choice there is, else of all the others), only not surely?"""
        path, have = key.split(":", 1)[0], self._best.get(key, {}).get("best")
        for s in win:
            over = [have] if have in win else [o for o in win if o != s]
            if s == have or not over:
                continue
            got = [(*_versus(win, s, o, path)[:2], _margin(win, o, path)) for o in over]
            if all(lead >= m for lead, _e, m in got) and any(lead < SURE * e for lead, e, _m in got):
                return True
        return False

    def _decide(self, key: str, now: float) -> dict:
        with self._lock:
            off = {s for (s, k), on in self._on.items() if k == key and on is False}
            if (names := self._names):                  # (one that is gone: deleted, or no longer let in)
                off |= {s for k, s in self._rows if k == key and s not in names}
                if key in self._best and self._best[key]["best"] not in names:
                    del self._best[key]
                    self._best_dirty = True
            path = key.split(":", 1)[0]
            unit = "errors/s" if path == "p25" else "dB"
            win = self._window(key, now, off)
            mute = 2 * sum(t.get("n", 0) for t in win.values()) > sum(t.get("u", 0) + t.get("m", 0) for t in win.values())
            out: dict = {}
            for s, t in win.items():
                cmp_, n = t.get("b", 0) + t.get("w", 0) + t.get("s", 0), _outcomes(t)
                lead = ((_median(t, "d") or 0.0) * cmp_
                        + MISS_COST.get(path, 20.0) * (t.get("a", 0) - t.get("m", 0))) / n if n else 0.0
                out[s] = {"score": _median(t, "v"), "n": n, "heard": t.get("h", 0), "missed": t.get("m", 0),
                          "compared": cmp_, "lead": round(lead, 1)}
            state = self._best.get(key)
            have = state["best"] if state and state["best"] in win else None

            def say(best: str | None, why: str) -> dict:
                return {**out, "best": best, "why": why + (" · no text: misses not known" if mute else "")}

            def nothing(why: str) -> dict:
                self._lead.pop(key, None)
                return say(None, why)

            if not self._loaded:
                return nothing("starting")
            if not win:
                return nothing("nothing heard")
            if len(win) == 1:
                return nothing(f"only {next(iter(win))} has it")
            # who can be ranked: enough of it over enough time, a good clock, and copies that match the others'
            few = {s for s, t in win.items() if _outcomes(t) < MIN_N or t.get("t1", 0) - t.get("t0", 0) < MIN_SPAN_S}
            clock = {s: self._clocks[s][1] for s in win if self._clocks.get(s, (0, ""))[1]}
            for s, t in win.items():
                if s not in clock and sum((t.get("o") or {}).values()) >= 3 and abs(o := _median(t, "o")) > CLOCK_BAD_S:
                    clock[s] = f"{s}'s times are {o:+.1f} s off the others'"
            # it hears plenty that nobody else does and misses plenty: a clock or a label is wrong, not the reception
            apart = {s for s, t in win.items() if t.get("x", 0) >= MIN_N and t.get("p", 0) < 0.3 * (t.get("p", 0) + t["x"])
                     and t.get("m", 0) + t.get("u", 0) >= 0.3 * t["x"]}
            ranked = sorted(set(win) - few - set(clock) - apart)
            if clock and (len(ranked) < 2 or have in clock):
                return nothing("clock: " + "; ".join(clock[s] for s in sorted(clock)))
            if apart and (len(ranked) < 2 or have in apart):
                return nothing(f"the copies of {' and '.join(sorted(apart))} do not match the others': a clock, or not "
                               "one channel")
            if len(ranked) < 2:
                self._lead.pop(key, None)
                s = min(sorted(few), key=lambda s: _outcomes(win[s]))
                n, span = _outcomes(win[s]), win[s].get("t1", 0) - win[s].get("t0", 0)
                if have:
                    return say(have, f"since before: only {n} transmissions to compare since")
                return say(None, f"not enough yet: {n} transmissions over {span / 60:.0f} min")

            def against(s: str, o: str) -> tuple[float, float, float, int, str]:
                """(by how much its lead over o is over what it takes, the lead, what it takes, transmissions, o)"""
                lead, err, n = _versus(win, s, o, path)
                need = max(_margin(win, o, path), SURE * err)
                return (lead - need if n >= MIN_N else -math.inf), lead, need, n, o
            if have:                                    # against that one alone: two others may be as good as each other
                got = {s: against(s, have) for s in ranked if s != have}
                top = max(got, key=lambda s: got[s][:2])
                was = self._lead.get(key, ("", 0.0))[0]
                if was in got and got[was][0] >= 0:
                    top = was                           # (it goes on leading: its time counts)
            else:                                       # against each of the others, its narrowest lead
                got = {s: min(against(s, o) for o in ranked if o != s) for s in ranked}
                top = max(got, key=lambda s: (got[s][0] >= 0, got[s][1]))
            over, lead, margin, n, rest = got[top]
            word = f"{lead:.1f} {unit} ahead, {n} transmissions" + (
                f", {rest} missed {win[rest]['m']}" if win[rest].get("m") else "")
            if over < 0:
                self._lead.pop(key, None)
                if not have:
                    return say(None, f"about the same: {abs(lead):.1f} {unit} apart, {n} transmissions")
                if lead <= 0:
                    back = _versus(win, have, top, path)[0]
                    return say(have, (f"{back:.1f} {unit} ahead" if back > 0 else f"about the same as {top}")
                               + f", {n} transmissions" + (f", {top} missed {win[top]['m']}" if win[top].get("m") else ""))
                return say(have, f"{top} leads by {lead:.1f} {unit}: under {margin:.1f}, no change" if n >= MIN_N
                           else f"since before: only {n} transmissions to compare since")
            changes = [c for c in (state or {}).get("changes", ()) if 0 <= now - c < FLAP_S]
            if have:
                hold = HOLDS[min(len(changes), len(HOLDS) - 1)]
                who, since = self._lead.get(key, ("", now))
                if who != top or since > now:
                    since = now
                self._lead[key] = (top, since)
                if now - since < hold:
                    return say(have, f"{top} {word}: takes over once it has led {hold / 60:.0f} min")
                changes.append(round(now))
            self._lead.pop(key, None)
            self._best[key] = {"best": top, "changes": changes}
            self._best_dirty = True
            return say(top, word)

    def best(self, key: str, now: float | None = None) -> dict:
        """{station: {score, n, heard, missed, compared, lead}, "best": station | None, "why": str}. None: not enough to
        say, no clear difference, one station only, or a clock that is off; whoever acts on it leaves things as they are.
        n: the transmissions that say something (compared, missed by it, or missed by another). lead: over the best of
        the others, a missed one counted at MISS_COST. What it once said stays until another leads that one by MARGIN,
        surely, for HOLDS."""
        return self._decide(key, self.clock() if now is None else now)

    def report(self, now: float | None = None) -> list[dict]:
        """One row per channel: {channel, unit, best, why, only, stations: [{station, primary, running, clock, day, week}]}.
        day / week: {heard, missed, missed_pct, unsure, compared, better_pct, worse_pct, same_pct, score, diff, later_s,
        start_s, r}, the medians None when there are none. only: the station, when the channel's key exists on that one
        alone while others are known (another label there, or not run there)."""
        now = self.clock() if now is None else now
        with self._lock:
            keys = sorted({k for k, _s in self._rows})
            seen, primary, clocks = set(self._seen), self._primary, dict(self._clocks)
        seen |= self._names
        this, out = int(now // 3600), []
        for key in keys:
            with self._lock:
                day, week = self._sum(key, this - 23), self._sum(key, this - KEEP_H + 1)
            if not week:
                continue
            b = self.best(key, now)
            only = next(iter(week)) if len(week) == 1 and len(seen | set(week)) > 1 else None
            out.append({"channel": key, "unit": "errors/s" if key.startswith("p25:") else "dB", "best": b["best"],
                        "why": b["why"], "only": only, "stations": [
                            {"station": s, "primary": s == primary, "running": self._on.get((s, key)),
                             "clock": clocks.get(s, (0.0, ""))[1], "day": _shown(day.get(s, {})), "week": _shown(week[s])}
                            for s in sorted(week)]})
        return out


def _shown(t: dict) -> dict:
    n, tried = sum(t.get(k, 0) for k in "bws"), t.get("h", 0) + t.get("m", 0)

    def pct(x: int, of: int) -> int | None:
        return round(100 * x / of) if of else None
    return {"heard": t.get("h", 0), "missed": t.get("m", 0), "missed_pct": pct(t.get("m", 0), tried),
            "unsure": t.get("u", 0), "compared": n, "better_pct": pct(t.get("b", 0), n),
            "worse_pct": pct(t.get("w", 0), n), "same_pct": pct(t.get("s", 0), n), "score": _median(t, "v"),
            "diff": _median(t, "d"), "later_s": _median(t, "t"), "start_s": _median(t, "o"), "r": _median(t, "r")}


def _over(start: float, end: float, b: float, e: float, pad: float) -> bool:
    """Does a copy at b-e (give or take pad) lie over a transmission at start-end."""
    return min(end, e + pad) - max(start, b - pad) > 0.3 * min(end - start, e - b + 2 * pad)


def _tone(x: tuple, y: tuple) -> bool:
    """One tone pair, as two stations decoded it (the decoder's own tolerance, 1.5 %)."""
    return abs(x[0] - y[0]) <= 0.015 * y[0] and (x[1] is None) == (y[1] is None) \
        and (x[1] is None or abs(x[1] - y[1]) <= 0.015 * y[1])


def _union(spans: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _length(spans: list[tuple[float, float]]) -> float:
    return max(0.05, sum(b - a for a, b in spans))


def _on_one_clock(g: _Group) -> dict[_Copy, float]:
    """What to add to each copy's times to lie on the first one's, by the lags the audio gave (0 where none did)."""
    add = {g.copies[0]: 0.0}
    todo = [g.copies[0]]
    while todo:
        c = todo.pop()
        for a, b, dt, _r in g.edges:
            for x, y, d in ((a, b, dt or 0.0), (b, a, -(dt or 0.0))):
                if x is c and y not in add:
                    add[y] = add[c] + d
                    todo.append(y)
    return add


def _offsets(g: _Group) -> dict[str, float]:
    """How late each station's clock put it, against the first copy's: by the audio's lag, else by the starts of two
    whole copies (one inside the other says nothing)."""
    out: dict[str, float] = {}
    for a, b, dt, _r in g.edges:
        if dt is None:
            if abs(a.dur - b.dur) > max(1.0, 0.3 * max(a.dur, b.dur)):
                continue
            dt = a.start - b.start
        if not out:
            out[a.station] = 0.0
        if a.station in out and b.station not in out:
            out[b.station] = out[a.station] - dt
        elif b.station in out and a.station not in out:
            out[a.station] = out[b.station] + dt
    return out
