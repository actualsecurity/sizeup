"""Live audio from the key-up (#986): the hub's relay between the station's live lane and the console's Listen player.

Best effort, in memory, never durable. The stored clip stays the source of truth: nothing here is written to a store,
shown as a row's audio, or sent to speech-to-text, intel, search or an export (the admin's rule on #986). A hub handover
drops every stream; the player waits for the clip then.

Demand first (the admin's rule on #986: live audio only for active listeners). A stream exists only while a signed-in
person has Listen on (armed) and their Listening rules hold the channel at Priority or Normal:

    POST /api/live/want {id, sources: [source key]}   the player's heartbeat (every WANT_EVERY_S while armed; at
                                                      once on a change; {sources: []} when Listen goes off or the tab
                                                      closes). Each listener counts for LISTENER_LEASE_S after its
                                                      last heartbeat -> {ok, lease_s, every_s}
    live_want {rev, lease_s, channels: [key]}         the union, as the station names its channels: "fm:<label>"
                                                      (FM traffic and paging), "airband:<label>", "p25:<system>:<tg>".
                                                      In EVERY answer to the station's state, events and live posts.
                                                      An empty list is the explicit stop; the station lets the set
                                                      run out lease_s after the last answer that carried it. rev is a
                                                      millisecond epoch that only goes up (max(last + 1, now ms)), so a
                                                      new hub process after a handover never answers a lower rev.
                                                      Record off (Settings > Radios) is never in it.

The station's lane (sizeup/radio/*, the radio session):

    POST /api/station/live {v, station, streams: [{sid, kind: fm|paging|airband|p25, key, source, system, channel,
                            talkgroup?, start, provisional, emergency?, chunks: [{seq, t0, ms, codec, data}], end?}]}
         -> {ok, took, dropped: {reason: n}, stop?: [sid], live_want}
         stop: the sids this hub refused or no longer takes (unwanted, Record off, the stream cap): the station stops
         sending them. A sid refused at its start stays refused REFUSED_KEEP_S (never created from a later chunk).
         chunks: 8 kHz mono mu-law ("mulaw8k"), ~250 ms, base64; seq contiguous from 0 (t0 may jump: a page's
         continuation); end: {outcome: clip | dropped | lost, clips: [{id, offset_s, dur_s}]}, sent again for a while
         (taken once). Dropped and counted, never relayed: a channel nobody wants (WANT_GRACE_S after it left the set),
         Record off, another codec, more than MAX_STREAMS at once, a bad chunk.

The ring: per stream at most RING_S of audio or RING_BYTES, all streams at most TOTAL_BYTES (the oldest audio goes
first); an ended stream's ring is kept END_KEEP_S (a GET just starting still gets it; a player that had only
queued it plays the clip), then freed whole; nobody wanting the channel any more frees it at once; one with no chunk for IDLE_LOST_S
ends as "lost". The console's state push carries `live_audio` {on, streams: [...]}: a new stream and its end push at once.

    GET /api/live/<sid>?from=<seq>[&wait=0]   NDJSON, chunked: {"sid", "start", "first"} then one line per chunk
                                              ({seq, t0, ms, codec, data}) as they come, then {"end": {...}}; a blank
                                              line every KEEPALIVE_S while idle. wait=0: what there is, then the answer
                                              ends (the poll fallback). Behind Access as /api/audio; another P25
                                              system's stream only for a reader who may see it (#419: 403). At most
                                              MAX_PER_PERSON at once per person and MAX_LISTENERS in all (429: the
                                              player plays the clip instead).
"""

from __future__ import annotations

import binascii
import json
import os
import re
import threading
import time
from collections import deque
from typing import Callable, Iterator

from sizeup import sourcekeys

CAP = "live_audio"
PATH = "/api/station/live"
WANT_PATH = "/api/live/want"
STREAM_PREFIX = "/api/live/"
MAX_BODY = 1024 * 1024               # one post: 4 streams x a few chunks, base64
LEASE_S = 8                          # the station's lease on a want set
LISTENER_LEASE_S = 6.0               # a listener counts this long after its last heartbeat
WANT_EVERY_S = 2.0                   # the player's heartbeat
WANT_GRACE_S = 3.0                   # chunks for a channel that left the set this recently are still taken
RING_S = 120.0
RING_BYTES = 1024 * 1024
TOTAL_BYTES = 16 * 1024 * 1024       # every ring together: 16 streams x ~90 s of base64 (~11 KB/s each); 0.5 % of 3 GB
MAX_STREAMS = 16                     # active at once, every station: county + MRRS P25 peak ~7-10 at once, plus FM; ended ones in
                                     # their END_KEEP_S hold don't count (a busy fireground: many short exchanges)
