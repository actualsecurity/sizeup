"""Live audio from the key-up (#986): the hub's relay between the station's live lane and the console's Listen player.

Best effort, in memory, never durable. The stored clip stays the source of truth: nothing here is written to a store,
shown as a row's audio, or sent to speech-to-text, intel, search or an export (the admin's rule on #986). A hub handover
drops every stream; the player waits for the clip then.

Demand first (the admin's rule on #986: live audio only for active listeners). A stream exists only while a signed-in
person has Listen on (armed) and their Listening rules hold the channel at Priority or Normal:

    POST /api/live/want {id, seq, sources: [source key]}   the player's heartbeat (every WANT_EVERY_S while armed; at
                                                      once on a change; {sources: []} when Listen goes off or the tab
                                                      closes). Each listener counts for LISTENER_LEASE_S after its
                                                      last heartbeat -> {ok, lease_s, every_s}. seq: the tab's count;
                                                      one overtaken by a later one (out of order) is dropped
    live_want {rev, lease_s, channels: [key]}         the union, as the station names its channels: "fm:<label>"
                                                      (FM traffic and paging), "airband:<label>", "p25:<system>:<tg>".
                                                      In EVERY answer to the station's state, events and live posts.
                                                      An empty list is the explicit stop; the station lets the set
                                                      run out lease_s after the last answer that carried it. rev is a
                                                      millisecond epoch that only goes up (max(last + 1, now ms)), so a
                                                      new hub process after a handover never answers a lower rev.
                                                      Record off (Settings > Radios) is never in it.
    live_want.phone, .phone_first [key]               (#1291) the channels only phones want, and our dispatch and
                                                      fireground among them: the station ranks them under Normal. Sent
                                                      only to a station whose status' caps have "live_phone"; to one
                                                      without, phone-only channels are asked only while the whole set
                                                      stays within STATION_STREAMS

The station's lane (sizeup/radio/*, the radio session):

    POST /api/station/live {v, station, streams: [{sid, kind: fm|paging|airband|p25, key, source, system, channel,
                            talkgroup?, start, provisional, emergency?, quiet_s?, chunks: [{seq, t0, ms, codec, data}], end?}]}
         -> {ok, took, dropped: {reason: n}, stop?: [sid], live_want}
         stop: the sids this hub refused or no longer takes (unwanted, Record off, the stream cap): the station stops
         sending them. A sid refused at its start stays refused REFUSED_KEEP_S (never created from a later chunk).
         chunks: 8 kHz mono, ~250 ms, base64: "pcm16_8k" (int16 little-endian, the clip's own format; a station sends it
         only to a hub with the live_pcm16 cap) or "mulaw8k" (G.711 mu-law, the first); seq contiguous from 0 (t0 may jump: a page's
         continuation); end: {outcome: clip | dropped | lost, clips: [{id, offset_s, dur_s}]}, sent again for a while
         (taken once). Dropped and counted, never relayed: a channel nobody wants (WANT_GRACE_S after it left the set),
         Record off, another codec, more than MAX_STREAMS at once, a bad chunk.

         quiet_s (#1494): the station left out this much of the start, with nothing said in it: chunk 0 begins there. Passed
         on in the GET's first line and the app's `stream` line, so a listener doesn't take it as speech missed.

The ring: per stream at most RING_S of audio or RING_BYTES, all streams at most TOTAL_BYTES (the oldest audio goes
first); an ended stream's ring is kept END_KEEP_S (a GET just starting still gets it; a player that had only
queued it plays the clip), then freed whole; nobody wanting the channel any more frees it at once; one with no chunk for IDLE_LOST_S
ends as "lost". The console's state push carries `live_audio` {on, streams: [...]}: a new stream and its end push at once.

    GET /api/live/<sid>?from=<seq>[&wait=0]   NDJSON, chunked: {"sid", "start", "first", "quiet_s"?} then one line per chunk
                                              ({seq, t0, ms, codec, data}) as they come, then {"end": {...}}; a blank
                                              line every KEEPALIVE_S while idle. wait=0: what there is, then the answer
                                              ends (the poll fallback). codecs=pcm16_8k: the player plays
                                              16-bit PCM; without it a pcm16_8k chunk goes as mu-law (to_mulaw: a tab
                                              still on the player before it). Behind Access as /api/audio; another P25
                                              system's stream only for a reader who may see it (#419: 403). At most
                                              MAX_PER_PERSON at once per person and MAX_LISTENERS in all (429: the
                                              player plays the clip instead).
"""

from __future__ import annotations

import binascii
import hashlib
import json
import math
import os
import re
import threading
import time
from collections import deque
from typing import Callable, Iterator

from sizeup import sourcekeys
# the station's own cap on streams with audio flowing, from where it is defined (#564)
from sizeup.cloud.livelane import MAX_STREAMS as STATION_STREAMS

CAP = "live_audio"
PATH = "/api/station/live"
WANT_PATH = "/api/live/want"
STREAM_PREFIX = "/api/live/"
MAX_BODY = 2 * 1024 * 1024           # one post: 16 streams x 8 chunks of pcm16_8k (5336 base64 bytes each) is 0.7 MB
LEASE_S = 8                          # the station's lease on a want set
LISTENER_LEASE_S = 6.0               # a listener counts this long after its last heartbeat
WANT_EVERY_S = 2.0                   # the player's heartbeat
WANT_GRACE_S = 3.0                   # chunks for a channel that left the set this recently are still taken
RING_S = 120.0
RING_BYTES = 3 * 1024 * 1024         # RING_S of pcm16_8k: 120 s x 21.4 KB/s of NDJSON lines is 2.6 MB
TOTAL_BYTES = 32 * 1024 * 1024       # every ring together: 16 streams x ~90 s of pcm16_8k (~21.4 KB/s each, 30.8 MB); 1 % of 3 GB
MAX_STREAMS = 16                     # active at once, every station: county + MRRS P25 peak ~7-10 at once, plus FM; ended ones in
                                     # their END_KEEP_S hold don't count (a busy fireground: many short exchanges)
MAX_CLOSED = 32                      # closed streams held at once (their end pending); past it the oldest ends lost
MAX_HELD = 64                        # all streams kept: MAX_STREAMS active + MAX_CLOSED closed + ended ones in their
                                     # END_KEEP_S; full, the oldest ended one goes first, then the oldest closed one (never an
                                     # active one)
REFUSED_KEEP_S = 60.0                # a sid refused at its start stays refused this long (never created mid-way)
MAX_REFUSED = 512
MAX_STOP = 64                        # sids in one answer's "stop"
END_KEEP_S = 10.0                    # an ended stream's ring, for a GET that is just starting; then all of it goes
MAX_WANT_LISTENERS = 200             # heartbeating tabs counted at once (a runaway bound)
IDLE_LOST_S = 10.0
CLOSED_HOLD_S = 180.0                # a stream "closed" (its audio over, its end pending: a P25 emergency call waits for the
                                     # WHOLE call's end; later turns come a median 26 s, p90 53 s on, emergencies run longer)
                                     # waits this long for its end, past IDLE_LOST_S, then ends lost
