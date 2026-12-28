"""Recordings in a listen (#1394, feature `listen_clips`, docs/mobile-api.md section 5.1): a `recording` line names each
finished transmission of a listen's channel that the listen was not sent whole live; the app fetches it as any clip.

Fresh is the one read of the radio log for all listens together, and is handed each row as it is written. Sent is what
one listen has had, by channel and air time (a clip can come long after its stream, and a stream may never get its clip's
id), in bounded memory: the parts of each stream really sent, by its pieces' own times (#1406). Nothing is
written, nothing is asked of the station, and both run on the listens' own threads only."""
from __future__ import annotations

import itertools
import threading
import time
from collections import deque
from itertools import islice

from . import audio

FRESH_S = 60.0                  # a transmission that ended longer ago than this is left to the recordings list
READ_S = 2.0                    # the radio log is read at most this often, for every listen together
LOOK_S = 1.0                    # ... and one listen looks at what was read this often
LOOKBACK_S = 300.0              # a transmission this long at most: rows keyed within FRESH_S + this are read
MAX_ROWS = 500                  # ... the newest of them
IDLE_S = 10.0                   # no listen has looked for this long: rows handed in are not kept
LIVE_LAG_S = 2.0                # a row handed in is not offered this soon after its key-up: its stream may still land
MAX_SPANS = 256                 # streams a listen remembers
COVERED_S = 1.0                 # this much of a row past what was sent live, or before its stream, still counts as heard
START_S = 0.3                   # ... of the start of a stream: a piece or a held key-up, not a word
GAP_S = 0.75                    # ... and in its middle (the app's smallGap)
MAX_PARTS = 16                  # parts of one stream kept: past them its later gaps are not told apart


class Fresh:
    """The rows that ended at most FRESH_S ago and have their audio."""

    def __init__(self, mono=time.monotonic, clock=time.time):
        self.mono, self.clock = mono, clock
        self._lock = threading.Lock()
        self._at, self._rows = -1e9, []
        self.reads = 0
        self.bare: list[dict] = []                       # fresh rows with no audio (missed.py)
        self._looked = -1e9                              # when a listen last asked
        self._told: dict[str, dict] = {}                 # rows handed in (add) that no read has had yet
        self._count = itertools.count(1)
        self.news = 0                                    # changes with each row handed in

    def add(self, cad, row: dict) -> bool:
        """A row just written (Comms.on_row), on the writer's thread: kept beside the read's until a read has it, with
        no database touched. True: the listens have something to look at."""
        if self.mono() - self._looked > IDLE_S or row["id"] in self._told or any(r["id"] == row["id"] for r in self._rows):
            return False
        got = self._shape(row, self._skew(cad), self.clock())
        if got is None:
            return False
        self._told[got["id"]] = got
        self.news = next(self._count)
        return True

    def rows(self, cad, log=lambda m: None) -> list[dict]:
        """[{id, source, start, stop (the station's clock), ended (the hub's), emergency}], oldest keyed first. While
        another listen is reading, what was read last. With the rows handed in since."""
        self._looked = self.mono()
        if not self._lock.acquire(blocking=False):
            return self._with_told(cad, self._rows)
        try:
            if self.mono() - self._at >= READ_S:
                self._at = self.mono()
                self.reads += 1
                try:
                    self._rows = self._read(cad)
                except Exception as e:  # noqa: BLE001 - the radio goes on; the recordings list still has them
                    log(f"api v1: listen recordings not read: {type(e).__name__}")
                    self._rows = []
            got = self._rows
        finally:
            self._lock.release()
        return self._with_told(cad, got)

    def _with_told(self, cad, rows: list) -> list:
        if not self._told:
            return rows
        read, now, more = {r["id"] for r in rows}, self.clock(), []
        for rid, row in list(self._told.items()):
            if rid in read or now - row["ended"] > FRESH_S:
                self._told.pop(rid, None)
                continue
            if not row.get("heard"):                     # its audio: looked for once, on a listen's thread
                try:
                    row["heard"] = bool(cad.has_clip(rid))
                except Exception:  # noqa: BLE001
                    row["heard"] = False
                if not row["heard"]:                     # none (yet): the read finds it when it has it
                    self._told.pop(rid, None)
                    self.bare = [*self.bare, row]        # ... and what was awaited is told none is coming (missed.py)
                    continue
            if now - (row["ended"] - (row["stop"] - row["start"])) >= LIVE_LAG_S:
                more.append(row)
        return sorted(rows + more, key=lambda r: r["start"]) if more else rows

    @staticmethod
    def _skew(cad) -> float:
        skew = getattr(cad, "station_skew", None)
        return float(skew()) if skew is not None else 0.0

    @staticmethod
    def _shape(row: dict, skew: float, now: float) -> dict | None:
        start, stop = float(row["start"]), float(row["end"])
        if now - (stop + skew) > FRESH_S:
            return None
        return {"id": row["id"], "source": audio.source_of(row), "start": start, "stop": max(start, stop),
                "ended": stop + skew, "emergency": bool(row["emergency"]),
                **{k: row.get(k) or "" for k in ("system", "talkgroup", "talker", "radio_id", "rig")}}

    def _read(self, cad) -> list[dict]:
        skew, now = self._skew(cad), self.clock()
        out, bare = [], []
        for row in cad.comms.newest(now - skew - FRESH_S - LOOKBACK_S, MAX_ROWS):
            got = self._shape(row, skew, now)
            if got is not None:
                (out if cad.has_clip(row["id"]) else bare).append(got)
        out.reverse()
        self.bare = bare
        return out