MAX_HELD = 48                        # all streams kept, ended ones included (a bound on memory, never reached in use)
REFUSED_KEEP_S = 60.0                # a sid refused at its start stays refused this long (never created mid-way)
MAX_REFUSED = 512
MAX_STOP = 64                        # sids in one answer's "stop"
END_KEEP_S = 10.0                    # an ended stream's ring, for a GET that is just starting; then all of it goes
MAX_WANT_LISTENERS = 200             # heartbeating tabs counted at once (a runaway bound)
IDLE_LOST_S = 10.0
CLOSED_HOLD_S = 60.0                 # a stream "closed" (its audio over, its end pending: a P25 emergency call waits for the
                                     # call's end) waits this long for its end, past IDLE_LOST_S, then ends lost
MAX_PER_PERSON = 2
MAX_LISTENERS = 40
MAX_LISTENERS_PER_PERSON_IDS = 8     # a person's heartbeating tabs counted for the want set (a runaway bound)
MAX_WANT_SOURCES = 400
MAX_WANT_CHANNELS = 256              # the union in live_want, at most (Priority ones first: Want.channels)
PRIORITY, NORMAL = 2, 1                 # a channel's demand: the highest level any listener holds it at
KIND_RANK = {"paging": 3, "fm": 2, "p25": 2, "airband": 1}     # at the stream cap, after demand (the station's tiers)
LISTEN_MAX_S = 180.0                 # one GET at most this long
KEEPALIVE_S = 5.0
WRITE_TIMEOUT_S = 5.0
CODEC = "mulaw8k"
KINDS = ("fm", "paging", "airband", "p25")
OUTCOMES = ("clip", "dropped", "lost")
SID = re.compile(r"[A-Za-z0-9][A-Za-z0-9:._/-]{0,79}")    # at most 80 (contracts/schemas/station-live, and its "stop")
LID = re.compile(r"[A-Za-z0-9_-]{4,40}")
CLIP_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9:._ -]{0,159}")
CHANNEL = re.compile(r"(fm|airband):[A-Za-z0-9][A-Za-z0-9 ./_-]{0,39}|p25:[a-z][a-z0-9_-]{0,23}:\d{1,9}")


def enabled() -> bool:
    """SIZEUP_LIVE_AUDIO=0 turns the hub's side off (no cap, no route: the station's lane stays off)."""
    return os.environ.get("SIZEUP_LIVE_AUDIO", "1").strip().lower() not in ("0", "off", "false", "no")


def station_has(status) -> bool:
    """The station says it streams: "live_audio" in its status' caps (a list of strings; a {live_audio: 1} map too)."""
    caps = status.get("caps") if isinstance(status, dict) else None
    if isinstance(caps, dict):
        return bool(caps.get(CAP))
    return isinstance(caps, list) and CAP in caps


# -- keys ---------------------------------------------------------------------------------------------------------
def channel_of_source(key: str) -> str:
    """The station's channel key for a console source key: fm:<label> as is, air:<label> -> airband:<label>,
    tg:<n> / p25:<system>:<n> -> p25:<system>:<n>. "" for anything else."""
    key = str(key or "")
    got = sourcekeys.parse(key)
    if got is not None:
        return sourcekeys.p25(*got)
    if key.startswith("air:"):
        key = "airband:" + key[4:]
    return key if CHANNEL.fullmatch(key) else ""


def source_of_channel(key: str) -> str:
    """The console's source key for a station channel key (the rows' `source`)."""
    return "air:" + key[8:] if key.startswith("airband:") else key


def record_key(channel: str) -> str:
    """The key Settings > Radios keeps Record under (sizeup/channels.py): the label, "tg:<n>", "p25:<s>:<n>"."""
    if channel.startswith(("fm:", "airband:")):
        return channel.split(":", 1)[1]
    got = sourcekeys.parse(channel)
    return sourcekeys.channel_key(*got) if got else channel