MAX_PER_PERSON = 2
MAX_LISTENERS = 40
MAX_LISTENERS_PER_PERSON_IDS = 8     # a person's heartbeating tabs counted for the want set (a runaway bound)
MAX_WANT_SOURCES = 400
MAX_WANT_CHANNELS = 256              # the union in live_want, at most (Priority ones first: Want.channels)
PRIORITY, NORMAL = 2, 1                 # a channel's demand: the highest level any listener holds it at
# at the stream cap, a channel only phones want: under every console's (ours first, an emergency before that)
PHONE_ONLY, PHONE_FIRST, PHONE_EMERGENCY = 0.5, 0.75, 0.9
PHONE_CAP = "live_phone"             # (the station's caps) it ranks live_want.phone under Normal (#1291)
# `waiting` for a station that ranks them: a channel is named once no slot could be had for it for this long without a
# break, and stays named until one could for this long. Never per transmission (the app sounds tones off this list)
WAIT_ON_S, WAIT_OFF_S = 8.0, 5.0
PHONE_LEASE_S = 12.0                 # a phone's listen counts this long after its last keep (#564)
SENT = -1                            # follow()'s mark: this stream's end has been sent
KIND_RANK = {"paging": 3, "fm": 2, "p25": 2, "airband": 1}     # at the stream cap, after demand (the station's tiers)
LISTEN_MAX_S = 180.0                 # one GET at most this long
KEEPALIVE_S = 5.0
WRITE_TIMEOUT_S = 5.0
CODEC = "mulaw8k"                    # a chunk without a codec (the first stations)
CODECS = {"mulaw8k": 8, "pcm16_8k": 16}     # the codecs relayed: bytes of audio per ms (the size check)
CAP_PCM16 = "live_pcm16"             # (its caps) this hub relays pcm16_8k and its player plays it: the station may send it
QOS_MAX = 20                         # streams in one heartbeat's qos (the player's reports of how each played)
QOS_VALUE_MAX = 100_000              # each qos number at most this (ms, counts): one report never swamps the counts
FETCHED_PER_PERSON = 32              # the sids a person's GETs opened, remembered for their qos (only those count)
FETCHED_PERSONS = 256
QOS_SPREAD_MS = 600                  # a stream whose chunks came this much behind its first one's pace (the player's lead)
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


# -- the counters (#1027): what the relay did, bounded, no user ids, no content -------------------------------------
STAT_KEYS = ("posts", "relayed", "created",
             "drop_unwanted", "drop_record_off", "drop_cap", "drop_displaced", "drop_after_end", "drop_after_closed",
             "drop_bad", "drop_other",
             "end_clip", "end_dropped", "end_lost",
             "end_lost_unwanted", "end_lost_idle", "end_lost_cap", "end_lost_closed_hold", "end_lost_station",
             "stop_unwanted", "stop_record_off", "stop_cap", "stop_displaced", "stop_after_end", "stop_after_closed",
             "stop_bad", "stop_other",
             "displaced", "closed", "closed_lost", "denied_want", "denied_get", "want_lapsed",
             # the players' reports (the heartbeat's qos): streams played, underruns, silence put in (ms), chunks
             # missing, the summed arrival spread (ms), the streams whose spread passed QOS_SPREAD_MS, the summed
             # lead each started at (ms: the player's adaptive lead) and the chunks it could not read
             "q_streams", "q_underruns", "q_gap_ms", "q_seq_gaps", "q_spread_ms", "q_spread_over", "q_lead0_ms",
             "q_bad",
             # ... and the streams a player ended by a watchdog (#1051: stuck, then rescued), by why: its GET quiet
             # (get), its end known but its audio not done (end), gone from the push (gone)
             "q_gaveup", "q_gu_get", "q_gu_end", "q_gu_gone")
GAVEUP_WHY = ("get", "end", "gone")
# the counters the "live" line shows by name when not 0 (want_lapsed, fix/live-lapse: a listener's lease ran out, its
# heartbeat stopped, while a stream was on air on its channel)
EXTRA_KEYS = ("displaced", "closed", "closed_lost", "denied_want", "denied_get", "want_lapsed")
# why a stream ended lost (the `reason=` of the "stream end" line, the end_lost_<reason> counters): unwanted (its channel
# left the wanted set past WANT_GRACE_S), idle (no chunk for IDLE_LOST_S), cap (a stream or held-streams cap pushed it
# out), closed_hold (a closed stream whose end never came), station (the station said lost: its lane stopped, its
# connection or hand-off ended). A hub failover leaves nothing here: the new hub never had the stream (end_unknown)
LOST_WHY = ("unwanted", "idle", "cap", "closed_hold", "station")
DROP_WHY = {"unwanted": "unwanted", "record_off": "record_off", "streams_cap": "cap", "displaced": "displaced",
            "after_end": "after_end", "after_closed": "after_closed",
            "bad": "bad", "bad_end": "bad", "codec": "bad"}      # anything else (duplicate, end_unknown, ...): other
DROP_KEYS = ("unwanted", "record_off", "cap", "displaced", "after_end", "after_closed", "bad", "other")
STAT_MAX_STATIONS = 16               # stations counted apart (the rest: "other"); each keeps STAT_MINUTES buckets
STAT_MINUTES = 61                    # per-minute buckets kept (an hour and the one running)
STATION_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,23}")
LOG_BURST = 20                       # app-log lines of one kind per minute (stream start / end / stop); the rest counted
LOG_WINDOW_S = 60.0
LOG_KEYS = 64                        # kinds of line kept for the limiter (a bound)
STOP_LOGGED = 256                    # sids whose `stop` was logged (once each)


def why_key(why: str) -> str:
    return DROP_WHY.get(why, why if why in DROP_KEYS else "other")


LEVEL_NAME = {2: "priority", 1: "normal"}


def channel_name(key: str) -> str:
    """A channel key's display name: the label of an fm: / airband: key; anything else as is."""
    return key.split(":", 1)[1] if key.startswith(("fm:", "airband:")) else key


def to_mulaw(line: bytes) -> bytes:
    """A ring line, for a player that plays only mu-law: a pcm16_8k chunk as mulaw8k (G.711, bit-exact with the
    station's encoder), anything else as it is. About 20 us a chunk."""
    if b'"codec":"pcm16_8k"' not in line:
        return line
    import base64

    import numpy as np
    d = json.loads(line)
    pcm = np.frombuffer(base64.b64decode(d["data"]), "<i2").astype(np.int32)
    sign = np.where(pcm < 0, 0x80, 0)
    mag = np.minimum(np.abs(pcm), 32635) + 0x84
    exp = np.clip(np.frexp(mag.astype(np.float64))[1] - 8, 0, 7)
    mant = (mag >> (exp + 3)) & 0x0F
    d["codec"], d["data"] = "mulaw8k", base64.b64encode((~(sign | (exp << 4) | mant) & 0xFF).astype(np.uint8).tobytes()).decode()
    return json.dumps(d, separators=(",", ":")).encode() + b"\n"


MAX_PRE_S = 1.0                          # a clip may begin this much before its stream (a joined silent key-up; #1146 sends <= 0.3)

