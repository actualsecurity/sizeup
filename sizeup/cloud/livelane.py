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
                MAX_STREAMS streams with audio flowing; closed ones (#1036: no slot, no chunks, their end pending) are
                bounded by their source (sizeup/radio/livep25.py MAX_TRACKED, its hold) and END_KEEP_S once ended:
                memory is bounded whatever the uplink does.

Priority on the uplink: events > live > STT inputs.
    events      the lane sends nothing while an event has waited in the outbox over EVENT_YIELD_S (its chunks age out);
                the events have their own thread and connection, so they never queue behind a live POST
    STT inputs  backlog() says a live POST is in flight or chunks wait: the STT lane (StationLink._stt_forward) lets the
                live POST go first. A pre-alert / fireground input (PRE, FIRE) waits for the one POST in flight only;
                the others yield, but still get a POST every STT_MIN_EVERY_S

Phones (#1291): live_want.phone names the keys among `channels` only the app's listens want, phone_first ours among them
(a hub sends them to a station whose caps have "live_phone", sizeup/cloud/station.py).

The cap (#1036 PR 4): MAX_STREAMS concurrent streams with audio still flowing. A stream `closed` (its audio over, its end
pending: close()) holds no slot, and neither does an ended one. Only a key the hub wants now is admitted. At the cap a
stream ranks by (level, kind), as the hub's does (sizeup/cloud/liveaudio.py _rank), from the want at each decision:
    level   PRIORITY if a listener holds its key at Priority (live_want.priority), else NORMAL; under both, a phones'
            key: PHONE_FIRST, else PHONE. An emergency (the stream's `emergency`: a P25 emergency call) ranks as
            PRIORITY, but only on a key a console wants (the admin, #1036): an emergency on a key nobody wants is never
            streamed; on a phones' key it ranks above every other phones' stream, under every console's
    kind    TIERS: paging > fire traffic = P25 > airband
A new stream of a higher rank takes the place of the newest of the lowest rank (its end goes as "lost": the listener
falls back to the clip; it is never marked closed, #1063); at an equal rank the running ones stay and the new one is
refused.
A slow uplink is the phones' to give way on, while a console wants any channel (a key at Normal or above): after one
POST over SLOW_POST_S no new phones' stream is admitted and the lowest one is cut, one more after each POST that took
POST_EVERY_S longer than the one before (the backlog grows), until one is under DRAINED_POST_S or SLOW_AGAIN_S pass
with none over SLOW_POST_S. After a failed POST, one over STRICT_POST_S or a second slow one within
SLOW_AGAIN_S, and at once for a console that starts wanting something in such a spell, every phones' stream is cut
(`lost`: its recording comes as usual) and none is admitted for PHONE_HOLD_S after the last; then one, and one more
every PHONE_RAMP_S, so an uplink that carries few of them loses little finding out. With no console wanting anything
the phones' streams only meet the pause, as any stream. A console's stream that finds new streams paused takes the
lowest phones' one's place.

What a refusal or a drop cost is only logged (#1494), the rules above unchanged by it: a wanted transmission that never went
live (the capture's line, with refusal_text: the reason, a console's or a phones' key, how long the lane went on refusing,
streams up), a stream whose chunks were all gone before a POST took one, each slow spell as it starts and ends (_look_slow),
and the hour's numbers (hour(), in the P25 receiver's hourly line). At most SAY_BURST lines of a kind per SAY_WINDOW_S.

The uplink at the cap (measured, tests/test_livelane_tiers.py): 8 streams of 16-bit PCM are ~180 KB/s (~1.45 Mbit/s)
in the POSTs' JSON with base64, ~45 KB a POST; the worst POST (every queue full after a 2 s stall) ~350 KB, built in
~2 ms. Mu-law, for a hub without live_pcm16, is half that. SLOW_POST_S and POST_TIMEOUT_S hold at 8:
    SLOW_POST_S     a live POST that took over it (or one in flight that long) pauses new streams until a POST is quick
                    again, or until the lane has nothing left to post (no POST would come to lift it: a slow last POST
                    once refused every stream after it). A POST carries the audio of the time the last one took, so
                    with a load of L KB/s, an uplink of B and a round trip R it settles at R / (1 - L/B): over 1 s
                    exactly when B < L / (1 - R), the uplink no longer carrying what streams now (~200 KB/s at 8
                    streams, R 0.1 s), whatever the count
    POST_TIMEOUT_S  = CHUNK_MAX_AGE_S: audio later than that is useless. The worst POST on an uplink that just carries
                    8 streams (~200 KB/s) takes ~1.8 s, inside it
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
MAX_STREAMS = 8                 # (#1036) streams with audio flowing; closed ones hold no slot. P25 peaks 7-10 at once
STREAM_CHUNKS = 8               # 2 s per stream
GAVE_WAY = 64                   # (#1291) sids of phones' streams cut, remembered for the capture
REV_MAX = 2 ** 53 - 1           # the schema's bound on a rev
MAX_CHANNELS = 256              # the schema's bound on a want's channels (the rest are ignored)
MAX_STOP = 64                   # the schema's bound on an answer's stop list
LEASE_MAX_S = 60.0              # a lease the hub sends longer than this is taken as this
STT_MIN_EVERY_S = 1.0           # the STT lane's floor under a live backlog
TIERS = {"paging": 3, "fm": 2, "p25": 2, "airband": 1}     # the kind, at the cap after the level (the hub's KIND_RANK)
PRIORITY, NORMAL = 2, 1         # a wanted key's level (live_want.priority, or an emergency on it); 0: not wanted
PHONE_EMERGENCY, PHONE_FIRST, PHONE = 0.9, 0.75, 0.5    # (#1291) a key only phones want (an emergency on it first)
PHONE_HOLD_S, PHONE_RAMP_S = 10.0, 3.0      # phones' streams all off this long; then one more every PHONE_RAMP_S
STRICT_POST_S, SLOW_AGAIN_S = 3.0, 10.0     # a POST over the one, or a second slow one within the other: all of them
DRAINED_POST_S = 2 * POST_EVERY_S           # after one slow POST: one under this, the backlog is gone
WANT_LOG_WINDOW_S, WANT_LOG_BURST = 60.0, 6    # LiveWant's log lines: at most this many of a kind a minute
SAY_WINDOW_S, SAY_BURST = 600.0, 4      # the lane's own lines, of a kind; the rest counted into the next
WANT_LOG_KEYS = 12              # ... and the first this many channels of a change


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


class LiveWant:
    """What the hub wants streamed now ({rev, lease_s, channels} in its answers). Memory only."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self.rev: int | None = None
        # (keys, until, priority, {phones' key: its level}): swapped whole
        self._set: tuple[frozenset, float, frozenset, dict] = (frozenset(), 0.0, frozenset(), {})
        self.ignored = 0                                            # answers with a lower rev
        self._lock = threading.Lock()                               # (answers come on three threads)
        self.on_change: Callable[[], None] | None = None
        # the station's log (StationLink): the held set's changes ("live want: +fm:South 2 -fm:FG1") and answers
        # ignored for a stale rev, WANT_LOG_BURST lines a minute per kind, the rest counted into the next
        self.log: Callable[[str], None] | None = None
        self._said: dict[str, list] = {}                            # kind -> [window start, lines, not said]

    def update(self, doc) -> bool:
        """One answer's live_want. True if taken. Absent / malformed: nothing changes (the lease runs down). Its optional
        `priority` (#1036, contract #1037): the keys among `channels` a listener holds at Priority; malformed, or a key
        not in `channels`: not Priority (the set is still taken). `phone` and `phone_first` (#1291) are read the same
        way; a key in neither is a console's."""
        if not isinstance(doc, dict):
            return False
        rev, lease, chans = doc.get("rev"), doc.get("lease_s"), doc.get("channels")
        if not _is_int(rev) or not 0 <= rev <= REV_MAX or not isinstance(lease, (int, float)) or isinstance(lease, bool) or lease < 0 \
                or not isinstance(chans, list) or not all(isinstance(c, str) for c in chans):
            return False
        chans = chans[:MAX_CHANNELS]
        def listed(name: str) -> frozenset:
            v = doc.get(name)
            return frozenset(k for k in v[:MAX_CHANNELS] if isinstance(k, str)) if isinstance(v, list) else frozenset()

        prio, phone, first = listed("priority"), listed("phone"), listed("phone_first")
        with self._lock:
            if self.rev is not None and rev < self.rev:
                self.ignored += 1
                held = self.rev
                stale = True
            else:
                stale = False
                was = self._set[0]
                self.rev = rev
                keys = frozenset(chans)
                low = {k: PHONE_FIRST if k in first else PHONE for k in (phone | first) & keys - prio}
                self._set = (keys, self.clock() + min(float(lease), LEASE_MAX_S), prio & keys, low)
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

    def set(self, channels, lease_s: float, rev: int | None = None, priority=(), phone=(), phone_first=()) -> bool:
        """The adapter's form: these channels for lease_s (rev: the next one when not given), `priority`, `phone` and
        `phone_first` among them."""
        return self.update({"rev": (self.rev or 0) + 1 if rev is None else rev, "lease_s": lease_s,
                            "channels": list(channels), "priority": list(priority),
                            "phone": list(phone), "phone_first": list(phone_first)})

    def has_phones(self) -> bool:
        return bool(self._set[3])

    def has_console(self) -> bool:
        """A console wants some channel now (a key at Normal or above)."""
        keys, until, _prio, low = self._set
        return len(keys) > len(low) and self.clock() < until

    def wants(self, key: str) -> bool:
        keys, until = self._set[:2]
        return key in keys and self.clock() < until

    def level(self, key: str) -> float:
        """(#1036) PRIORITY: a listener holds the key at Priority; NORMAL: wanted; PHONE_FIRST, PHONE: by phones alone
        (#1291); 0: not wanted (or the lease ran out)."""
        keys, until, prio, low = self._set
        if key not in keys or self.clock() >= until:
            return 0
        return PRIORITY if key in prio else low.get(key, NORMAL)

    def any(self) -> bool:
        keys, until = self._set[:2]
        return bool(keys) and self.clock() < until

    def snapshot(self) -> tuple[frozenset, float]:
        """(the keys wanted, seconds the lease has left): nothing once it ran out (the P25 wanted file, #1036)."""
        keys, until = self._set[:2]
        left = until - self.clock()
        return (keys, left) if keys and left > 0 else (frozenset(), 0.0)

    def state(self) -> dict:
        keys, until, prio, low = self._set
        left = max(0.0, until - self.clock())
        return {"rev": self.rev, "channels": sorted(keys) if left else [], "priority": sorted(prio) if left else [],
                "phone": sorted(low) if left else [],
                "left_s": round(left, 1)}


@dataclass
class _S:
    meta: dict
    tier: int                       # the kind's (TIERS)
    since: float
    q: deque = field(default_factory=lambda: deque(maxlen=STREAM_CHUNKS))   # (queued at, chunk doc)
    end: dict | None = None
    end_at: float = 0.0
    cut: bool = False
    silent: bool = False            # the hub stopped it: kept (so chunk() says no), never sent again
    closed_at: float | None = None  # (#1036) when a POST the hub answered carried its closed: true (None: not yet)
    posted: bool = False            # a POST that carried its first chunks is over (on_first_post)
    took: bool = False              # ... and one with chunks of it was answered
    gone: dict = field(default_factory=dict)     # its chunks dropped before a POST took them, by why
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
        self._phones_from: float | None = None    # phones' streams are held off until then (None: never were)
        self._gave_way: dict[str, None] = {}      # sids cut or stopped while phones' (GAVE_WAY at most)
        self._slow_at: float | None = None        # the last POST that was slow or failed
        self._mild = False                        # one slow POST beside a console (_easing)
        self._took = 0.0                          # the last answered or failed POST's time
        self._console = False                     # a console wanted something when last looked
        self.off = False                # the hub answered 404: no route (until the caps change)
        self.counts = {"sent": 0, "late": 0, "failed": 0, "overflow": 0, "yielded": 0, "refused_cap": 0,
                       "refused_paused": 0, "refused_unwanted": 0, "cut": 0, "stopped": 0, "posts": 0, "post_errors": 0, "bytes": 0}
        self.last_post_s: float | None = None
        # (sid, s since it was admitted, s the POST took, s since the POST before it: None: the first; answered) once the POST
        # with a stream's first chunks is over: why it started late (sizeup/radio/livep25.py first_post). Not answered: those
        # chunks are gone (never sent again), so the hub has it from the next POST on
        self.on_first_post: Callable[[str, float, float, float | None, bool], None] | None = None
        self._post_end: float | None = None
        # what admit() last refused, for refusal_text(): (the reason, a phones' key (None: not wanted), streams up, when)
        self.last_refused: tuple[str, bool | None, int, float] | None = None
        self._shut: dict[bool, list] = {False: [False, 0.0], True: [False, 0.0]}    # a phones' key -> [new streams refused
        #                                                               for a slow uplink now, since when it is so]
        self._spell: dict | None = None           # the slow spell now: {at, posts, longest, refused, cut}
        self._tally: dict = {"refused": {}, "slow": 0, "longest": 0.0, "never": 0}      # since hour() was last asked
        self._late_said = 0
        self._notes: deque = deque(maxlen=64)   # lines made under the lock, written by flush_log()
        self._said: dict[str, list] = {}          # kind -> [window start, lines, not said]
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

    def standing(self, key: str) -> float:
        """The key's level now (LiveWant.level): the capture's, to see a console take up a phones' channel."""
        return self.want.level(key)

    def blames_phones(self) -> bool:
        """A refusal now may be the phones' doing (the uplink was slow while they were wanted): worth asking again."""
        return self.want.has_phones() and self._slow_spell()

    def _phones_slots(self) -> int:
        """How many phones' streams may flow now."""
        if self._phones_from is None:
            return MAX_STREAMS
        since = self.clock() - self._phones_from
        return 0 if since < 0 else min(MAX_STREAMS, 1 + int(since / PHONE_RAMP_S))

    def gave_way(self, sid: str) -> bool:
        """This stream was cut or stopped while its key was the phones' (a console may have taken it up since)."""
        return sid in self._gave_way

    def _note_cut(self, sid: str, s: _S) -> None:
        """(lock held)"""
        if self._is_phones(s.meta):
            self._gave_way[sid] = None
            while len(self._gave_way) > GAVE_WAY:
                del self._gave_way[next(iter(self._gave_way))]

    def _is_phones(self, meta: dict) -> bool:
        key = meta.get("key")
        return isinstance(key, str) and 0 < self.want.level(key) < NORMAL

    def _cut(self, s: _S) -> None:
        """(lock held) The lane takes this stream's place: it ends `lost`, its queued chunks go."""
        self._note_cut(s.meta.get("sid"), s)
        s.cut, s.end, s.end_at = True, {"outcome": "lost", "clips": []}, self.clock()
        self._drop(s, "cut", len(s.q))
        s.q.clear()
        self.counts["cut"] += 1

    def _easing(self) -> bool:
        """After one slow POST: no new phones' stream. It runs out SLOW_AGAIN_S after the last slow POST (a link whose
        round trip alone is over DRAINED_POST_S would otherwise never end it)."""
        if self._mild and (self._slow_at is None or self.clock() - self._slow_at >= SLOW_AGAIN_S):
            self._mild = False
        return self._mild

    def _slow_spell(self) -> bool:
        return self.paused() or (self._slow_at is not None and self.clock() - self._slow_at < SLOW_AGAIN_S)

    def _look_for_console(self) -> None:
        """(lock held) None wanting anything: the phones' streams are held to nothing. One coming on in a slow spell:
        all of them go at once."""
        has = self.want.has_console()
        came, self._console = has and not self._console, has
        if not has:
            self._phones_from, self._mild = None, False
        elif came and self._slow_spell():
            self._congested()

    def _posted(self, took: float, failed: bool) -> None:
        """(lock held) What a POST's time says about the phones' streams."""
        self._look_for_console()
        now, slow = self.clock(), failed or took > SLOW_POST_S
        before, self._took = self._took, took
        again = self._slow_at is not None and now - self._slow_at < SLOW_AGAIN_S
        if slow:
            self._slow_at = now
        if not self._console:
            return
        if failed or took > STRICT_POST_S or (slow and again):
            self._congested()
        elif slow:
            self._mild = True
            self._cut_lowest_phones()
        elif self._easing():
            if took <= DRAINED_POST_S:
                self._mild = False
            elif took > before + POST_EVERY_S:
                self._cut_lowest_phones()

    def _cut_lowest_phones(self) -> bool:
        """(lock held) The lowest ranked phones' stream with audio flowing (its newest) is cut."""
        up = [s for s in self._streams.values() if self._holds_slot(s) and self._is_phones(s.meta)]
        if not up:
            return False
        self._cut(min(up, key=lambda s: (self._rank(s.meta, s.tier), -s.since)))
        return True

    def _congested(self) -> None:
        """(lock held) Every phones' stream gives way, and they stay off for PHONE_HOLD_S."""
        self._phones_from, self._mild = self.clock() + PHONE_HOLD_S, False
        self._cut_phones()

    def _cut_phones(self) -> None:
        """(lock held)"""
        for s in self._streams.values():
            if s.silent or not self._is_phones(s.meta):
                continue
            if self._holds_slot(s):
                self._cut(s)
            elif s.q or (s.end is None and s.closed_at is None):    # (ended or closed, its audio not all gone yet)
                self._drop(s, "cut", len(s.q))
                s.q.clear()
                s.end, s.end_at = {"outcome": "lost", "clips": []}, self.clock()

    def _rank(self, meta: dict, tier: int) -> tuple[float, int]:
        """(#1036) A stream's place at the cap, from the want now: (its key's level, its kind's tier). An emergency
        ranks as PRIORITY only on a wanted key (an unwanted one is 0, never admitted)."""
        level = self.want.level(meta.get("key")) if isinstance(meta.get("key"), str) else 0
        if level and meta.get("emergency") is True:
            level = PRIORITY if level >= NORMAL else PHONE_EMERGENCY
        return (level, tier)

    def _holds_slot(self, s: _S) -> bool:
        """Audio still flowing: not ended, not `closed` (#1036: a stream waiting for its end holds no slot)."""
        return s.end is None and s.meta.get("closed") is not True

    def _will_post(self) -> bool:
        """(lock held) A POST is still to come: a stream with audio flowing, chunks queued, an end to send (a hub-stopped
        one sends nothing) or a `closed` not yet taken. A closed stream already posted, waiting for its end, is not one:
        a slow closing POST must not hold the pause until that end (up to the hub's 180 s hold)."""
        return any(not s.silent and (s.q or s.end is not None or self._holds_slot(s)
                                     or (s.meta.get("closed") is True and s.closed_at is None))
                   for s in self._streams.values())

    def admit(self, meta: dict) -> bool:
        """A new stream (liveaudio / livep25 _announce). False: not now (the lane off, its key not wanted, a slow uplink,
        the cap). An emergency whose key nobody wants is never admitted, as any unwanted key."""
        self.last_refusal = ""
        if not self.on():
            self.last_refusal = self.why_off() or "off"
            self._refuse(meta, "the lane off")
            return False
        tier = TIERS.get(meta.get("kind"), 0)
        with self._lock:
            mine = self._rank(meta, tier)
            if not mine[0]:
                self.counts["refused_unwanted"] += 1
                self.last_refusal = "its key is not wanted now"
                self._refuse(meta, "not wanted")
                return False
            if (self._slow or self._mild) and self._inflight is None and not self._will_post():
                self._slow = self._mild = False     # (nothing left to post: no quick POST would ever come to lift them)
            self._look_for_console()
            if self.paused():
                # (only a console's is let in, and only in a phones' one's place: the uplink carries no more)
                if mine[0] < NORMAL or not self._cut_lowest_phones():
                    self.counts["refused_paused"] += 1
                    self.last_refusal = "a slow uplink: new streams paused"
                    self._refuse(meta, "a slow uplink")
                    return False
            active = [s for s in self._streams.values() if self._holds_slot(s)]
            if mine[0] < NORMAL and self._easing():
                self.counts["refused_paused"] += 1
                self.last_refusal = "a slow uplink: phones' streams held off"
                self._refuse(meta, "phones held off")
                return False
            if mine[0] < NORMAL and sum(self._is_phones(s.meta) for s in active) >= self._phones_slots():
                if self._phones_slots() < MAX_STREAMS:
                    self.counts["refused_paused"] += 1
                    self.last_refusal = "a slow uplink: phones' streams held off"
                    self._refuse(meta, "phones held off")
                    return False
            if len(active) >= MAX_STREAMS:
                ranked = [(self._rank(s.meta, s.tier), -s.since, s) for s in active]
                lower = [x for x in ranked if x[0] < mine]
                if not lower:
                    self.counts["refused_cap"] += 1
                    self.last_refusal = f"the stream cap: {len(active)} streams up"
                    self._refuse(meta, "the cap")
                    return False
                self._cut(min(lower, key=lambda x: x[:2])[2])            # the lowest rank, its newest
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

    def _drop(self, s: _S, why: str, n: int) -> None:
        """(lock held) _discard, and why, for a stream none of whose audio ever goes (_never_took)."""
        if n > 0:
            s.gone[why] = s.gone.get(why, 0) + n
        self._discard(s, n)

    def chunk(self, sid: str, doc: dict) -> bool:
        """One chunk. False: the stream isn't the lane's (cut, ended, never admitted): stop encoding it."""
        with self._lock:
            s = self._streams.get(sid)
            if s is None or s.end is not None:
                return False
            if len(s.q) == s.q.maxlen:
                self.counts["overflow"] += 1
                self._drop(s, "over the queue", 1)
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
                self._look_slow()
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
                    self._drop(s, "too old", 1)
                if s.end is not None and now - s.end_at > END_KEEP_S:
                    self._never_took(s)
                    del self._streams[sid]
            self._look_for_console()
            if self._phones_from is not None and now < self._phones_from:
                self._cut_phones()          # (one a console left to the phones since)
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
                self._note_cut(sid, s)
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
        try:
            return self._send_once(client, now)
        finally:
            self._look_slow()

    def _send_once(self, client, now: float) -> bool:
        body, ends = self._body(now)
        if body is None:
            return False
        n = sum(len(s["chunks"]) for s in body["streams"])
        cut0 = self.counts["cut"]
        self._inflight = began = self.clock()
        self._idle.clear()
        try:
            r = client.request("POST", PATH, body, timeout=POST_TIMEOUT_S)
        except Exception as e:  # noqa: BLE001 - best effort: never retried (the ends: until END_KEEP_S)
            took = self.clock() - self._inflight
            self._inflight = None
            self._idle.set()
            self._slow = took > SLOW_POST_S
            if getattr(e, "status", None) != 404:
                with self._lock:
                    self._posted(took, True)
            self._after_post(body, began, took, False, cut0)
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
        with self._lock:
            self._posted(took, False)
        self._after_post(body, began, took, True, cut0)
        self.last_post_s = took
        self.counts["posts"] += 1
        self.counts["sent"] += n
        self.counts["bytes"] += sum(len(c["data"]) * 3 // 4 for s in body["streams"] for c in s["chunks"])
        with self._lock:
            for sid in ends:
                s = self._streams.get(sid)
                if s is not None and s.end is not None:
                    self._never_took(s)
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

    def _after_post(self, body: dict, began: float, took: float, answered: bool, cut0: int) -> None:
        """A POST is over, and the lane has judged it (_posted): what it says of the uplink (a slow spell), what each stream had of it, and on_first_post for each
        stream whose first chunks it carried (outside the lock)."""
        now, before, first = self.clock(), self._post_end, []
        self._post_end = began + took
        with self._lock:
            self._tally["longest"] = max(self._tally["longest"], took)
            if not answered or took > SLOW_POST_S:
                self._tally["slow"] += took > SLOW_POST_S
                sp = self._spell
                if sp is None:
                    kb = sum(len(c["data"]) for s in body["streams"] for c in s["chunks"]) / 1024
                    self._spell = sp = {"at": began, "posts": 0, "longest": 0.0, "refused": 0, "cut0": cut0, "say":
                                        f"a POST {'took' if answered else 'failed after'} {took:.1f} s ({kb:.0f} KB of audio, "
                                        f"{len(body['streams'])} streams)"}
                sp["posts"] += 1
                sp["longest"] = max(sp["longest"], took)
            for doc in body["streams"]:
                s = self._streams.get(doc["sid"])
                if s is not None and doc["chunks"]:
                    if answered:
                        s.took = True
                    else:
                        s.gone["in a failed POST"] = s.gone.get("in a failed POST", 0) + len(doc["chunks"])
                if s is not None and doc["chunks"] and not s.posted:
                    s.posted = True
                    first.append((doc["sid"], now - s.since))
        hook = self.on_first_post
        for sid, waited in first if hook is not None else ():
            try:
                hook(sid, waited, took, None if before is None else began - before, answered)
            except Exception:  # noqa: BLE001 - a log line is never in the way
                pass

    # -- what it cost, for the log only (#1494) ---------------------------------------------------------------------------

    def _up(self) -> str:
        n = sum(1 for s in self._streams.values() if self._holds_slot(s))
        return f"{n} stream{'' if n == 1 else 's'}"

    def _refuse(self, meta: dict, why: str) -> None:
        """admit() said no (last_refusal): counted, and kept for refusal_text()."""
        self._tally["refused"][why] = self._tally["refused"].get(why, 0) + 1
        if self._spell is not None and why in ("a slow uplink", "phones held off"):
            self._spell["refused"] += 1
        up = sum(1 for s in list(self._streams.values()) if self._holds_slot(s))
        phones = self._is_phones(meta) if self.want.level(meta.get("key")) else None
        if why in ("a slow uplink", "phones held off"):
            self._note_shut()
        self.last_refused = (self.last_refusal, phones, up, self.clock())

    def refusal_text(self, r: tuple[str, bool | None, int, float]) -> str:
        """A refusal (last_refused) as told once its transmission is over: how long the lane went on refusing after it."""
        why, phones, up, at = r
        text = why + ("" if phones is None else "; a phones' key" if phones else "; a console's key") + f"; {up} up"
        if not why.startswith("a slow uplink"):
            return text
        with self._lock:
            self._note_shut()
            shut, since = self._shut[bool(phones)]
        return text + (f"; still so {self.clock() - at:.1f} s later" if shut else f"; over {max(0.0, since - at):.1f} s later")

    def _note_shut(self) -> None:
        """(lock held) Whether a new stream would be refused now for a slow uplink, a console's and a phones': admit()'s own
        tests, changing nothing."""
        now = self.clock()
        idle = self._inflight is None and not self._will_post()          # (admit() lifts both then)
        paused = self.paused() and not idle
        easing = self._mild and not idle and self._slow_at is not None and now - self._slow_at < SLOW_AGAIN_S
        slots = self._phones_slots()
        up = sum(1 for s in self._streams.values() if self._holds_slot(s) and self._is_phones(s.meta))
        for phones, shut in ((False, paused), (True, paused or easing or (slots < MAX_STREAMS and up >= slots))):
            if self._shut[phones][0] != shut:
                self._shut[phones] = [shut, now]

    def _look_slow(self) -> None:
        """A slow spell said as it starts, and as it ends: once nothing of it holds a new stream off any more."""
        with self._lock:
            self._note_shut()
            sp, now, phones = self._spell, self.clock(), self.want.has_phones()
            if sp is not None:
                hold = 0.0 if self._phones_from is None else max(0.0, self._phones_from - now)
                if sp.get("say"):
                    self._notes.append(("slow", "slow uplink: " + sp.pop("say")
                                        + ("" if not phones else f"; phones' streams held off for {hold:.0f} s" if hold else
                                           "; no new phones' stream" if self._mild else "")))
                elif not self._shut[False][0] and not (phones and self._shut[True][0]):
                    self._spell = None
                    self._notes.append(("over", f"slow uplink over after {now - sp['at']:.1f} s: {sp['posts']} slow or failed "
                                        f"POSTs, the longest {sp['longest']:.1f} s; {sp['refused']} refused, "
                                        f"{self.counts['cut'] - sp['cut0']} cut"))

    def _never_took(self, s: _S) -> None:
        """(lock held) A stream is let go: said if it had audio and no POST ever took any."""
        if s.took or s.silent or not s.gone:
            return
        self._tally["never"] += 1
        gone = ", ".join(f"{n} {why}" for why, n in s.gone.items())
        phones = "a phones' key" if self._is_phones(s.meta) else "a console's key"
        self._notes.append(("never", f"a stream let in never went live: its chunks were all dropped ({gone}); {phones}; "
                                     f"{self._up()} up"))

    def flush_log(self) -> None:
        """The lines made meanwhile, written (the station's state thread: a log that stalls never holds up a POST)."""
        with self._lock:
            notes, self._notes = self._notes, deque(maxlen=64)
        t = self.clock()
        for kind, text in notes:
            w = self._said.get(kind)
            more = 0
            if w is None or t - w[0] >= SAY_WINDOW_S:
                more, self._said[kind] = w[2] if w else 0, [t, 1, 0]
            elif w[1] < SAY_BURST:
                w[1] += 1
            else:
                w[2] += 1
                continue
            try:
                self.log(f"live lane: {text}" + (f" (+{more} not said)" if more else ""))
            except Exception:  # noqa: BLE001 - a log line is never in the way
                pass

    def hour(self) -> str:
        """What the lane refused and dropped (every kind) since this was last asked: "" for nothing."""
        with self._lock:
            t, self._tally = self._tally, {"refused": {}, "slow": 0, "longest": 0.0, "never": 0}
            late, self._late_said = self.counts["late"] - self._late_said, self.counts["late"]
        refused = ", ".join(f"{n} {why}" for why, n in t["refused"].items())
        if not (refused or late or t["slow"] or t["never"]):
            return ""
        return (f"refused {sum(t['refused'].values())}" + (f" ({refused})" if refused else "") + f", {late} chunks dropped late, "
                f"{t['never']} let in and never live, {t['slow']} POSTs over {SLOW_POST_S:g} s, the longest {t['longest']:.1f} s")

    def stats(self) -> dict:
        with self._lock:
            active = sum(1 for s in self._streams.values() if self._holds_slot(s))
            closed = sum(1 for s in self._streams.values() if s.end is None and s.meta.get("closed") is True)
        return dict(self.counts, streams=active, closed=closed, paused=self.paused(), off=self.off,
                    want=self.want.state())
