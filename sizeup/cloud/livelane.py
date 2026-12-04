"""The live audio lane (#986): the station's live chunks (sizeup/radio/liveaudio.py) to POST /api/station/live, best
effort, beside the durable outbox and never in it.

Only on demand (the admin's rule, #986 2026-11-26): the hub says which channels someone is listening to now in every
answer it gives this station (`live_want`: {rev, lease_s, channels}), and the set lapses lease_s after the last answer
that carried it. Nothing wanted, an expired lease, or no hub: nothing is encoded and nothing is sent. While the hub has
the `live_audio` cap the state post goes at least every POLL_S, so the first listener waits at most that long.

    LiveWant    the hub's set: rev strictly lower than the last one taken in this process is ignored (a rev is never
                kept on disk: after a restart the first one seen is taken); an equal rev renews the lease
    LiveLane    one thread ("hub-live"): every POST_EVERY_S, one POST with every stream's new chunks and ends, one POST in
                flight, POST_TIMEOUT_S at most. A chunk older than CHUNK_MAX_AGE_S is dropped (counted), never retried;
                an end is kept up to END_KEEP_S. Per stream at most STREAM_CHUNKS queued (drop-oldest), at most
                MAX_STREAMS streams: memory is bounded whatever the uplink does.

Priority on the uplink: events > live > STT inputs.
    events      the lane sends nothing while an event has waited in the outbox over EVENT_YIELD_S (its chunks age out);
                the events have their own thread and connection, so they never queue behind a live POST
    STT inputs  backlog() says a live POST is in flight or chunks wait: the STT lane (StationLink._stt_forward) lets the
                live POST go first. A pre-alert / fireground input (PRE, FIRE) waits for the one POST in flight only;
                the others yield, but still get a POST every STT_MIN_EVERY_S

The cap: MAX_STREAMS concurrent streams (4 x 128 kbit/s of 16-bit PCM = 512 kbit/s, 64 KB/s raw, ~85 KB/s in JSON;
8 streams ~170 KB/s; mu-law, for a hub without live_pcm16, is half that), the highest tier first
(paging > fire traffic > airband): a new stream of a higher tier takes the place of the newest of the lowest tier (its
end goes as "lost": the listener falls back to the clip); otherwise a new one is refused. A live POST that took over
SLOW_POST_S (or one in flight that long) pauses new streams until a POST is quick again, or until the lane has
nothing left to post (no POST would come to lift it: a slow last POST once refused every stream after it).
"""

from __future__ import annotations

import base64
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable

CAP = "live_audio"              # the hub takes POST /api/station/live and sends live_want (its caps; the station's too)
PCM16_CAP = "live_pcm16"        # the hub takes chunks of codec "pcm16_8k" (16-bit PCM, like the clips); without it: mulaw8k
PATH = "/api/station/live"
POLL_S = 3.0                    # with the cap, the state post at least this often (the first listener's wait)
POST_EVERY_S = 0.25
POST_TIMEOUT_S = 2.0
CHUNK_MAX_AGE_S = 2.0           # a chunk older than this is dropped, never sent late
END_KEEP_S = 10.0               # an end is sent again (a POST that failed) for this long
SLOW_POST_S = 1.0               # a POST this slow pauses new streams
EVENT_YIELD_S = 1.0             # an event waiting this long in the outbox: live holds
MAX_STREAMS = 4
STREAM_CHUNKS = 8               # 2 s per stream
REV_MAX = 2 ** 53 - 1           # the schema's bound on a rev
MAX_CHANNELS = 256              # the schema's bound on a want's channels (the rest are ignored)
MAX_STOP = 64                   # the schema's bound on an answer's stop list
LEASE_MAX_S = 60.0              # a lease the hub sends longer than this is taken as this
STT_MIN_EVERY_S = 1.0           # the STT lane's floor under a live backlog
TIERS = {"paging": 3, "fm": 2, "airband": 1}
WANT_LOG_WINDOW_S, WANT_LOG_BURST = 60.0, 6    # LiveWant's log lines: at most this many of a kind a minute
WANT_LOG_KEYS = 12              # ... and the first this many channels of a change


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