class Span:
    """One stream as a listen had it."""
    __slots__ = ("channel", "start", "silent", "parts", "next")

    def __init__(self, channel: str, start: float):
        self.channel, self.start = channel, start
        self.silent = 0.0                         # this much of its start is known to be only silence (see Sent.stream)
        self.parts: list[list] = []               # [from, to] of air time, in order, a real gap between each two
        self.next: int | None = None              # the seq after the last piece

    @property
    def until(self) -> float:
        return self.parts[-1][1] if self.parts else 0.0

    def add(self, seq: int, at: float, to: float) -> None:
        """A piece. Audio is missing before it only where a seq is missing too: FM's times jump, with none missing, over
        a pause inside a transmission, and they are rounded and re-set by some ms everywhere; P25 leaves a seq out for
        each datagram lost."""
        lost = self.next is not None and seq > self.next
        self.next = seq + 1
        if not self.parts or (lost and at - self.until >= GAP_S and len(self.parts) < MAX_PARTS):
            self.parts.append([at, to])
        else:
            self.parts[-1][1] = max(self.parts[-1][1], to)


class Sent:
    """What one listen has had: the parts it was sent of each stream, and the recordings it named."""

    def __init__(self, after: float):
        self.after = after                        # only a transmission that ended after this (the hub's clock)
        self.spans: dict[str, Span] = {}
        self.ids: dict[str, float] = {}           # the recordings named, or found heard -> when each ended
        self.forgot = 0.0                         # a span up to here was let go early: nothing as old is named

    def follow(self, st, n: int, have: int = 0) -> None:
        """(the relay's cond held) The last n pieces in this stream's ring went to the listen. have: at its first line,
        the seq the phone wants from: it had the pieces before that from its last listen."""
        new = [(c[0], c[4], c[4] + c[3]) for c in islice(reversed(st.chunks), n)][::-1]
        old = [(c[0], c[4], c[4] + c[3]) for c in st.chunks if c[0] < have] if have else []
        if have and st.first_at is not None:
            edge = (old or new or [(have, st.until)])[0]
            if edge[0] <= have and edge[1] > st.first_at:         # (its oldest pieces are no longer in the ring)
                old.insert(0, (edge[0] - 1, st.first_at, edge[1]))
        # (getattr: the relay's Stream, with __slots__, gets quiet_s with #1504; until that is on main it has none)
        self.stream(st.sid, st.channel, st.start, old + new, getattr(st, "quiet_s", 0.0))

    def stream(self, sid: str, channel: str, start: float, pieces, silent: float = 0.0) -> None:
        """These pieces of a stream that began at `start` went to the listen: (seq, from, to) each, air time. silent: so
        much of its start the station left out with nothing said in it (its quiet_s): no speech missed."""
        span = self.spans.get(sid)
        if span is None:
            span = self.spans[sid] = Span(channel, start)
        span.channel, span.start, span.silent = channel, start, silent
        for seq, at, to in pieces:
            span.add(seq, at, to)
        while len(self.spans) > MAX_SPANS:
            old = min(self.spans, key=lambda s: self.spans[s].until)
            self.forgot = max(self.forgot, self.spans.pop(old).until)

    def prune(self, now: float, skew: float, sending) -> None:
        """Lets go of what no row still fresh can meet."""
        for sid in [s for s, v in self.spans.items() if v.until + skew < now - 2 * FRESH_S and not sending(s)]:
            del self.spans[sid]
        for rid in [r for r, ended in self.ids.items() if ended < now - 2 * FRESH_S]:
            del self.ids[rid]

    def from_s(self, row: dict, channel: str, sending) -> float | None:
        """Where the first part of this row of `channel` that was not sent begins, and it is then taken as named; None:
        not now (heard live, named before, or a stream still sending covers it). sending(sid): more of that stream is
        to come."""
        if row["id"] in self.ids or row["ended"] <= self.after or row["stop"] <= self.forgot:
            return None
        start, stop = row["start"], row["stop"]
        need = min(0.5, (stop - start) / 2)       # (a neighbour that only touches it is another transmission)
        spans = []
        for sid, v in self.spans.items():
            if v.channel != channel:
                continue
            more = sending(sid)
            if not more and not v.parts:
                continue
            first, last = max(start, v.start), stop if more else min(stop, v.until)
            if last < first or last - first < need:
                continue
            if more:
                return None
            spans.append(v)
        self.ids[row["id"]] = row["ended"]
        at = self._missing(spans, start, stop)
        return None if at is None else round(max(0.0, at - start), 2)

    @staticmethod
    def _missing(spans: list[Span], start: float, stop: float) -> float | None:
        """The air time where the first part of start..stop that these streams did not send begins; None: none, but for
        a little. A pause between two transmissions in one recording is none: only the same one's streams (a cut one
        offered again has the same start) are one to the next."""
        if not spans:
            return start
        spans = sorted(spans, key=lambda v: v.parts[0][0])
        missing = [(start, spans[0].start, COVERED_S)]           # (from, to, more than this counts)
        reached: dict[float, float] = {}                         # a transmission's start -> sent up to here
        for v in spans:
            again = reached.get(v.start)
            missing.append((v.start + v.silent, v.parts[0][0], START_S) if again is None else (again, v.parts[0][0], GAP_S))
            missing += [(a[1], b[0], GAP_S) for a, b in zip(v.parts, v.parts[1:])]
            reached[v.start] = max(again or 0.0, v.until)
        missing.append((max(reached.values()), stop, COVERED_S))
        return min((max(a, start) for a, b, least in missing if min(b, stop) - max(a, start) > least + 0.001), default=None)