class LiveStats:
    """Per station: totals and per-minute buckets of the relay's counters (STAT_KEYS, a fixed set). At most
    STAT_MAX_STATIONS stations x STAT_MINUTES buckets x len(STAT_KEYS) numbers, whatever arrives."""

    def __init__(self, clock: Callable[[], float] = time.time):
        self.clock = clock
        self._lock = threading.Lock()
        self.stations: dict[str, dict] = {}

    def name(self, raw) -> str:
        """The station's label as counted: its id when it is a plain name, "?" when none, "other" past the bound."""
        raw = raw if isinstance(raw, str) and STATION_NAME.fullmatch(raw) else ("?" if not raw else "other")
        with self._lock:
            if raw in self.stations or len(self.stations) < STAT_MAX_STATIONS:
                return raw
        return "other"

    def _row(self, name: str) -> dict:
        row = self.stations.get(name)
        if row is None:
            if len(self.stations) >= STAT_MAX_STATIONS:
                name = "other"
                row = self.stations.get(name)
            if row is None:
                row = self.stations[name] = {"tot": dict.fromkeys(STAT_KEYS, 0), "min": deque(maxlen=STAT_MINUTES),
                                             "last": 0.0}
        return row

    def add(self, name: str, key: str, n: int = 1) -> None:
        if key not in STAT_KEYS or n <= 0:
            return
        now = self.clock()
        m = int(now // 60)
        with self._lock:
            row = self._row(name)
            row["tot"][key] += n
            if key == "posts":
                row["last"] = now
            if not row["min"] or row["min"][-1][0] != m:
                row["min"].append([m, dict.fromkeys(STAT_KEYS, 0)])
            row["min"][-1][1][key] += n

    def window(self, secs: float) -> dict[str, dict]:
        """{station: {key: n}} over the last secs (whole minutes, the running one included)."""
        first = int(self.clock() // 60) - max(1, int(-(-secs // 60))) + 1
        out = {}
        with self._lock:
            for name, row in self.stations.items():
                t = dict.fromkeys(STAT_KEYS, 0)
                for m, b in row["min"]:
                    if m >= first:
                        for k, v in b.items():
                            t[k] += v
                out[name] = t
        return out

    def posts_per_min(self, name: str, n: int = 5) -> list[int]:
        """POSTs in each of the last n minutes, the running one last."""
        now_m = int(self.clock() // 60)
        with self._lock:
            row = self.stations.get(name)
            by = {m: b["posts"] for m, b in row["min"]} if row else {}
        return [by.get(now_m - i, 0) for i in range(n - 1, -1, -1)]

    def totals(self) -> dict[str, dict]:
        with self._lock:
            return {n: dict(r["tot"]) for n, r in self.stations.items()}

    def last_post(self, name: str) -> float:
        with self._lock:
            row = self.stations.get(name)
            return row["last"] if row else 0.0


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
        # (person, tab id) -> (its last heartbeat's seq, until when it is kept): a heartbeat overtaken by a later one of
        # the same tab (two keepalive POSTs, handled out of order: a closing tab's [] before the beat still in flight)
        # is dropped, never putting the tab back in the set for a lease
        self._seqs: dict[tuple[str, str], tuple[int, float]] = {}
        self._levels: dict[str, int] = {}                                # channel -> PRIORITY | NORMAL (the union's)
        self._prio: frozenset = frozenset()                              # the union's Priority ones (live_want.priority)
        # may_hear(who, channel): this signed-in person may hear this source (a hook for role-limited sources; the
        # context gate of #419 is applied first, as for clips). None: everyone signed in may (today)
        self.may_hear: Callable[[object, str], bool] | None = None
        self._set: frozenset = frozenset()
        self._left: dict[str, float] = {}                                # channel -> when it left the set
        self.rev = 0
        self.changed_at = 0.0                                            # when the set last changed (#1027)
        self.on_change: Callable[[], None] = lambda: None
        self.on_edge: Callable[[int, int], None] = lambda before, after: None   # (#1027) the set's size, before and after
        # channels that left the set because a listener's lease ran out (its heartbeat stopped), not because it said so
        self.on_lapse: Callable[[frozenset], None] = lambda chans: None
        # (diff) any change of the set: (before size, after size, {added: level}, [removed], {key: (old level, new level)})
        self.on_diff: Callable[[int, int, dict, list, dict], None] = lambda *a: None
        self._salt = os.urandom(8)                                       # (an opaque listener id never maps back to a person)
        # the app's listens (#564), apart from the consoles': listen id -> (channels, those of ours first, expires)
        self._phones: dict[str, tuple[frozenset, frozenset, float]] = {}
        self._phone_only: frozenset = frozenset()          # asked of the station for phones alone
        self._phone_since: dict[str, float] = {}           # ... each since when
        self._waiting: frozenset = frozenset()             # wanted by phones alone, not asked of the station for now
        self._ours: frozenset = frozenset()                # ... ours among _phone_only
        self._low: tuple = (frozenset(), frozenset())      # live_want's (phone, phone_first)
        # (#1291) the station ranks phone-only channels under Normal, so all of them are asked of it
        self.ranks_phones: Callable[[], bool] = lambda: False

    def _bump(self) -> None:
        self.rev = max(self.rev + 1, int(self.clock() * 1000))

    def heartbeat(self, lid: str, person: str, sources, context_ok: bool, priority=None, who=None,
                  refused: list | None = None, seq: int | None = None) -> frozenset:
        """A listener's wanted sources now ([] or None: it stopped), `priority` the ones among them its Listening holds at
        Priority. Returns the channels it counts for; a source this person may not hear is left out (in `refused`).
        seq: the tab's heartbeat count (it only goes up); one at or below the last one taken from this tab came late and
        changes nothing (its channels as they stand are returned)."""
        if seq is not None:
            now, key = self.clock(), (person, lid)
            with self._lock:
                for k in [k for k, v in self._seqs.items() if v[1] <= now]:
                    del self._seqs[k]
                last = self._seqs.get(key)
                if last is not None and seq <= last[0]:
                    held = self._listeners.get(key)
                    return held[0] if held else frozenset()
                if key in self._seqs or len(self._seqs) < 4 * MAX_WANT_LISTENERS:
                    self._seqs[key] = (seq, now + 2 * LISTENER_LEASE_S)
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

    def levels(self) -> dict:
        """level() of every wanted channel now, in one go (the dict is replaced on a change, never mutated)."""
        self.channels()
        with self._lock:
            return self._levels

    def phone(self, lid: str, channels, first=(), lease_s: float = PHONE_LEASE_S) -> None:
        """A phone's listen (#564), opened or kept: its station channels, `first` those of them that go first when not
        every phone-only channel gets a place (our dispatch and fireground). It never changes what a console asks for."""
        with self._lock:
            self._phones[lid] = (frozenset(channels), frozenset(first), self.clock() + lease_s)
        self.channels()

    def phone_end(self, lid: str) -> None:
        with self._lock:
            self._phones.pop(lid, None)
        self.channels()

    def phone_only(self) -> frozenset:
        """The channels streaming now for phones alone, as channels() last decided (it computes nothing: the console's
        push asks this)."""
        with self._lock:
            return self._phone_only

    def phone_first(self) -> frozenset:
        """Those of phone_only() that go first (as channels() last decided)."""
        with self._lock:
            return self._ours

    def waiting(self, channels) -> list[str]:
        """Those of `channels` only phones want that are not asked of the station (as channels() last decided)."""
        with self._lock:
            return sorted(self._waiting & frozenset(channels))

    def _phone_room(self, console: frozenset, phones: list, now: float, cap: int) -> tuple[frozenset, ...]:
        """(taken, waiting, ours among taken) among the channels only phones want: as many as `cap` leaves beside the
        consoles'. Ours first, then the most listeners, then the one asked longest (so it doesn't flip)."""
        listeners: dict[str, int] = {}
        first: set = set()
        for chans, ours, _ in phones:
            first |= ours
            for c in chans:
                listeners[c] = listeners.get(c, 0) + 1
        try:
            left = [c for c in listeners if c not in console and self.record_ok(record_key(c))]
        except Exception:  # noqa: BLE001 - as below: a settings read never streams what may be off
            left = []
        with self._lock:
            since = self._phone_since
            left.sort(key=lambda c: (c not in first, -listeners[c], since.get(c, math.inf), c))
        room = max(0, cap - len(console))
        taken = frozenset(left[:room])
        return taken, frozenset(left[room:]), taken & first

    def channels(self) -> frozenset:
        """The union now (listeners past their lease dropped, Record off left out); a change moves rev."""
        now = self.clock()
        with self._lock:
            expired = frozenset()
            for k in [k for k, v in self._listeners.items() if v[2] <= now]:
                expired |= self._listeners.pop(k)[0]
            union = frozenset(c for v in self._listeners.values() for c in v[0])
            levels = {c: NORMAL for c in union}
            for k in [k for k, v in self._phones.items() if v[2] <= now]:
                del self._phones[k]
            phones = list(self._phones.values())
            for v in self._listeners.values():
                for c in v[1]:
                    levels[c] = PRIORITY
        # (a lapse is judged against what anyone still wants, before the filters)
        wanted_any = union | frozenset(c for v in phones for c in v[0])
        try:
            union = frozenset(c for c in union if self.record_ok(record_key(c)))
        except Exception:  # noqa: BLE001 - a settings read never streams what may be off: nothing then
            union = frozenset()
        # (a bound): the Priority ones first, then FM and paging, airband, P25
        rank = {"fm": 0, "airband": 1, "p25": 2}
        union = frozenset(sorted(union, key=lambda c: (-levels.get(c, 0), rank.get(c.split(":", 1)[0], 3), c))[:MAX_WANT_CHANNELS])
        try:
            ranks = bool(self.ranks_phones())
        except Exception:  # noqa: BLE001 - unknown: the reservation
            ranks = False
        taken, waiting, ours = self._phone_room(union, phones, now, MAX_WANT_CHANNELS if ranks else STATION_STREAMS)
        union |= taken                        # (beside the consoles' set, which stays what it was)
        low = (taken, ours) if ranks else (frozenset(), frozenset())
        changed = False
        diff = None
        with self._lock:
            self._phone_only, self._waiting, self._ours = taken, waiting, ours
            self._phone_since = {c: self._phone_since.get(c, now) for c in taken}
            before = len(self._set)          # (a change of level alone: the same size, no edge)
            old_levels = self._levels         # (replaced below, never mutated: no copy per call)
            if union != self._set:
                self.changed_at = now
                for c in self._set - union:
                    self._left[c] = now
                for c in union:
                    self._left.pop(c, None)
                self._set = union
                self._bump()
                changed = True
            self._levels = {c: levels.get(c, NORMAL) for c in union}
            prio = frozenset(c for c in union if self._levels[c] == PRIORITY)
            if prio != self._prio:            # (the station lets Priority displace Normal: a change is a new rev)
                self._prio = prio
                if not changed:
                    self._bump()
                    changed = True
            if low != self._low:              # (a console took a phones' channel up, or left one to them)
                self._low = low
                if not changed:
                    self._bump()
                    changed = True
            for c in [c for c, t in self._left.items() if now - t > WANT_GRACE_S]:
                del self._left[c]
            if changed:
                diff = (before, len(union), {c: self._levels[c] for c in union if c not in old_levels},
                        sorted(c for c in old_levels if c not in union),
                        {c: (old_levels[c], self._levels[c]) for c in union if c in old_levels and old_levels[c] != self._levels[c]})
        if changed:
            self.on_change()
            try:
                self.on_diff(*diff)
            except Exception:  # noqa: BLE001 - a log line is never in the way
                pass
            try:
                self.on_edge(before, len(union))
            except Exception:  # noqa: BLE001 - a log line is never in the way
                pass
        lapsed = expired - wanted_any
        if lapsed:
            try:
                self.on_lapse(lapsed)
            except Exception:  # noqa: BLE001 - a counter is never in the way
                pass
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
            low = {k: sorted(v & chans) for k, v in zip(("phone", "phone_first"), self._low) if v & chans}
            return {"rev": self.rev, "lease_s": LEASE_S, "channels": sorted(chans), **({"priority": prio} if prio else {}),
                    **low}

    def listeners(self) -> int:
        self.channels()
        with self._lock:
            return len(self._listeners)

    def contributions(self) -> list[dict]:
        """Each listener session's wants now (admin debug): an opaque id (a salted hash of the session, never a person),
        its channels with their level and when its lease ends (seconds from now)."""
        self.channels()
        now = self.clock()
        with self._lock:
            items = list(self._listeners.items())
            salt = self._salt
        out = []
        for (person, lid), (chans, prio, exp) in items:
            sid = hashlib.sha256(salt + person.encode() + b"\0" + lid.encode()).hexdigest()[:10]
            out.append({"listener": sid, "lease_left_s": round(max(0.0, exp - now), 1),
                        "channels": [{"key": c, "level": "priority" if c in prio else "normal"} for c in sorted(chans)]})
        return sorted(out, key=lambda r: r["listener"])

    def size(self) -> int:
        return len(self.channels())


# -- the ring -----------------------------------------------------------------------------------------------------
class Stream:
    __slots__ = ("sid", "kind", "first_at", "channel", "source", "system", "label", "talkgroup", "start", "provisional",
                 "emergency", "chunks", "bytes", "secs", "next_seq", "first_seq", "gaps", "end", "ended_at", "last_at",
                 "station", "closed", "closed_at", "born", "taken", "until", "quiet_s")

    def __init__(self, sid: str, kind: str, channel: str, station: str):
        self.sid, self.kind, self.channel, self.station = sid, kind, channel, station
        self.source = source_of_channel(channel)
        self.system = ""
        self.label = ""
        self.talkgroup: int | None = None
        self.start = 0.0
        self.provisional = False
        self.emergency = False
        self.chunks: deque = deque()     # (seq, line bytes, n bytes, seconds, its air time)
        self.first_at: float | None = None   # the air time of the first one that came (#1406)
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
        self.born = 0.0                  # when this hub first saw it (#1027)
        self.taken = 0                   # chunks taken
        self.until = 0.0                 # the air time its chunks reach (#1394)
        self.quiet_s = 0.0               # (#1494) this much of its start left out by the station: nothing said in it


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
        self._fetched: dict[str, dict] = {}         # person -> {sid: None}: the streams their GETs opened (qos)
        self.station_live = lambda: False            # the station advertises live_audio (HubApp sets it)
        self.status_known = lambda: True             # the station has said what it is (HubApp sets it)
        self.kind_of: Callable[[str], str | None] = lambda c: None      # an FM channel's configured kind (HubApp's)
        self.service_of: Callable[[Stream], str] = lambda s: "air" if s.kind == "airband" else "fire" if s.kind in ("fm", "paging") else ""
        self.ours_of: Callable[[dict], bool] = lambda row: False
        self.on_change: Callable[[], None] = lambda: None
        self.cpu_s = 0.0                             # the ingest's own CPU (thread time), for the measurements
        self.want.on_change = self._want_changed
        self.want.on_edge = self._want_edge
        self.want.on_lapse = self._want_lapse
        self.want.on_diff = self._want_diff
        self.name_of: Callable[[str], str] = channel_name   # (the hub sets one that knows the talkgroups' names)
        self.stats = LiveStats(clock)                # (#1027) per station: posts, chunks, streams, stops
        self._kinds: dict[str, str] = {}             # channel -> its last stream's kind (an fm: key may be paging)
        self._shut: dict[str, list] = {}             # phones' channel -> [no slot now, since when, named in waiting]
        self.refused_why: dict[str, str] = {}        # sid -> the drop reason it was refused for (stat key)
        self._lg = threading.Lock()
        self._lw: dict[str, list] = {}               # log kind -> [window start, lines, suppressed]
        self._stop_logged: dict[str, None] = {}
        self._unwanted_n: dict[str, int] = {}        # station -> unwanted chunks since its last log line

    def _count(self, why: str, n: int = 1) -> None:
        self.counts[why] = self.counts.get(why, 0) + n

    # -- what a phone is told is not live (#1291) -----------------------------------------------------------------------
    def waiting(self, channels) -> list[str]:
        """Those of a listen's `channels` that can't be streamed now: not asked of the station (Want.waiting), or, with
        a station that ranks phone-only channels, shut out of its slots for WAIT_ON_S (_look). Nothing before the
        station's first status: what it can't do is not known yet."""
        if not self.status_known():
            return []
        self._look()
        with self.cond:
            shut = {c for c, v in self._shut.items() if v[2]}
        return sorted(set(self.want.waiting(channels)) | (shut & set(channels)))

    def _look(self) -> None:
        """Which of the phones' channels could get no slot now: a station's STATION_STREAMS all flowing, the channel
        none of them, and none of them ranked under it. The station refuses such a transmission before it posts
        anything, so the hub judges by the streams it has; one lost now and then comes as its recording and is never
        named. Looked at after every post and at every ask."""
        phones = self.want.phone_only() if self.want.ranks_phones() else frozenset()
        now = self.clock()
        with self.cond:
            flowing: dict[str, list] = {}
            for st in self.streams.values():
                if st.end is None and not st.closed:
                    flowing.setdefault(st.station, []).append(st)
            full = [v for v in flowing.values() if len(v) >= STATION_STREAMS]
            ours = self.want.phone_first() if full else frozenset()
            levels = self.want.levels() if full else {}          # (once: this runs for every post and every listen)
            floors = [({st.channel for st in v},
                       min(self._rank(st.channel, st.kind, st.start, st.emergency, levels)[:2] for st in v))
                      for v in full]
            for c in [c for c in self._shut if c not in phones]:
                del self._shut[c]
            for c in phones:
                if not c.startswith("fm:"):
                    kind = c.split(":", 1)[0]
                else:                       # (traffic or paging: paging outranks, and a guess could name it wrongly)
                    kind = self.kind_of(c) if floors else None
                    kind = "fm" if kind == "traffic" else kind or self._kinds.get(c)
                mine = (PHONE_FIRST if c in ours else PHONE_ONLY, KIND_RANK.get(kind, 0))
                out = kind is not None and any(c not in on and mine <= floor for on, floor in floors)
                v = self._shut.setdefault(c, [False, now, False])
                if out != v[0]:
                    v[0], v[1] = out, now
                if out != v[2] and now - v[1] >= (WAIT_ON_S if out else WAIT_OFF_S):
                    v[2] = out

    def _want_changed(self) -> None:
        self.sweep()

    # -- what it did (#1027): counters and log lines, never a user, an address or content -------------------------------
    def _say(self, kind: str, text: str, burst: int = LOG_BURST, note: bool = True) -> bool:
        """One app-log line, at most `burst` of a kind per LOG_WINDOW_S; the rest are counted into the next window's
        first line ("+N suppressed"), so a flood never spams the log. True: it was logged."""
        now = self.clock()
        with self._lg:
            w = self._lw.get(kind)
            skipped = 0
            if w is None or now - w[0] >= LOG_WINDOW_S:
                skipped = w[2] if w else 0
                if w is None and len(self._lw) >= LOG_KEYS:
                    return False
                self._lw[kind] = [now, 1, 0]
            elif w[1] < burst:
                w[1] += 1
            else:
                w[2] += 1
                return False
        try:
            self.log(f"live: {text}" + (f" (+{skipped} suppressed)" if skipped and note else ""))
        except Exception:  # noqa: BLE001 - a log line is never in the way
            pass
        return True

    def _want_edge(self, before: int, after: int) -> None:
        if before == 0 and after > 0:
            self._say("edge", f"wanted set empty -> {after} channel{'s' if after != 1 else ''} (a listener is on)", 6)
        elif before > 0 and after == 0:
            self._say("edge", "wanted set -> empty (no listener; the station stops within its lease)", 6)

    def _nm(self, key: str) -> str:
        try:
            return str(self.name_of(key) or key)[:60]
        except Exception:  # noqa: BLE001 - the key is a name
            return key

    def _want_diff(self, before: int, after: int, added: dict, removed: list, levels: dict) -> None:
        """Any change of the wanted set (what the station is told): the size and the channels in and out, and a level
        moving, by display name; never a listener."""
        parts = [f"+{self._nm(c)}" for c in sorted(added)] + [f"-{self._nm(c)}" for c in removed] \
            + [f"{self._nm(c)} {LEVEL_NAME.get(a, a)}->{LEVEL_NAME.get(b, b)}" for c, (a, b) in sorted(levels.items())]
        self._say("diff", f"wanted set {before} -> {after}" + (f" ({', '.join(parts[:12])}{', ...' if len(parts) > 12 else ''})"
                                                              if parts else ""))

    def _want_lapse(self, chans: frozenset) -> None:
        """A listener's lease ran out (its heartbeat stopped: a frozen or closed tab, a network drop) and took channels
        out of the set while a stream was on air on one of them: counted per stream (want_lapsed) and logged."""
        with self.cond:
            hit = [st for st in self.streams.values() if st.end is None and st.channel in chans]
        for st in hit:
            self.stats.add(self.stats.name(st.station), "want_lapsed")
            self._say("lapse", f"listener lease ran out with a stream on air sid={st.sid} kind={st.kind} "
                               "(no heartbeat for the lease: the stream ends)")

    def denied(self, where: str, n: int = 1, station: str = "hub") -> None:
        """(#1027) A signed-in reader refused a source it may not hear: "want" (left out of its heartbeat) or "get"
        (403). Counted under the stream's station (a want: "hub"); never who, never which source."""
        if n <= 0 or where not in ("want", "get"):
            return
        self._count(f"denied_{where}", n)
        self.stats.add(self.stats.name(station), f"denied_{where}", n)
        self._say("denied", f"denied {where} n={n} (a source this reader may not hear)", 6)

    def fetched(self, person: str, sid: str) -> None:
        """A GET of this person opened this stream: its qos will count (player_qos)."""
        with self.cond:
            mine = self._fetched.pop(person, None) or {}
            mine.pop(sid, None)
            mine[sid] = None
            while len(mine) > FETCHED_PER_PERSON:
                del mine[next(iter(mine))]
            self._fetched[person] = mine
            while len(self._fetched) > FETCHED_PERSONS:
                del self._fetched[next(iter(self._fetched))]

    def player_qos(self, items, person: str) -> int:
        """The heartbeat's qos: how each stream played in a player ({sid, u: underruns, gap_ms: silence put in, sg:
        chunks missing, bad: chunks it could not read, sp_ms: the spread of its chunks' lateness, lead0_ms: the lead it
        started at, gu / why: ended by a watchdog and which, ...}), counted under the stream's station ("hub" once its ring is gone): numbers only, never who.
        Only a stream this person's GET opened counts, once; each number at most QOS_VALUE_MAX; at most QOS_MAX a
        heartbeat; a malformed one is skipped. Returns the number taken."""
        if not isinstance(items, list):
            return 0
        n = 0
        num = lambda v: min(QOS_VALUE_MAX, int(v)) if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v < 1e12 else 0  # noqa: E731
        for q in items[:QOS_MAX]:
            if not isinstance(q, dict) or not isinstance(q.get("sid"), str) or not SID.fullmatch(q["sid"]):
                continue
            with self.cond:
                mine = self._fetched.get(person)
                if mine is None or q["sid"] not in mine:
                    continue                     # not a stream this person opened, or counted already
                del mine[q["sid"]]
                st = self.streams.get(q["sid"])
                stn = st.station if st is not None and st.station else "hub"
            stn = self.stats.name(stn)
            sp = num(q.get("sp_ms"))
            for key, v in (("q_streams", 1), ("q_underruns", num(q.get("u"))), ("q_gap_ms", num(q.get("gap_ms"))),
                           ("q_seq_gaps", num(q.get("sg"))), ("q_spread_ms", sp),
                           ("q_spread_over", int(sp > QOS_SPREAD_MS)), ("q_lead0_ms", num(q.get("lead0_ms"))),
                           ("q_bad", num(q.get("bad")))):
                self.stats.add(stn, key, v)
            if q.get("gu"):
                self.stats.add(stn, "q_gaveup", 1)
                if q.get("why") in GAVEUP_WHY:
                    self.stats.add(stn, f"q_gu_{q['why']}", 1)
            n += 1
        return n

    def _started(self, st: Stream, now: float) -> None:
        st.born = now
        if st.channel in self._kinds or len(self._kinds) < MAX_WANT_SOURCES:
            self._kinds[st.channel] = st.kind
        self.stats.add(self.stats.name(st.station), "created")
        self._say("start", f"stream start sid={st.sid} kind={st.kind}")

    def _unwanted_line(self, stn: str, n: int) -> None:
        total = self._unwanted_n.get(stn, 0) + n
        if self._say(f"unwanted:{stn}", f"station={stn} chunks dropped as unwanted n={total} (no listener wants the channel)", 1, False):
            self._unwanted_n.pop(stn, None)
        elif len(self._unwanted_n) < STAT_MAX_STATIONS + 1:
            self._unwanted_n[stn] = total

    def _stop_line(self, sid: str, reason: str) -> None:
        with self._lg:
            if sid in self._stop_logged:
                return
            self._stop_logged[sid] = None
            while len(self._stop_logged) > STOP_LOGGED:
                del self._stop_logged[next(iter(self._stop_logged))]
        self._say("stop", f"stop sent sid={sid} reason={reason}")

    @staticmethod
    def _span(secs: float) -> str:
        return f"{secs / 3600:.0f}h" if secs >= 3000 else f"{secs / 60:.0f}m"

    def live_line(self, window_s: float) -> str | None:
        """The hourly "live 1h:" line (and the first "live 5m:"): None when nothing happened and nothing is wanted."""
        n, listeners, gets = self.want.size(), self.want.listeners(), sum(self.listening.values())
        now = self.clock()
        parts = []
        for name, t in sorted(self.stats.window(window_s).items()):
            if not any(t.values()):
                continue
            drops = " ".join(f"{k}={t['drop_' + k]}" for k in DROP_KEYS if t["drop_" + k])
            stops = " ".join(f"{k}={t['stop_' + k]}" for k in DROP_KEYS if t["stop_" + k])
            last = self.stats.last_post(name)
            parts.append(f"{name}[posts={t['posts']} last={f'{now - last:.0f}s' if last else '-'} relayed={t['relayed']}"
                         + (f" drop[{drops}]" if drops else "") + f" streams={t['created']} ended[clip={t['end_clip']} "
                         f"dropped={t['end_dropped']} lost={t['end_lost']}]"
                         + (" lost[" + " ".join(f"{w}={t['end_lost_' + w]}" for w in LOST_WHY if t["end_lost_" + w]) + "]"
                            if t["end_lost"] else "") + (f" stop[{stops}]" if stops else "")
                         + "".join(f" {k}={t[k]}" for k in EXTRA_KEYS if t[k])
                         + (f" player[streams={t['q_streams']} underruns={t['q_underruns']} gap={t['q_gap_ms'] / 1000:.1f}s"
                            f" missing={t['q_seq_gaps']} spread_avg={t['q_spread_ms'] // t['q_streams']}ms"
                            f" spread>{QOS_SPREAD_MS}ms={t['q_spread_over']} lead0_avg={t['q_lead0_ms'] // t['q_streams']}ms"
                            + (f" unreadable={t['q_bad']}" if t["q_bad"] else "")
                            + (f" gaveup={t['q_gaveup']}("
                               + " ".join(f"{w}={t['q_gu_' + w]}" for w in GAVEUP_WHY if t["q_gu_" + w]) + ")"
                               if t["q_gaveup"] else "") + "]"
                            if t["q_streams"] else "") + "]")
        if not parts and not (n or listeners or gets):
            return None
        return f"live {self._span(window_s)}: wanted={n} listeners={listeners} gets={gets} " + " ".join(parts)

    def live_snapshot(self) -> dict:
        """GET /api/cad/perf's "live": per station the counters (since the start, last 5 min, last hour), the POSTs of
        each of the last 5 minutes and the last POST's age; the wanted set; the listeners and the open GETs."""
        now = self.clock()
        tot, m5, h1 = self.stats.totals(), self.stats.window(300), self.stats.window(3600)
        stations = {}
        for name in sorted(tot):
            last = self.stats.last_post(name)
            stations[name] = {"last_post_age_s": round(now - last, 1) if last else None,
                              "posts_per_min": self.stats.posts_per_min(name), "total": tot[name], "m5": m5.get(name, {}),
                              "h1": h1.get(name, {})}
        n = self.want.size()
        sig = self.want.signal()
        sent = {"rev": sig["rev"], "channels": [{"key": c, "name": self._nm(c)} for c in sig["channels"]],
                "priority": sig.get("priority", [])}
        return {"wanted": n, "wanted_changed_age_s": round(now - self.want.changed_at, 1) if self.want.changed_at else None,
                "listeners": self.want.listeners(), "gets_open": sum(self.listening.values()), "stations": stations,
                "want": {"listeners": self.want.contributions(), "sent": {st: sent for st in sorted(tot)} or {"all": sent}}}

    # -- the station's post ------------------------------------------------------------------------------------------
    def ingest(self, d, station: str = "") -> dict:
        c0 = time.thread_time()
        stn = self.stats.name(station)
        self.stats.add(stn, "posts")                 # (#1027) every post counts, whatever it holds
        if not isinstance(d, dict) or not isinstance(d.get("streams"), list):
            raise ValueError("{streams: [...]}")
        took, dropped, changed = 0, {}, False
        stop: list[str] = []
        sdrop: dict[str, int] = {}                   # the drops by the stats' reasons (DROP_KEYS)
        stop_why: dict[str, str] = {}                # sid -> why it is told to stop
        with self.cond:                              # displaced by another station's stream since this one's last post
            for sid in dict.fromkeys(self.pending_stop.pop(station, [])):
                stop.append(sid)
                stop_why[sid] = "displaced"

        def drop(why: str, n: int = 1, stat: str | None = None) -> None:
            dropped[why] = dropped.get(why, 0) + n
            k = why_key(stat or why)
            sdrop[k] = sdrop.get(k, 0) + n

        now = self.clock()
        with self.cond:
            for k in [k for k, t in self.refused.items() if t <= now]:
                del self.refused[k]
                self.refused_why.pop(k, None)

        def refuse(sid: str, why: str, n: int, stat: str | None = None) -> None:
            """Not taken, now or later: this sid is never created from a later chunk, and the answer's "stop" names it.
            stat: the reason as counted (a re-sent chunk of a refused sid counts under the reason it was refused for)."""
            drop(why, n, stat)
            self._refuse_sid(sid, now, None if stat else why)
            if sid not in stop:
                stop.append(sid)
                stop_why[sid] = why_key(stat or why)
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
                    refuse(sid, "refused", max(1, len(chunks)), self.refused_why.get(sid, "other"))
                continue
            if st is None and not self.want.wanted(channel):
                refuse(sid, "unwanted", max(1, len(chunks)))
                continue
            if st is None:
                if s.get("end") is not None and not chunks:
                    drop("end_unknown")      # an end re-sent for a stream this hub never had (a handover)
                    continue
                start = s.get("start") if isinstance(s.get("start"), (int, float)) and not isinstance(s.get("start"), bool) else now
                mine = self._rank(channel, kind, float(start), s.get("emergency") is True)
                displaced = None
                with self.cond:
                    active = [x for x in self.streams.values() if x.end is None and not x.closed]
                    full = len(self.streams) >= MAX_HELD and not self._make_room(now)
                    # a stream closed in its first post (its audio complete already) is off the cap, as any closed one
                    if not full and len(active) >= MAX_STREAMS and s.get("closed") is not True:
                        # at the cap: demand first (wanted at Priority by anyone beats Normal only), then the kind;
                        # the weakest active one (the latest air time among its equals) makes room only for a new one
                        # of a higher level or kind: on a tie the active one stays (a listener may be hearing it, and
                        # air times from two stations' clocks are never compared to take it away)
                        weakest = min(active, key=lambda x: self._rank(x.channel, x.kind, x.start, x.emergency))
                        if self._rank(weakest.channel, weakest.kind, weakest.start, weakest.emergency)[:2] < mine[:2]:
                            displaced = weakest
                            self._end(weakest, {"outcome": "lost", "clips": []}, now, "cap")
                            self._free(weakest)
                        else:
                            full = True
                    if not full:
                        st = self.streams[sid] = Stream(sid, kind, channel, station)
                        st.last_at, st.quiet_s = now, self._quiet(s)
                if full:
                    refuse(sid, "streams_cap", max(1, len(chunks)))
                    continue
                if displaced is not None:
                    self._count("displaced")
                    self._refuse_sid(displaced.sid, now, "displaced")
                    self.stats.add(self.stats.name(displaced.station), "displaced")
                    self._say("displaced", f"stream displaced sid={displaced.sid} kind={displaced.kind} by sid={sid} "
                                           f"kind={kind} (the stream cap: a stronger demand)")
                    if displaced.station == station:
                        if displaced.sid not in stop:
                            stop.append(displaced.sid)
                            stop_why[displaced.sid] = "displaced"
                    else:
                        with self.cond:
                            q = self.pending_stop.get(displaced.station)
                            if q is None and len(self.pending_stop) < STAT_MAX_STATIONS:
                                q = self.pending_stop[displaced.station] = []
                            if q is not None:
                                q.append(displaced.sid)
                                del q[:-MAX_STOP]        # (the oldest go first: its refusal still answers a later chunk)
                self._started(st, now)
                changed = True
            if st.channel != channel:
                refuse(sid, "bad", max(1, len(chunks)))
                continue
            self._meta(st, s)
            if st.end is None and not self.want.wanted(channel):
                refuse(sid, "unwanted", max(1, len(chunks)))   # nobody wants it now: the ring goes, the player gets "lost"
                with self.cond:
                    self._end(st, {"outcome": "lost", "clips": []}, now, "unwanted")
                    self._free(st)
                changed = True
                continue
            for ch in chunks:
                why = self._chunk(st, ch, now)
                if why:
                    # (a displaced stream is ended here: its later chunks count as displaced, not after_end)
                    was = self.refused_why.get(sid) if why == "after_end" else None
                    drop(why, 1, was)
                    if why == "after_end" and sid not in stop:
                        stop.append(sid)
                        stop_why[sid] = was or "after_end"     # (ended here, e.g. lost after an uplink stall: the rest goes for nothing)
                else:
                    took += 1
                    st.taken += 1
            if s.get("closed") is True and not st.closed and st.end is None:
                with self.cond:                  # its audio is complete; its end comes later (off the active cap)
                    st.closed, st.closed_at = True, now
                    self.cond.notify_all()
                self.stats.add(self.stats.name(st.station), "closed")
                self._cap_closed(now)
                changed = True
            if s.get("end") is not None and st.end is None:
                end = self._clean_end(s.get("end"))
                if end is None:
                    drop("bad_end")
                else:
                    with self.cond:
                        self._end(st, end, now, "station")
                    changed = True
        with self.cond:
            self._trim_total()
            self.cond.notify_all()
        for k, v in dropped.items():
            self._count(k, v)
        self._count("taken", took)
        self.stats.add(stn, "relayed", took)
        for k, v in sdrop.items():
            self.stats.add(stn, "drop_" + k, v)
        for sid in stop[:MAX_STOP]:
            self.stats.add(stn, "stop_" + stop_why.get(sid, "other"))
            self._stop_line(sid, stop_why.get(sid, "other"))
        if sdrop.get("unwanted"):
            self._unwanted_line(stn, sdrop["unwanted"])
        if changed:
            self.on_change()
        self.sweep()
        self._look()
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

    @staticmethod
    def _quiet(s: dict) -> float:
        """(#1494) The stream's `quiet_s`; 0 (nothing said: a listener that starts late missed it) without one."""
        q = s.get("quiet_s")
        ok = isinstance(q, (int, float)) and not isinstance(q, bool) and math.isfinite(q) and q > 0
        return round(float(q), 3) if ok else 0.0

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
        codec = ch.get("codec", CODEC)
        if not isinstance(codec, str) or codec not in CODECS:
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
        if n == 0 or n > ms * CODECS[codec] * 1.25 + 16 or (codec == "pcm16_8k" and n % 2):
            return "bad"
        if seq > st.next_seq and st.next_seq:
            st.gaps += 1
        line = json.dumps({"seq": seq, "t0": round(float(t0), 3), "ms": ms, "codec": codec, "data": data},
                          separators=(",", ":")).encode() + b"\n"
        with self.cond:
            if not st.chunks:
                st.first_seq = seq
            st.chunks.append((seq, line, len(line), ms / 1000, float(t0)))
            if st.first_at is None:
                st.first_at = float(t0)
            st.bytes += len(line)
            st.secs += ms / 1000
            self.total += len(line)
            st.next_seq = seq + 1
            st.until = max(st.until, float(t0) + ms / 1000)
            st.last_at = now
            if not st.start:
                st.start = float(t0)
            while st.chunks and (st.secs > RING_S or st.bytes > RING_BYTES):
                self._pop(st)
        return ""

    def _pop(self, st: Stream) -> None:
        _, _, n, secs, _ = st.chunks.popleft()
        st.bytes -= n
        st.secs -= secs
        self.total -= n
        st.first_seq = st.chunks[0][0] if st.chunks else st.next_seq
        self._count("trimmed")

    def _trim_total(self) -> None:
        """(cond held) Past TOTAL_BYTES the oldest audio goes: phones' before any console's; of each, an ended stream's
        first, then a closed one's, an active one's last (closed streams never push out an active one)."""
        phones = self.want.phone_only()
        tier = lambda s: (s.channel not in phones, 0 if s.end is not None else 1 if s.closed else 2)   # noqa: E731
        while self.total > TOTAL_BYTES:
            oldest = min((s for s in self.streams.values() if s.chunks), key=lambda s: (tier(s), s.start), default=None)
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
            off, dur = c.get("offset_s"), c.get("dur_s")
            if any(not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v) for v in (off, dur)):
                continue                         # a clip missing from the end just plays: the safe side
            # a clip may begin before its stream (a P25 clip's joined silent key-up, up to ~0.3 s): a negative offset_s is
            # kept (up to MAX_PRE_S before: more would be speech the stream never carried). A clip of no length, or one that ended before the stream began, cannot be right:
            # dropped, so it plays rather than being marked heard
            if dur <= 0 or off + dur <= 0 or off < -MAX_PRE_S:
                continue
            clips.append({"id": c["id"], "offset_s": round(float(off), 3), "dur_s": round(float(dur), 3)})
        return {"outcome": e["outcome"], "clips": clips if e["outcome"] == "clip" else []}

    def _end(self, st: Stream, end: dict, now: float, reason: str = "station") -> None:
        """(cond held) The stream's end: its ring stays END_KEEP_S (a GET just starting), then goes whole. reason: why a
        lost one was lost (LOST_WHY), logged and counted; not part of the end the players get."""
        if st.end is not None:
            return
        st.end, st.ended_at = end, now
        self._count(f"end_{end['outcome']}")
        self.stats.add(self.stats.name(st.station), f"end_{end['outcome']}")
        why = ""
        if end["outcome"] == "lost":
            reason = reason if reason in LOST_WHY else "station"
            self._count(f"end_lost_{reason}")
            self.stats.add(self.stats.name(st.station), f"end_lost_{reason}")
            why = f" reason={reason}"
        self._say("end", f"stream end sid={st.sid} kind={st.kind} outcome={end['outcome']} "
                         f"dur={max(0.0, now - (st.born or now)):.1f}s chunks={st.taken}{why}")
        self.cond.notify_all()

    def _rank(self, channel: str, kind: str, start: float, emergency: bool = False, levels: dict | None = None) -> tuple:
        """A stream's place at the cap (higher stays): its demand (PRIORITY / NORMAL), its kind, then the earlier air time.
        An emergency on a channel someone hears ranks as Priority (the admin, #1035: "emergency = priority when its on a
        talkgroup freq or channel we are listening to"); nobody wanting it, it is never taken at all (ingest)."""
        level = self.want.level(channel) if levels is None else levels.get(channel, 0)
        if level and channel in self.want.phone_only():
            low = PHONE_EMERGENCY if emergency else PHONE_FIRST if channel in self.want.phone_first() else PHONE_ONLY
            return (low, KIND_RANK.get(kind, 0), -start)
        return (PRIORITY if emergency and level else level, KIND_RANK.get(kind, 0), -start)

    def _end_closed(self, st: Stream, now: float, why: str, reason: str = "cap") -> None:
        """(cond held) A closed stream given up: ended lost, counted and logged."""
        self._end(st, {"outcome": "lost", "clips": []}, now, reason)
        self.stats.add(self.stats.name(st.station), "closed_lost")
        self._say("closed_lost", f"closed stream never ended sid={st.sid} kind={st.kind} ({why}: lost)")

    def _cap_closed(self, now: float) -> None:
        """At most MAX_CLOSED closed streams held: past it the oldest closed one ends lost, phones' first."""
        with self.cond:
            phones = self.want.phone_only()
            held = sorted((x for x in self.streams.values() if x.closed and x.end is None),
                          key=lambda x: (x.channel not in phones, x.closed_at))
            for x in held[:max(0, len(held) - MAX_CLOSED)]:
                self._end_closed(x, now, f"more than {MAX_CLOSED} closed")

    def _make_room(self, now: float) -> bool:
        """(cond held) MAX_HELD reached: the oldest ended stream goes (past or within its END_KEEP_S), else the oldest
        closed one ends lost and goes (phones' first). Never an active one: False then."""
        ended = [x for x in self.streams.values() if x.end is not None]
        if ended:
            self._forget(min(ended, key=lambda x: x.ended_at).sid)
            return True
        shut = [x for x in self.streams.values() if x.closed]
        if shut:
            phones = self.want.phone_only()
            x = min(shut, key=lambda x: (x.channel not in phones, x.closed_at))
            self._end_closed(x, now, "the held streams full")
            self._forget(x.sid)
            return True
        return False

    def _free(self, st: Stream) -> None:
        """(cond held) The ring's audio let go at once (the stream's row stays, ended, for the push)."""
        st.chunks.clear()
        self.total -= st.bytes
        st.bytes, st.secs = 0, 0.0

    def _refuse_sid(self, sid: str, now: float, why: str | None = None) -> None:
        """This sid stays refused REFUSED_KEEP_S (at most MAX_REFUSED kept, the oldest go first). why: the reason, kept
        for the stats (the first refusal's stays)."""
        with self.cond:
            self.refused.pop(sid, None)
            self.refused[sid] = now + REFUSED_KEEP_S
            if why:
                self.refused_why[sid] = why_key(why)
            while len(self.refused) > MAX_REFUSED:
                old = next(iter(self.refused))
                del self.refused[old]
                self.refused_why.pop(old, None)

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
                    self._end(st, {"outcome": "lost", "clips": []}, now, "unwanted")
                    self._free(st)
                changed = True
            elif st.end is None and st.closed and now - st.closed_at > CLOSED_HOLD_S:
                with self.cond:
                    self._end_closed(st, now, f"no end within {CLOSED_HOLD_S:.0f}s", "closed_hold")
                changed = True
            elif st.end is None and not st.closed and now - st.last_at > IDLE_LOST_S:
                with self.cond:
                    self._end(st, {"outcome": "lost", "clips": []}, now, "idle")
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
        phones = self.want.phone_only()      # (a console is shown what consoles hear, as before the app listened)
        with self.cond:
            items = sorted((s for s in self.streams.values() if s.channel not in phones), key=lambda s: s.start)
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
               max_s: float = LISTEN_MAX_S, codecs: frozenset = frozenset()) -> Iterator[bytes]:
        """A GET's body: the header line, the chunks from from_seq as they come, the end. A stream gone meanwhile (its
        keep ran out) ends as lost. codecs: what the player said it plays besides mulaw8k (its GET's `codecs`); a
        pcm16_8k chunk to a player that didn't say so (a tab still on the player before it) goes as mu-law."""
        mulaw_only = "pcm16_8k" not in codecs
        deadline = time.monotonic() + max_s
        nxt = max(0, int(from_seq))
        said_closed = False              # (a closed stream's answer ends with {"closed": true}: below)
        head = b""                       # the header, sent once: read under the same lock as the first chunks (#1192)
        while True:
            with self.cond:
                st = self.streams.get(sid)
                if (head and st is not None and wait and st.end is None and not (st.chunks and st.chunks[-1][0] >= nxt)
                        and not (st.closed and not said_closed) and not stop()):
                    self.cond.wait(KEEPALIVE_S)
                    st = self.streams.get(sid)
                if not head:
                    # the ring's first seq and its first chunks at one moment: a trim between them would look to the
                    # player like a chunk that never came (a seq gap: a false hole, its clip played again)
                    first = st.first_seq if st is not None else 0
                    start = st.start if st is not None else 0.0
                    quiet = {"quiet_s": st.quiet_s} if st is not None and st.quiet_s else {}
                    head = json.dumps({"sid": sid, "start": round(start, 3), "first": first, **quiet},
                                      separators=(",", ":")).encode() + b"\n"
                    yield_head = True
                else:
                    yield_head = False
                if st is None:
                    lines, end, closed, whole = [], {"outcome": "lost", "clips": []}, False, False
                else:
                    # every chunk from here to the last one taken still in the ring (none freed or trimmed away)
                    whole = [seq for seq, *_ in st.chunks if seq >= nxt] == list(range(nxt, st.next_seq))
                    lines = [ln for seq, ln, *_ in st.chunks if seq >= nxt]
                    if lines:
                        nxt = st.chunks[-1][0] + 1
                    end, closed = st.end, st.closed
            if yield_head:
                yield head
            if lines:
                yield b"".join(to_mulaw(ln) if mulaw_only else ln for ln in lines)
            if closed and not said_closed and end is None and not whole:
                # closed, its end pending, but its ring no longer holds the rest (trimmed): never "complete" (the
                # player would take the clip as heard): lost here, so the clip plays from where live stopped
                yield json.dumps({"end": {"outcome": "lost", "clips": []}}, separators=(",", ":")).encode() + b"\n"
                return
            if closed and not said_closed and (end is None or (end.get("outcome") == "lost" and whole)):
                # every chunk went above: the audio is complete. The answer ends here (its listener slot is let go at
                # once, not after up to CLOSED_HOLD_S); the player learns the end from the push. Closed, then lost (its
                # end never came: the hold ran out, a lost uplink): still complete, never a gap for a GET that starts
                # after the end (a queued player: it would replay the clip's last 0.5 s). Only while the ring still
                # holds all of it from this GET's seq on: freed (nobody wanted it) or trimmed, the lost end (a gap)
                yield b'{"closed":true}\n'
                return
            if end is not None:             # (no chunk is taken after the end: all of them went above)
                yield json.dumps({"end": end}, separators=(",", ":")).encode() + b"\n"
                return
            if not wait or stop() or time.monotonic() > deadline:
                return
            if not lines and not yield_head:
                yield b"\n"                  # (keep-alive: proxies keep an idle answer open)

    def follow(self, channels, marks: dict, told: set, have: dict) -> list[tuple]:
        """(cond held) What a phone's listen (#564) has to send now of the streams on `channels`: (sid, the stream or
        None when it is gone, its first line is due, chunk lines, its end). marks: sid -> the next seq, SENT once its end
        went; told: the sids whose first line went; have: sid -> the seq a reopening phone wants from. All three are the
        caller's, kept between calls (marks starts as over())."""
        out = []
        for st in sorted(self.streams.values(), key=lambda s: s.start):
            mark = marks.get(st.sid)
            if mark == SENT:
                continue
            if st.channel not in channels:
                if st.sid in told:                       # (taken off the listen part way)
                    marks[st.sid] = SENT
                    out.append((st.sid, None, False, [], {"outcome": "lost", "clips": []}))
                continue
            seq = have.get(st.sid, 0) if mark is None else mark
            lines = []
            for n, ln, *_ in reversed(st.chunks):      # (the new ones only: every phone asks after every chunk, cond held)
                if n < seq:
                    break
                lines.append(ln)
            lines.reverse()
            if lines:
                seq = st.chunks[-1][0] + 1
            due = st.sid not in told
            told.add(st.sid)
            marks[st.sid] = SENT if st.end is not None else seq
            if due or lines or st.end is not None:
                out.append((st.sid, st, due, lines, st.end))
        for sid in [s for s in marks if s not in self.streams]:
            if marks.pop(sid) != SENT and sid in told:
                out.append((sid, None, False, [], {"outcome": "lost", "clips": []}))
            told.discard(sid)
        return out

    def over(self, have: dict) -> dict:
        """follow()'s first marks: the transmissions already over, which a new listen doesn't replay unless in `have`."""
        with self.cond:
            return {s.sid: SENT for s in self.streams.values() if s.end is not None and s.sid not in have}

    def on_air_channels(self) -> set:
        with self.cond:
            return {s.channel for s in self.streams.values() if s.end is None and not s.closed}

    def panel(self) -> dict:
        """The counts (perf, tests): streams, bytes, listeners, drops by reason."""
        with self.cond:
            return {"streams": len(self.streams), "bytes": self.total, "listening": sum(self.listening.values()),
                    "listeners": self.want.listeners(), "counts": dict(self.counts), "cpu_s": round(self.cpu_s, 4)}