# -- who wants what -----------------------------------------------------------------------------------------------
class Want:
    """The listeners' heartbeats and their union, the station's live_want."""

    def __init__(self, record_ok: Callable[[str], bool] = lambda k: True, clock: Callable[[], float] = time.time,
                 known: Callable[[str], bool] | None = None):
        self.record_ok, self.clock = record_ok, clock
        # known(channel): a channel this hub has (its FM / airband channels, the station's talkgroups); None: any (tests)
        self.known = known
        self._lock = threading.Lock()
        # (person, tab id) -> (channels, the Priority ones among them, expires): one person's tab never takes another's
        self._listeners: dict[tuple[str, str], tuple[frozenset, frozenset, float]] = {}
        self._levels: dict[str, int] = {}                                # channel -> PRIORITY | NORMAL (the union's)
        self._prio: frozenset = frozenset()                              # the union's Priority ones (live_want.priority)
        # may_hear(who, channel): this signed-in person may hear this source (a hook for role-limited sources; the
        # context gate of #419 is applied first, as for clips). None: everyone signed in may (today)
        self.may_hear: Callable[[object, str], bool] | None = None
        self._set: frozenset = frozenset()
        self._left: dict[str, float] = {}                                # channel -> when it left the set
        self.rev = 0
        self.on_change: Callable[[], None] = lambda: None

    def _bump(self) -> None:
        self.rev = max(self.rev + 1, int(self.clock() * 1000))

    def heartbeat(self, lid: str, person: str, sources, context_ok: bool, priority=None, who=None,
                  refused: list | None = None) -> frozenset:
        """A listener's wanted sources now ([] or None: it stopped), `priority` the ones among them its Listening holds at
        Priority. Returns the channels it counts for; a source this person may not hear is left out (in `refused`)."""
        chans = set()
        prio_src = {x for x in (priority or [])[:MAX_WANT_SOURCES] if isinstance(x, str)} if isinstance(priority, list) else set()
        prio = set()
        for s in list(sources or [])[:MAX_WANT_SOURCES]:
            c = channel_of_source(s) if isinstance(s, str) else ""
            if not c:
                continue
            if not self.hears(c, context_ok, who):
                if refused is not None and len(refused) < MAX_WANT_SOURCES:
                    refused.append(s)
                continue
            try:
                if self.known is not None and not self.known(c):
                    continue               # a channel this hub doesn't have: never asked of the station
            except Exception:  # noqa: BLE001 - unknown: not asked
                continue
            chans.add(c)
            if s in prio_src:
                prio.add(c)
        now = self.clock()
        key = (person, lid)
        with self._lock:
            mine = [k for k in self._listeners if k[0] == person and k != key]
            for k in mine[:-(MAX_LISTENERS_PER_PERSON_IDS - 1)] if len(mine) >= MAX_LISTENERS_PER_PERSON_IDS else []:
                self._listeners.pop(k, None)
            if chans and (key in self._listeners or len(self._listeners) < MAX_WANT_LISTENERS):
                self._listeners[key] = (frozenset(chans), frozenset(prio), now + LISTENER_LEASE_S)
            else:
                self._listeners.pop(key, None)
        self.channels()
        return frozenset(chans)

    def hears(self, channel: str, context_ok: bool, who=None) -> bool:
        """This reader may hear this channel live: as its clips (#419: another P25 system's only for a verified reader),
        then the may_hear hook (role-limited sources, later)."""
        if channel.startswith("p25:") and sourcekeys.is_context({"system": channel.split(":")[1]}) and not context_ok:
            return False
        try:
            return self.may_hear is None or bool(self.may_hear(who, channel))
        except Exception:  # noqa: BLE001 - unknown: not heard
            return False

    def level(self, channel: str) -> int:
        """PRIORITY when any listener holds the channel at Priority, NORMAL when only at Normal, 0 when nobody wants it."""
        self.channels()
        with self._lock:
            return self._levels.get(channel, 0)

    def channels(self) -> frozenset:
        """The union now (listeners past their lease dropped, Record off left out); a change moves rev."""
        now = self.clock()
        with self._lock:
            for k in [k for k, v in self._listeners.items() if v[2] <= now]:
                del self._listeners[k]
            union = frozenset(c for v in self._listeners.values() for c in v[0])
            levels = {c: NORMAL for c in union}
            for v in self._listeners.values():
                for c in v[1]:
                    levels[c] = PRIORITY
        try:
            union = frozenset(c for c in union if self.record_ok(record_key(c)))
        except Exception:  # noqa: BLE001 - a settings read never streams what may be off: nothing then
            union = frozenset()
        # (a bound): the Priority ones first, then FM and paging, airband, P25
        rank = {"fm": 0, "airband": 1, "p25": 2}
        union = frozenset(sorted(union, key=lambda c: (-levels.get(c, 0), rank.get(c.split(":", 1)[0], 3), c))[:MAX_WANT_CHANNELS])
        changed = False
        with self._lock:
            if union != self._set:
                for c in self._set - union:
                    self._left[c] = now
                for c in union:
                    self._left.pop(c, None)
                self._set = union
                self._bump()
                changed = True
            self._levels = {c: levels[c] for c in union}
            prio = frozenset(c for c in union if levels[c] == PRIORITY)
            if prio != self._prio:            # (the station lets Priority displace Normal: a change is a new rev)
                self._prio = prio
                if not changed:
                    self._bump()
                    changed = True
            for c in [c for c, t in self._left.items() if now - t > WANT_GRACE_S]:
                del self._left[c]
        if changed:
            self.on_change()
        return union

    def wanted(self, channel: str) -> bool:
        """Chunks for this channel are taken: it is in the set, or left it within WANT_GRACE_S."""
        return channel in self.channels() or channel in self._left

    def signal(self) -> dict:
        chans = self.channels()
        with self._lock:
            if not self.rev:
                self._bump()
            prio = sorted(c for c in chans if c in self._prio)
            return {"rev": self.rev, "lease_s": LEASE_S, "channels": sorted(chans), **({"priority": prio} if prio else {})}

    def listeners(self) -> int:
        self.channels()
        with self._lock:
            return len(self._listeners)


