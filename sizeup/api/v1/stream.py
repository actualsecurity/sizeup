"""GET /api/v1/stream (#561, docs/mobile-api.md section 3.4): the change log as Server-Sent Events, for an app in the
foreground. References only (kind, id, rev), as /api/v1/changes returns them.

    retry: 3000
    event: hello           id: <epoch>-<seq>   data {"epoch","head","server_time"}  (id: where this stream starts)
    event: change          id: <epoch>-<seq>   data {"seq","epoch","kind","id","rev","at","server_time"}
    event: heartbeat       data {"server_time"}              every 15 s idle, no id (it moves no cursor)
    event: close           data {"reason","server_time"}     then the connection ends: reconnect

Resume: `Last-Event-ID: <epoch>-<seq>` (what EventSource sends by itself), or `?after=<seq>&epoch=<e>` (a seq with no
epoch is a 400); with neither, from the head. A cursor of another epoch is a 409 and one older than the log a 410,
before the stream opens (changes.py), so the app resnapshots. `hello` carries an id too, the cursor the stream starts
from: a client that drops before its first change resumes from there and not from a later head. The epoch is new at every start of the hub
(changelog.py): a resume across a restart or deploy is a 409, and a reconnect within one run resumes from the log.

Caps (safeguard 4): two streams per device and the global cap (limits.open_stream), taken by the handler's caller
(V1). A device over its two gets the newest: its oldest stream is closed (reason `superseded`), because a phone that
switched networks leaves a stale stream open until the hub notices. A stream's queue is bounded
(changelog.Subscription): a client that cannot keep up is closed, and resumes from the database. A stream ends
cleanly (event `close`, reason) when the mobile switch or the `stream` flag goes off or the hub drains (stopping),
when it loses its lease (handover), when the log's epoch changes (epoch_changed), when a newer stream of its device
took its slot (superseded), when its device is no longer valid or its person no longer allowed the route: deactivated, demoted, or below its role (revoked),
when it has been open for its maximum age (max_age: 30 minutes, each a little sooner; the app opens a new one)
and when the client closes. It holds its
thread only while it is open: a thread waiting on a Condition, woken by a flush, a heartbeat or the tick
(feed.tick_s, which only checks the stop conditions); an idle stream reads nothing from the database. A stream is a
request in the server's Gate (`inflight`) until it ends: the drain closes the feed first, so the streams end within a
tick and `wait_idle` does not run to its
timeout."""
from __future__ import annotations

import json
import random
import threading
import time
from typing import Callable

from .changelog import AREA_PING, MANNING_PING, BACKLOG_ROWS, MAX_AGE_SPREAD, RETRY_MS, VALID_EVERY_S, ChangeLogClosed, Feed, public
from .changes import one, parse_cursor, unavailable

MIN_WAIT_S = 0.01              # never a zero wait: a loop with nothing to wait for would spin
END_WAIT_S = 0.2               # an evicted stream gets this long to say so and end, then its connection is shut
PAD = b":" + b" " * 1024 + b"\n\n"   # a proxy that holds a response until it has enough passes the first event on (the
#                                      console pads 2 KB; a phone's first event does not need more than this)


class StreamPlan:
    """What the handler answers with: V1 sees it, takes the stream slot and hands the server a Body to run."""

    def __init__(self, feed: Feed, principal, after: int | None):
        self.feed, self.principal, self.after = feed, principal, after
        # may this person still have the route (V1 sets it, handler.py): asked while the stream runs. Unset: no.
        self.allowed: Callable[[], bool] | None = None


def event(name: str, data: dict, id_: str | None = None) -> bytes:
    head = f"id: {id_}\n" if id_ else ""
    return f"{head}event: {name}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n".encode()


def last_event_id(raw: str | None) -> tuple[str | None, str | None]:
    """The `Last-Event-ID` header as (epoch, seq): "<epoch>-<seq>" splits at its last dash. A value with no dash (a bare
    number from an old build or a client of its own) is (None, the whole value): the seq with no epoch, which
    parse_cursor refuses with a 400 `bad_cursor`, as it refuses `?after=` without `?epoch=`. No header: (None, None)."""
    if not raw:
        return None, None
    epoch, sep, seq = raw.rpartition("-")
    return (epoch, seq) if sep else (None, raw)


def handle(ctx) -> tuple[int, object]:
    feed: Feed | None = ctx.changes
    if (refused := unavailable(feed)) is not None:
        return refused
    epoch, seq = last_event_id((ctx.headers.get("Last-Event-ID") or "").strip() or None)
    if seq is None:
        seq, epoch = one(ctx.query, "after"), one(ctx.query, "epoch")
    after, bad = parse_cursor(feed, seq, epoch)
    if bad:
        return bad
    return 200, StreamPlan(feed, ctx.principal, after)


