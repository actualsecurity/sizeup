"""Recordings in a listen (#1394, feature `listen_clips`, docs/mobile-api.md section 5.1): a `recording` line names each
finished transmission of a listen's channel that the listen was not sent whole live; the app fetches it as any clip.

Fresh is the one read of the radio log for all listens together. Sent is what one listen has had, by channel and air time
(a clip can come long after its stream, and a stream may never get its clip's id), in bounded memory. Nothing is
written, nothing is asked of the station, and both run on the listens' own threads only."""
from __future__ import annotations

import threading
import time

from . import audio

FRESH_S = 60.0                  # a transmission that ended longer ago than this is left to the recordings list
READ_S = 2.0                    # the radio log is read at most this often, for every listen together
LOOK_S = 1.0                    # ... and one listen looks at what was read this often
LOOKBACK_S = 300.0              # a transmission this long at most: rows keyed within FRESH_S + this are read
MAX_ROWS = 500                  # ... the newest of them
MAX_SPANS = 256                 # streams a listen remembers
COVERED_S = 1.0                 # this much of a row past what was sent live still counts as heard


class Fresh:
    """The rows that ended at most FRESH_S ago and have their audio."""

    def __init__(self, mono=time.monotonic, clock=time.time):
        self.mono, self.clock = mono, clock
        self._lock = threading.Lock()
        self._at, self._rows = -1e9, []
        self.reads = 0

    def rows(self, cad, log=lambda m: None) -> list[dict]:
        """[{id, source, start, stop (the station's clock), ended (the hub's), emergency}], oldest keyed first. While
        another listen is reading, what was read last."""
        if not self._lock.acquire(blocking=False):
            return self._rows
        try:
            if self.mono() - self._at >= READ_S:
                self._at = self.mono()
                self.reads += 1
                try:
                    self._rows = self._read(cad)
                except Exception as e:  # noqa: BLE001 - the radio goes on; the recordings list still has them
                    log(f"api v1: listen recordings not read: {type(e).__name__}")
                    self._rows = []
            return self._rows
        finally:
            self._lock.release()

    def _read(self, cad) -> list[dict]:
        skew = getattr(cad, "station_skew", None)
        skew = float(skew()) if skew is not None else 0.0
        now = self.clock()
        out = []
        for row in cad.comms.newest(now - skew - FRESH_S - LOOKBACK_S, MAX_ROWS):
            start, stop = float(row["start"]), float(row["end"])
            if now - (stop + skew) <= FRESH_S and cad.has_clip(row["id"]):
                out.append({"id": row["id"], "source": audio.source_of(row), "start": start, "stop": max(start, stop),
                            "ended": stop + skew, "emergency": bool(row["emergency"])})
        out.reverse()
        return out


class Sent:
    """What one listen has had: the air time it was sent of each stream, and the recordings it named."""

    def __init__(self, after: float):
        self.after = after                        # only a transmission that ended after this (the hub's clock)
        self.spans: dict[str, list] = {}          # sid -> [channel, its audio from here, sent up to here (0: no audio)]
        self.ids: dict[str, float] = {}           # the recordings named, or found heard -> when each ended
        self.forgot = 0.0                         # a span up to here was let go early: nothing as old is named

    def stream(self, sid: str, channel: str, start: float, until: float) -> None:
        """This stream went to the listen as far as `until`."""
        self.spans[sid] = [channel, start, until]
        while len(self.spans) > MAX_SPANS:
            old = min(self.spans, key=lambda s: self.spans[s][2])
            self.forgot = max(self.forgot, self.spans.pop(old)[2])

    def prune(self, now: float, skew: float, sending) -> None:
        """Lets go of what no row still fresh can meet."""
        for sid in [s for s, v in self.spans.items() if v[2] + skew < now - 2 * FRESH_S and not sending(s)]:
            del self.spans[sid]
        for rid in [r for r, ended in self.ids.items() if ended < now - 2 * FRESH_S]:
            del self.ids[rid]

    def from_s(self, row: dict, channel: str, sending) -> float | None:
        """Where the app plays this row of `channel` from, and it is then taken as named; None: not now (heard live,
        named before, or a stream still sending covers it). sending(sid): more of that stream is to come. One whose audio
        was sent only from over COVERED_S in is named from 0: a line can't name just the first part."""
        if row["id"] in self.ids or row["ended"] <= self.after or row["stop"] <= self.forgot:
            return None
        start, stop = row["start"], row["stop"]
        need = min(0.5, (stop - start) / 2)       # (a neighbour that only touches it is another transmission)
        heard = begun = None
        for sid, (on, began, until) in self.spans.items():
            if on != channel:
                continue
            more = sending(sid)
            if not more and not until:
                continue
            first, last = max(start, began), stop if more else min(stop, until)
            if last < first or last - first < need:
                continue
            if more:
                return None
            heard = until if heard is None else max(heard, until)
            begun = first if begun is None else min(begun, first)
        self.ids[row["id"]] = row["ended"]
        if heard is None or begun > start + COVERED_S:
            return 0.0
        return None if stop <= heard + COVERED_S else round(max(0.0, heard - start), 2)