# -- the ring -----------------------------------------------------------------------------------------------------
class Stream:
    __slots__ = ("sid", "kind", "channel", "source", "system", "label", "talkgroup", "start", "provisional",
                 "emergency", "chunks", "bytes", "secs", "next_seq", "first_seq", "gaps", "end", "ended_at", "last_at",
                 "station", "closed", "closed_at")

    def __init__(self, sid: str, kind: str, channel: str, station: str):
        self.sid, self.kind, self.channel, self.station = sid, kind, channel, station
        self.source = source_of_channel(channel)
        self.system = ""
        self.label = ""
        self.talkgroup: int | None = None
        self.start = 0.0
        self.provisional = False
        self.emergency = False
        self.chunks: deque = deque()     # (seq, line bytes, n bytes, ms)
        self.bytes = 0
        self.secs = 0.0
        self.next_seq = 0
        self.first_seq = 0
        self.gaps = 0
        self.end: dict | None = None
        self.ended_at = 0.0
        self.last_at = 0.0
        self.closed = False              # its audio is over, its end pending (CLOSED_HOLD_S)
        self.closed_at = 0.0


class Relay:
    """The streams in memory, their listeners, the counts. ingest() is the station's post; state() the push's
    section; listen() a GET's body."""

    def __init__(self, want: Want | None = None, clock: Callable[[], float] = time.time,
                 log: Callable[[str], None] = print):
        self.want = want or Want(clock=clock)
        self.clock, self.log = clock, log
        self.cond = threading.Condition()
        self.streams: dict[str, Stream] = {}
        self.refused: dict[str, float] = {}          # sid -> until when it stays refused (insertion order: oldest first)
        self.pending_stop: dict[str, list] = {}      # station -> sids displaced by another station's stream (its next answer)
        self.total = 0
        self.counts: dict[str, int] = {}
        self.listening: dict[str, int] = {}          # person -> GETs open
        self.station_live = lambda: False            # the station advertises live_audio (HubApp sets it)
        self.service_of: Callable[[Stream], str] = lambda s: "air" if s.kind == "airband" else "fire" if s.kind in ("fm", "paging") else ""
        self.ours_of: Callable[[dict], bool] = lambda row: False
        self.on_change: Callable[[], None] = lambda: None
        self.cpu_s = 0.0                             # the ingest's own CPU (thread time), for the measurements
        self.want.on_change = self._want_changed

    def _count(self, why: str, n: int = 1) -> None:
        self.counts[why] = self.counts.get(why, 0) + n

    def _want_changed(self) -> None:
        self.sweep()

    # -- the station's post ------------------------------------------------------------------------------------------
    def ingest(self, d, station: str = "") -> dict:
        c0 = time.thread_time()
        if not isinstance(d, dict) or not isinstance(d.get("streams"), list):
            raise ValueError("{streams: [...]}")
        took, dropped, changed = 0, {}, False
        stop: list[str] = []
        with self.cond:
            stop.extend(dict.fromkeys(self.pending_stop.pop(station, [])))

        def drop(why: str, n: int = 1) -> None:
            dropped[why] = dropped.get(why, 0) + n

        now = self.clock()
        with self.cond:
            for k in [k for k, t in self.refused.items() if t <= now]:
                del self.refused[k]

        def refuse(sid: str, why: str, n: int) -> None:
            """Not taken, now or later: this sid is never created from a later chunk, and the answer's "stop" names it."""
            drop(why, n)
            self._refuse_sid(sid, now)
            if sid not in stop:
                stop.append(sid)
        for s in d["streams"][:32]:
            if not isinstance(s, dict):
                drop("bad")
                continue
            sid, kind = s.get("sid"), s.get("kind")
            chunks = s.get("chunks") if isinstance(s.get("chunks"), list) else []
            if not isinstance(sid, str) or not SID.fullmatch(sid) or kind not in KINDS:
                drop("bad", max(1, len(chunks)))
                continue
            channel = self._channel(s, kind)
            if not channel:
                drop("bad", max(1, len(chunks)))
                continue
            try:
                rec = self.want.record_ok(record_key(channel))
            except Exception:  # noqa: BLE001 - unknown: never relayed
                rec = False
            if not rec:                      # Record off: never relayed or served, whatever the station sends
                refuse(sid, "record_off", max(1, len(chunks)))
                changed |= self._forget(sid)
                continue
            with self.cond:
                st = self.streams.get(sid)
                was_refused = st is None and sid in self.refused
            if was_refused:
                if s.get("end") is None:     # (its end, re-sent: nothing to say)
                    refuse(sid, "refused", max(1, len(chunks)))
                continue
            if st is None and not self.want.wanted(channel):
                refuse(sid, "unwanted", max(1, len(chunks)))
                continue
            if st is None:
                if s.get("end") is not None and not chunks:
                    drop("end_unknown")      # an end re-sent for a stream this hub never had (a handover)
                    continue
                start = s.get("start") if isinstance(s.get("start"), (int, float)) and not isinstance(s.get("start"), bool) else now
                mine = self._rank(channel, kind, float(start))
                displaced = None
                with self.cond:
                    active = [x for x in self.streams.values() if x.end is None and not x.closed]
                    full = len(self.streams) >= MAX_HELD
                    if not full and len(active) >= MAX_STREAMS:
                        # at the cap: demand first (wanted at Priority by anyone beats Normal only), then the kind,
                        # then the earlier air time; the weakest active one makes room for a stronger new one
                        weakest = min(active, key=lambda x: self._rank(x.channel, x.kind, x.start))
                        if self._rank(weakest.channel, weakest.kind, weakest.start) < mine:
                            displaced = weakest
                            self._end(weakest, {"outcome": "lost", "clips": []}, now)
                            self._free(weakest)
                        else:
                            full = True
                    if not full:
                        st = self.streams[sid] = Stream(sid, kind, channel, station)
                        st.last_at = now
                if full:
                    refuse(sid, "streams_cap", max(1, len(chunks)))
                    continue
                if displaced is not None:
                    self._count("displaced")
                    self._refuse_sid(displaced.sid, now)
                    if displaced.station == station:
                        if displaced.sid not in stop:
                            stop.append(displaced.sid)
                    else:
                        with self.cond:
                            self.pending_stop.setdefault(displaced.station, []).append(displaced.sid)
                changed = True
            if st.channel != channel:
                refuse(sid, "bad", max(1, len(chunks)))
                continue
            self._meta(st, s)
            if st.end is None and not self.want.wanted(channel):
                refuse(sid, "unwanted", max(1, len(chunks)))   # nobody wants it now: the ring goes, the player gets "lost"
                with self.cond:
                    self._end(st, {"outcome": "lost", "clips": []}, now)
                    self._free(st)
                changed = True
                continue
            for ch in chunks:
                why = self._chunk(st, ch, now)
                if why:
                    drop(why)
                    if why == "after_end" and sid not in stop:
                        stop.append(sid)     # (ended here, e.g. lost after an uplink stall: the rest goes for nothing)
                else:
                    took += 1
            if s.get("closed") is True and not st.closed and st.end is None:
                with self.cond:                  # its audio is complete; its end comes later (off the active cap)
                    st.closed, st.closed_at = True, now
                    self.cond.notify_all()
                changed = True
            if s.get("end") is not None and st.end is None:
                end = self._clean_end(s.get("end"))
                if end is None:
                    drop("bad_end")
                else:
                    with self.cond:
                        self._end(st, end, now)
                    changed = True
        with self.cond:
            self._trim_total()
            self.cond.notify_all()
        for k, v in dropped.items():
            self._count(k, v)
        self._count("taken", took)
        if changed:
            self.on_change()
        self.sweep()
        self.cpu_s += time.thread_time() - c0
        return {"ok": True, "took": took, "dropped": dropped, **({"stop": stop[:MAX_STOP]} if stop else {})}

    @staticmethod
    def _channel(s: dict, kind: str) -> str:
        key = s.get("key")
        if isinstance(key, str) and CHANNEL.fullmatch(key):
            if kind == "p25" and not key.startswith("p25:"):
                return ""
            if kind != "p25" and key.startswith("p25:"):
                return ""
            return key
        if kind == "p25":
            tg = s.get("talkgroup")
            system = s.get("system") or sourcekeys.COUNTY
            if isinstance(tg, int) and not isinstance(tg, bool) and isinstance(system, str) and sourcekeys.SYSTEM.fullmatch(system):
                return sourcekeys.p25(system, tg)
            return ""
        label = s.get("channel")
        if not isinstance(label, str):
            return ""
        key = f"{'airband' if kind == 'airband' else 'fm'}:{label}"
        return key if CHANNEL.fullmatch(key) else ""

    def _meta(self, st: Stream, s: dict) -> None:
        start = s.get("start")
        if isinstance(start, (int, float)) and not isinstance(start, bool) and start > 0 and not st.start:
            st.start = float(start)
        if st.kind == "p25":
            st.system, st.talkgroup = st.channel.split(":")[1], int(st.channel.split(":")[2])
            st.label = str(s.get("channel") or "")[:60]
        else:
            st.system = "airband" if st.kind == "airband" else "analog"
            st.label = st.channel.split(":", 1)[1]
        st.provisional = bool(s.get("provisional"))
        st.emergency = st.emergency or s.get("emergency") is True

    def _chunk(self, st: Stream, ch, now: float) -> str:
        if st.end is not None:
            return "after_end"
        if st.closed:
            return "after_closed"
        if not isinstance(ch, dict):
            return "bad"
        seq, t0, ms, data = ch.get("seq"), ch.get("t0"), ch.get("ms"), ch.get("data")
        if ch.get("codec", CODEC) != CODEC:
            return "codec"
        if (not isinstance(seq, int) or isinstance(seq, bool) or seq < 0 or not isinstance(t0, (int, float))
                or isinstance(t0, bool) or not isinstance(ms, (int, float)) or isinstance(ms, bool) or not 0 < ms <= 500
                or not isinstance(data, str)):
            return "bad"
        if seq < st.next_seq:
            return "duplicate"
        try:
            n = len(binascii.a2b_base64(data))
        except (binascii.Error, ValueError):
            return "bad"
        if n == 0 or n > ms * 8 * 1.25 + 16:
            return "bad"
        if seq > st.next_seq and st.next_seq:
            st.gaps += 1
        line = json.dumps({"seq": seq, "t0": round(float(t0), 3), "ms": ms, "codec": CODEC, "data": data},
                          separators=(",", ":")).encode() + b"\n"
        with self.cond:
            if not st.chunks:
                st.first_seq = seq
            st.chunks.append((seq, line, len(line), ms / 1000))
            st.bytes += len(line)
            st.secs += ms / 1000
            self.total += len(line)
            st.next_seq = seq + 1
            st.last_at = now
            if not st.start:
                st.start = float(t0)
            while st.chunks and (st.secs > RING_S or st.bytes > RING_BYTES):
                self._pop(st)
        return ""

    def _pop(self, st: Stream) -> None:
        _, _, n, secs = st.chunks.popleft()
        st.bytes -= n
        st.secs -= secs
        self.total -= n
        st.first_seq = st.chunks[0][0] if st.chunks else st.next_seq
        self._count("trimmed")

    def _trim_total(self) -> None:
        while self.total > TOTAL_BYTES:
            oldest = min((s for s in self.streams.values() if s.chunks), key=lambda s: s.start, default=None)
            if oldest is None:
                break
            self._pop(oldest)

    @staticmethod
    def _clean_end(e) -> dict | None:
        if not isinstance(e, dict) or e.get("outcome") not in OUTCOMES:
            return None
        clips = []
        for c in (e.get("clips") or [])[:20] if isinstance(e.get("clips"), list) else []:
            if not isinstance(c, dict) or not isinstance(c.get("id"), str) or not CLIP_ID.fullmatch(c["id"]):
                continue
            num = lambda v: float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else 0.0  # noqa: E731
            clips.append({"id": c["id"], "offset_s": round(num(c.get("offset_s")), 3), "dur_s": round(num(c.get("dur_s")), 3)})
        return {"outcome": e["outcome"], "clips": clips if e["outcome"] == "clip" else []}

    def _end(self, st: Stream, end: dict, now: float) -> None:
        """(cond held) The stream's end: its ring stays END_KEEP_S (a GET just starting), then goes whole."""
        if st.end is not None:
            return
        st.end, st.ended_at = end, now
        self._count(f"end_{end['outcome']}")
        self.cond.notify_all()

    def _rank(self, channel: str, kind: str, start: float) -> tuple:
        """A stream's place at the cap (higher stays): its demand (PRIORITY / NORMAL), its kind, then the earlier air time."""
        return (self.want.level(channel), KIND_RANK.get(kind, 0), -start)

    def _free(self, st: Stream) -> None:
        """(cond held) The ring's audio let go at once (the stream's row stays, ended, for the push)."""
        st.chunks.clear()
        self.total -= st.bytes
        st.bytes, st.secs = 0, 0.0

    def _refuse_sid(self, sid: str, now: float) -> None:
        """This sid stays refused REFUSED_KEEP_S (at most MAX_REFUSED kept, the oldest go first)."""
        with self.cond:
            self.refused.pop(sid, None)
            self.refused[sid] = now + REFUSED_KEEP_S
            while len(self.refused) > MAX_REFUSED:
                del self.refused[next(iter(self.refused))]

    def _forget(self, sid: str) -> bool:
        """The stream gone whole; its sid stays refused (a late chunk never makes it again, mid-way)."""
        with self.cond:
            st = self.streams.pop(sid, None)
            if st is None:
                return False
            self.total -= st.bytes
            self._refuse_sid(sid, self.clock())
            self.cond.notify_all()
            return True

    def sweep(self) -> None:
        """Streams quiet for IDLE_LOST_S end as lost; ended ones go after END_KEEP_S; nobody wants a channel any more
        (past the grace): its streams end and their rings go (the ring exists only while there is demand)."""
        now = self.clock()
        changed = False
        with self.cond:
            items = list(self.streams.values())
        for st in items:
            if st.end is None and not self.want.wanted(st.channel):
                with self.cond:
                    self._end(st, {"outcome": "lost", "clips": []}, now)
                    self._free(st)
                changed = True
            elif st.end is None and st.closed and now - st.closed_at > CLOSED_HOLD_S:
                with self.cond:
                    self._end(st, {"outcome": "lost", "clips": []}, now)
                changed = True
            elif st.end is None and not st.closed and now - st.last_at > IDLE_LOST_S:
                with self.cond:
                    self._end(st, {"outcome": "lost", "clips": []}, now)
                changed = True
            elif st.end is not None and now - st.ended_at > END_KEEP_S:
                changed |= self._forget(st.sid)
        if changed:
            self.on_change()

    # -- the console -------------------------------------------------------------------------------------------------
    def state(self) -> dict:
        """The push's live_audio: {on, streams}. on: the station streams and this hub relays (the player sends its
        heartbeat only then)."""
        self.sweep()
        with self.cond:
            items = sorted(self.streams.values(), key=lambda s: s.start)
        out = []
        for st in items:
            row = {"sid": st.sid, "kind": st.kind, "source": st.source, "system": st.system, "channel": st.label,
                   **({"closed": True} if st.closed else {}),
                   "start": round(st.start, 3), "provisional": st.provisional, "emergency": st.emergency,
                   "ended": st.end}
            if st.talkgroup is not None:
                row["talkgroup"] = st.talkgroup
            try:
                row["service"] = self.service_of(st)
                row["ours"] = int(bool(self.ours_of(row)))
            except Exception:  # noqa: BLE001 - a tag never hides a stream
                row.setdefault("service", "")
                row["ours"] = 0
            out.append(row)
        try:
            on = bool(self.station_live())
        except Exception:  # noqa: BLE001
            on = False
        return {"on": on, "streams": out}

    def visible(self, sid: str, context_ok: bool) -> Stream | None:
        with self.cond:
            st = self.streams.get(sid)
        if st is None:
            return None
        if sourcekeys.is_context({"system": st.system}) and not context_ok:
            return None
        return st

    def is_context(self, st: Stream) -> bool:
        return sourcekeys.is_context({"system": st.system})

    def admit(self, person: str) -> bool:
        """A listener's slot (MAX_PER_PERSON each, MAX_LISTENERS in all); False: the player plays the clip."""
        with self.cond:
            if sum(self.listening.values()) >= MAX_LISTENERS or self.listening.get(person, 0) >= MAX_PER_PERSON:
                self._count("listeners_cap")
                return False
            self.listening[person] = self.listening.get(person, 0) + 1
            return True

    def release(self, person: str) -> None:
        with self.cond:
            n = self.listening.get(person, 0) - 1
            if n > 0:
                self.listening[person] = n
            else:
                self.listening.pop(person, None)

    def listen(self, sid: str, from_seq: int = 0, wait: bool = True, stop: Callable[[], bool] = lambda: False,
               max_s: float = LISTEN_MAX_S) -> Iterator[bytes]:
        """A GET's body: the header line, the chunks from from_seq as they come, the end. A stream gone meanwhile (its
        keep ran out) ends as lost."""
        deadline = time.monotonic() + max_s
        with self.cond:
            st = self.streams.get(sid)
            first = st.first_seq if st is not None else 0
            start = st.start if st is not None else 0.0
        yield json.dumps({"sid": sid, "start": round(start, 3), "first": first}, separators=(",", ":")).encode() + b"\n"
        nxt = max(0, int(from_seq))
        said_closed = False              # (a closed stream's answer ends with {"closed": true}: below)
        while True:
            with self.cond:
                st = self.streams.get(sid)
                if (st is not None and wait and st.end is None and not (st.chunks and st.chunks[-1][0] >= nxt)
                        and not (st.closed and not said_closed) and not stop()):
                    self.cond.wait(KEEPALIVE_S)
                    st = self.streams.get(sid)
                if st is None:
                    lines, end, closed = [], {"outcome": "lost", "clips": []}, False
                else:
                    lines = [ln for seq, ln, _, _ in st.chunks if seq >= nxt]
                    if lines:
                        nxt = st.chunks[-1][0] + 1
                    end, closed = st.end, st.closed
            if lines:
                yield b"".join(lines)
            if closed and end is None and not said_closed:
                # every chunk went above: the audio is complete. The answer ends here (its listener slot is let go at
                # once, not after up to CLOSED_HOLD_S); the player learns the end from the push
                yield b'{"closed":true}\n'
                return
            if end is not None:             # (no chunk is taken after the end: all of them went above)
                yield json.dumps({"end": end}, separators=(",", ":")).encode() + b"\n"
                return
            if not wait or stop() or time.monotonic() > deadline:
                return
            if not lines:
                yield b"\n"                  # (keep-alive: proxies keep an idle answer open)

    def panel(self) -> dict:
        """The counts (perf, tests): streams, bytes, listeners, drops by reason."""
        with self.cond:
            return {"streams": len(self.streams), "bytes": self.total, "listening": sum(self.listening.values()),
                    "listeners": self.want.listeners(), "counts": dict(self.counts), "cpu_s": round(self.cpu_s, 4)}