class LiveWant:
    """What the hub wants streamed now ({rev, lease_s, channels} in its answers). Memory only."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self.rev: int | None = None
        self._set: tuple[frozenset, float] = (frozenset(), 0.0)    # (keys, until): one reference, swapped whole
        self.ignored = 0                                            # answers with a lower rev
        self._lock = threading.Lock()                               # (answers come on three threads)
        self.on_change: Callable[[], None] | None = None
        # the station's log (StationLink): the held set's changes ("live want: +fm:South 2 -fm:FG1") and answers
        # ignored for a stale rev, WANT_LOG_BURST lines a minute per kind, the rest counted into the next
        self.log: Callable[[str], None] | None = None
        self._said: dict[str, list] = {}                            # kind -> [window start, lines, not said]

    def update(self, doc) -> bool:
        """One answer's live_want. True if taken. Absent / malformed: nothing changes (the lease runs down)."""
        if not isinstance(doc, dict):
            return False
        rev, lease, chans = doc.get("rev"), doc.get("lease_s"), doc.get("channels")
        if not _is_int(rev) or not 0 <= rev <= REV_MAX or not isinstance(lease, (int, float)) or isinstance(lease, bool) or lease < 0 \
                or not isinstance(chans, list) or not all(isinstance(c, str) for c in chans):
            return False
        chans = chans[:MAX_CHANNELS]
        with self._lock:
            if self.rev is not None and rev < self.rev:
                self.ignored += 1
                held = self.rev
                stale = True
            else:
                stale = False
                was = self._set[0]
                self.rev = rev
                self._set = (frozenset(chans), self.clock() + min(float(lease), LEASE_MAX_S))
                now = self._set[0]
        if stale:
            self._say("ignored", f"live want: an answer's want ignored (rev {rev} under the held {held})")
            return False
        if now != was:
            diff = [f"+{c}" for c in sorted(now - was)] + [f"-{c}" for c in sorted(was - now)]
            more = f" (+{len(diff) - WANT_LOG_KEYS} more)" if len(diff) > WANT_LOG_KEYS else ""
            self._say("change", f"live want: {' '.join(diff[:WANT_LOG_KEYS])}{more} -> {len(now)} channel(s), rev {rev}")
            if self.on_change is not None:
                try:
                    self.on_change()
                except Exception:  # noqa: BLE001
                    pass
        return True

    def _say(self, kind: str, text: str) -> None:
        """One log line, at most WANT_LOG_BURST of a kind per WANT_LOG_WINDOW_S; the rest counted into the next."""
        log = self.log
        if log is None:
            return
        t = self.clock()
        with self._lock:
            w = self._said.get(kind)
            skipped = 0
            if w is None or t - w[0] >= WANT_LOG_WINDOW_S:
                skipped = w[2] if w else 0
                self._said[kind] = [t, 1, 0]
            elif w[1] < WANT_LOG_BURST:
                w[1] += 1
            else:
                w[2] += 1
                return
        try:
            log(text + (f" (+{skipped} not said)" if skipped else ""))
        except Exception:  # noqa: BLE001 - a log line is never in the way
            pass

    def set(self, channels, lease_s: float, rev: int | None = None) -> bool:
        """The adapter's form: these channels for lease_s (rev: the next one when not given)."""
        return self.update({"rev": (self.rev or 0) + 1 if rev is None else rev, "lease_s": lease_s,
                            "channels": list(channels)})

    def wants(self, key: str) -> bool:
        keys, until = self._set
        return key in keys and self.clock() < until

    def any(self) -> bool:
        keys, until = self._set
        return bool(keys) and self.clock() < until

    def snapshot(self) -> tuple[frozenset, float]:
        """(the keys wanted, seconds the lease has left): nothing once it ran out (the P25 wanted file, #1036)."""
        keys, until = self._set
        left = until - self.clock()
        return (keys, left) if keys and left > 0 else (frozenset(), 0.0)

    def state(self) -> dict:
        keys, until = self._set
        left = max(0.0, until - self.clock())
        return {"rev": self.rev, "channels": sorted(keys) if left else [], "left_s": round(left, 1)}