class Body:
    """An open stream. run(write, stop) until it ends; close() gives the slot back, once, whatever happened."""

    sse = True

    def __init__(self, plan: StreamPlan, on_close: Callable[[], None], stop: Callable[[], bool]):
        self.plan, self._on_close, self._stop = plan, on_close, stop
        self._closed = self._evicted = self._cut = False
        self._close_mu = threading.Lock()
        self._valid_at = time.monotonic()
        self._expires = self._valid_at + plan.feed.max_age_s * (1 - MAX_AGE_SPREAD * random.random())
        self._sub = None
        self._ran = False
        self._exited = threading.Event()
        self.shut: Callable[[], None] | None = None          # the server's: shut the connection (ends a blocked write)

    def evict(self) -> None:
        """A newer stream of the same device takes this one's slot: it ends within a tick (reason `superseded`), and its
        slot is given back now (close is once). The caller then calls end()."""
        self._evicted = True
        sub = self._sub
        if sub is not None:
            sub.close()                                      # (wakes it: no wait for the tick)
        self.close()

    def end(self) -> None:
        """An evicted stream's thread ends now, not when its client next takes bytes: a client that reads nothing
        would hold a thread for every stream it opens."""
        if self._exited.wait(END_WAIT_S):
            return
        self._cut = True             # (before shut is read: a server thread that has not set it yet shuts it in run())
        if self.shut is not None:
            self.shut()
            if self._ran:
                self._exited.wait(END_WAIT_S)

    def close(self) -> None:
        """Once, whichever thread gets here first (evict() runs on another request's thread): the check and the set are
        one step under a leaf lock, and _on_close (which takes the handler's lock and the limits') runs outside it."""
        with self._close_mu:
            if self._closed:
                return
            self._closed = True
        self._on_close()

    def run(self, write: Callable[[bytes], None], stop: Callable[[], bool] = lambda: False) -> str:
        """Write until the client goes (write raises: left to the caller), `stop()` or ours says so. Returns why it
        ended (for the log and the close event)."""
        feed = self.plan.feed
        self._ran = True
        sub = self._sub = feed.subscribe()
        try:
            if self._cut and self.shut is not None:
                self.shut()
            try:
                why = self._serve(write, stop, sub)
            except ChangeLogClosed:              # the feed was closed (a drain) under an open stream
                why = "stopping"
            try:
                write(event("close", {"reason": why, "server_time": time.time()}))
            except Exception:  # noqa: BLE001 - the client may be gone: that is the end anyway
                pass
            return why
        finally:
            feed.unsubscribe(sub)
            self._exited.set()

    def _serve(self, write, stop, sub) -> str:
        feed, log = self.plan.feed, self.plan.feed.log
        epoch = log.epoch
        last = self.plan.after if self.plan.after is not None else log.head()
        hello = {"epoch": epoch, "head": log.head(), "server_time": time.time()}
        write(b"retry: %d\n" % RETRY_MS + PAD + event("hello", hello, f"{epoch}-{last}"))
        beat = time.monotonic()
        last, why = self._backlog(write, last, epoch, stop, sub)             # what the cursor missed: from the database
        while not why:                                                        # then only what the recorder announces
            for c in sub.get(self._next_wait(beat)):
                if c.kind in (AREA_PING, MANNING_PING):
                    if feed.visible is not None and feed.visible(self.plan.principal, c):
                        write(event(c.kind, {}))
                        beat = time.monotonic()
                    continue
                if c.seq > last and c.kind in feed.kinds:         # (the backlog read may have had it already)
                    last = c.seq
                    if self._tell(write, c, epoch):
                        beat = time.monotonic()
            if time.monotonic() - beat >= feed.heartbeat_s:
                write(event("heartbeat", {"server_time": time.time()}))
                beat = time.monotonic()
            why = self._why(stop, sub, epoch)
        return why

    def _tell(self, write, c, epoch: str) -> bool:
        feed = self.plan.feed
        if not feed.allowed(self.plan.principal, c):
            return False
        write(event("change", {**public(c, epoch), "server_time": time.time()}, f"{epoch}-{c.seq}"))
        return True

    def _backlog(self, write, last: int, epoch: str, stop, sub) -> tuple[int, str]:
        """The entries after `last`, a page at a time (a stop condition is looked at between pages: a replay of a whole
        log never outlives a revoked device or a drain). Returns (the last seq looked at, why it stopped or "")."""
        feed = self.plan.feed
        while True:
            rows = feed.log.since(last, BACKLOG_ROWS, feed.kinds)
            for c in rows:
                self._tell(write, c, epoch)
            if rows:
                last = rows[-1].seq
            why = self._why(stop, sub, epoch)
            if why or len(rows) < BACKLOG_ROWS:
                return last, why

    def _next_wait(self, beat: float) -> float:
        feed = self.plan.feed
        return min(feed.tick_s, max(MIN_WAIT_S, feed.heartbeat_s - (time.monotonic() - beat)))

    def _why(self, stop, sub, epoch) -> str:
        try:
            return self._why_open(stop, sub, epoch)
        except ChangeLogClosed:                  # the feed was closed (a drain) under an open stream
            return "stopping"

    def _still_allowed(self) -> bool:
        """The device still signed in (feed.valid) and its person still let onto the route. A check that fails: no."""
        feed, allowed = self.plan.feed, self.plan.allowed
        try:
            return bool(feed.valid is not None and feed.valid(self.plan.principal) and allowed is not None and allowed())
        except ChangeLogClosed:
            raise
        except Exception:  # noqa: BLE001
            return False

    def _why_open(self, stop, sub, epoch) -> str:
        feed = self.plan.feed
        if self._evicted:                        # (first: eviction closes the subscription to wake the stream)
            return "superseded"
        if self._stop() or stop() or sub.closed:
            return "stopping"
        if not feed.writable():
            return "handover"
        if sub.dropped:
            return "slow"
        if feed.log.epoch != epoch:
            return "epoch_changed"
        if time.monotonic() >= self._expires:
            return "max_age"
        if time.monotonic() - self._valid_at >= VALID_EVERY_S:
            self._valid_at = time.monotonic()
            if not self._still_allowed():
                return "revoked"
        return ""