@dataclass
class _S:
    meta: dict
    tier: int
    since: float
    q: deque = field(default_factory=lambda: deque(maxlen=STREAM_CHUNKS))   # (queued at, chunk doc)
    end: dict | None = None
    end_at: float = 0.0
    cut: bool = False
    silent: bool = False            # the hub stopped it: kept (so chunk() says no), never sent again
    closed_at: float | None = None  # (#1036) when a POST the hub answered carried its closed: true (None: not yet)
    gap: bool = False               # a queued chunk was discarded (cut, late, overflow): it is never marked closed


class LiveLane:
    """The capture side's sink (admit / chunk / end, from the reader threads: never blocking) and the sender thread."""

    def __init__(self, client: Callable[[float], object], station: Callable[[], str], want: LiveWant,
                 enabled: Callable[[], bool], events_wait: Callable[[], float] = lambda: 0.0,
                 on_answer: Callable[[dict], None] | None = None, log: Callable[[str], None] = print,
                 clock: Callable[[], float] = time.monotonic):
        self._client, self.station, self.want, self.enabled = client, station, want, enabled
        self.events_wait, self.on_answer, self.log, self.clock = events_wait, on_answer, log, clock
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._idle = threading.Event()
        self._idle.set()
        self._streams: dict[str, _S] = {}
        self._inflight: float | None = None
        self._slow = False
        self.off = False                # the hub answered 404: no route (until the caps change)
        self.counts = {"sent": 0, "late": 0, "failed": 0, "overflow": 0, "yielded": 0, "refused_cap": 0,
                       "refused_paused": 0, "cut": 0, "stopped": 0, "posts": 0, "post_errors": 0, "bytes": 0}
        self.last_post_s: float | None = None
        self.last_refusal = ""          # why admit() last said no (the capture's "live wanted, no stream" line)

    # -- the capture side (reader threads) -----------------------------------------------------------------------------

    def on(self) -> bool:
        return not self.off and self.enabled() and self.want.any()

    def why_off(self) -> str:
        """Why on() is False now ("" when it is on): for the capture's log line."""
        if self.off:
            return "the hub has no live route"
        if not self.enabled():
            return "the hub's live_audio cap not seen"
        if not self.want.any():
            return "the want lapsed"
        return ""

    def paused(self) -> bool:
        f = self._inflight
        return self._slow or (f is not None and self.clock() - f > SLOW_POST_S)

    def admit(self, meta: dict) -> bool:
        """A new stream (liveaudio _announce). False: not now (the cap, a slow uplink, the lane off)."""
        self.last_refusal = ""
        if not self.on():
            self.last_refusal = self.why_off() or "off"
            return False
        tier = TIERS.get(meta.get("kind"), 0)
        with self._lock:
            if self._slow and self._inflight is None and not self._streams:
                self._slow = False      # (nothing left to post: no quick POST would ever come to lift the pause)
            if self.paused():
                self.counts["refused_paused"] += 1
                self.last_refusal = "a slow uplink: new streams paused"
                return False
            active = [s for s in self._streams.values() if s.end is None]
            if len(active) >= MAX_STREAMS:
                lower = [s for s in active if s.tier < tier]
                if not lower:
                    self.counts["refused_cap"] += 1
                    self.last_refusal = f"the stream cap: {len(active)} streams up"
                    return False
                v = min(lower, key=lambda s: (s.tier, -s.since))        # the lowest tier, its newest
                v.cut, v.end, v.end_at = True, {"outcome": "lost", "clips": []}, self.clock()
                self._discard(v, len(v.q))
                v.q.clear()
                self.counts["cut"] += 1
            self._streams[meta["sid"]] = _S(dict(meta), tier, self.clock())
        self._wake.set()
        return True

    def _discard(self, s: _S, n: int) -> None:
        """(contract #1037) Chunks of `s` are dropped (cut, late, overflow): its audio is no longer complete, so it is
        never marked `closed`, unless a POST the hub answered already carried it. A closed stream not yet posted ends
        `lost` instead (a lane end: its chunks are gone, the end alone says so). Caller holds the lock."""
        if n <= 0 or s.closed_at is not None:
            return
        s.gap = True
        if s.meta.pop("closed", None) is not None and s.end is None:
            s.end, s.end_at = {"outcome": "lost", "clips": []}, self.clock()

    def chunk(self, sid: str, doc: dict) -> bool:
        """One chunk. False: the stream isn't the lane's (cut, ended, never admitted): stop encoding it."""
        with self._lock:
            s = self._streams.get(sid)
            if s is None or s.end is not None:
                return False
            if len(s.q) == s.q.maxlen:
                self.counts["overflow"] += 1
                self._discard(s, 1)
            s.q.append((self.clock(), doc))
        self._wake.set()
        return True

    def close(self, sid: str) -> bool:
        """(#1036, contract #1037) The stream's audio is over, its end still to come: `closed: true` from now on in its
        posts, with its last chunk (or alone). False: not the lane's (cut, ended, never admitted)."""
        with self._lock:
            s = self._streams.get(sid)
            if s is None or s.end is not None:
                return False
            if s.gap:                       # chunks are already gone: never closed, the end says lost
                s.end, s.end_at = {"outcome": "lost", "clips": []}, self.clock()
                self._wake.set()
                return False
            s.meta["closed"] = True
        self._wake.set()
        return True

    def closed_age(self, sid: str) -> float | None:
        """(#1036) Seconds since a POST the hub answered carried this stream's `closed: true`; -1.0 not yet; None: not
        the lane's (never admitted, cut, ended, gone)."""
        with self._lock:
            s = self._streams.get(sid)
            if s is None or s.end is not None:
                return None
            return -1.0 if s.closed_at is None else max(0.0, self.clock() - s.closed_at)

    def end(self, sid: str, doc: dict) -> None:
        with self._lock:
            s = self._streams.get(sid)
            if s is None or s.end is not None:
                return
            s.end, s.end_at = dict(doc), self.clock()
        self._wake.set()

    def backlog(self) -> bool:
        """A live POST in flight, or chunks waiting to go: the STT lane lets it go first."""
        if self._inflight is not None:
            return True
        with self._lock:
            return any(s.q for s in self._streams.values())

    def wait_idle(self, timeout: float) -> bool:
        """Until the POST in flight (if any) is done."""
        return self._idle.wait(timeout)

    # -- the sender ------------------------------------------------------------------------------------------------------

    def run(self, stop: threading.Event) -> None:
        client = self._client(POST_TIMEOUT_S + 1.0)
        while not stop.is_set():
            with self._lock:
                work = bool(self._streams)
            if not work:
                self._wake.wait(1.0)
                self._wake.clear()
                continue
            t = time.monotonic()
            self.send_once(client)
            stop.wait(max(0.0, POST_EVERY_S - (time.monotonic() - t)))

    def _body(self, now: float) -> tuple[dict | None, list]:
        """What goes in the next POST (and the streams it carries the end of). Late chunks are dropped here. The outbox
        is looked at before the lock is taken, and the base64 is made after it is let go: the capture's chunk() and
        admit() (the reader threads) wait for nothing slower than a few dict operations."""
        waited = self.events_wait()                 # (the outbox's lock and SQLite: never under the lane's lock)
        take: list = []
        with self._lock:
            for sid, s in list(self._streams.items()):
                while s.q and now - s.q[0][0] > CHUNK_MAX_AGE_S:
                    s.q.popleft()
                    self.counts["late"] += 1
                    self._discard(s, 1)
                if s.end is not None and now - s.end_at > END_KEEP_S:
                    del self._streams[sid]
            if waited > EVENT_YIELD_S:
                self.counts["yielded"] += 1
                return None, []
            for sid, s in self._streams.items():
                if s.silent:
                    continue
                docs = [d for _at, d in s.q]
                s.q.clear()
                closing = s.meta.get("closed") is True and s.closed_at is None     # (sent until a POST takes it)
                if not docs and s.end is None and not closing:
                    continue
                take.append((sid, dict(s.meta), docs, dict(s.end) if s.end is not None else None))
        streams, ends = [], []
        for sid, meta, docs, end in take:
            doc = dict(meta, chunks=[dict(d, data=base64.b64encode(d["data"]).decode()) for d in docs])
            if end is not None:
                doc["end"] = end
                ends.append(sid)
            streams.append(doc)
        if not streams:
            return None, []
        return {"v": 1, "station": self.station(), "streams": streams}, ends

    def stop(self, sids) -> int:
        """The hub's `stop` list (its answer to a live POST): each stream listed is cut. Nothing more is taken for it
        (chunk() says False), its queued chunks go, and nothing more is sent for it, not even an end (`dropped` would
        say no clip follows, and a stopped stream may still become one). An unknown sid: nothing."""
        n = 0
        with self._lock:
            for sid in list(sids)[:MAX_STOP]:
                s = self._streams.get(sid) if isinstance(sid, str) else None
                if s is None or s.end is not None:
                    continue
                s.cut, s.end, s.end_at = True, {"outcome": "lost", "clips": []}, self.clock()
                s.silent = True
                self._discard(s, len(s.q))      # (silent: nothing is sent; this keeps `closed` from any later post)
                s.q.clear()
                n += 1
            self.counts["stopped"] += n
        return n

    def send_once(self, client, now: float | None = None) -> bool:
        now = self.clock() if now is None else now
        if self.off or not self.enabled():
            with self._lock:
                self._streams.clear()
            return False
        body, ends = self._body(now)
        if body is None:
            return False
        n = sum(len(s["chunks"]) for s in body["streams"])
        self._inflight = self.clock()
        self._idle.clear()
        try:
            r = client.request("POST", PATH, body, timeout=POST_TIMEOUT_S)
        except Exception as e:  # noqa: BLE001 - best effort: never retried (the ends: until END_KEEP_S)
            took = self.clock() - self._inflight
            self._inflight = None
            self._idle.set()
            self._slow = took > SLOW_POST_S
            self.counts["failed"] += n
            self.counts["post_errors"] += 1
            if getattr(e, "status", None) == 404:
                self.off = True
                self.log("hub link: the hub has no live audio route: live lane off")
            return False
        took = self.clock() - self._inflight
        self._inflight = None
        self._idle.set()
        self._slow = took > SLOW_POST_S
        self.last_post_s = took
        self.counts["posts"] += 1
        self.counts["sent"] += n
        self.counts["bytes"] += sum(len(c["data"]) * 3 // 4 for s in body["streams"] for c in s["chunks"])
        with self._lock:
            for sid in ends:
                s = self._streams.get(sid)
                if s is not None and s.end is not None:
                    del self._streams[sid]
            for doc in body["streams"]:
                s = self._streams.get(doc["sid"])
                if s is not None and doc.get("closed") is True and s.closed_at is None:
                    s.closed_at = self.clock()
        if isinstance(r, dict) and isinstance(r.get("stop"), list):
            self.stop(r["stop"])
        if isinstance(r, dict) and self.on_answer is not None:
            self.on_answer(r)
        return True

    def stats(self) -> dict:
        with self._lock:
            active = sum(1 for s in self._streams.values() if s.end is None)
        return dict(self.counts, streams=active, paused=self.paused(), off=self.off, want=self.want.state())
