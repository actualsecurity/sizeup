"""A second station let in to LISTEN (#1071 H3b): the hub takes its posts, and nothing it hears changes anything: no
page, call, push, transcript, live sound or row. An admin's act on the Stations card (Listen / Stop), kept per station in
hub.sqlite (sizeup/cloud/stations.py listening()); none is the default, and any station but the primary is refused then.

The hub takes from it
    state     its own StationState (status, skew, clock, talkgroups, update, talkers); answered with role "listening" and
              the build, so it updates, and only the caps in CAPS: it makes no speech-to-text input, hands no text to the
              pool and streams nothing. The caps, pool word and live_want replace what it had kept from before.
              The update turns don't count it (Hub.taken): turn is {on: false}, and it updates when it is ready
    events    acked under its own cursor, counted per type, never applied (HubApp.apply isn't reached). COMPARED ones go to
              Hub.compare, which hands them to Hub.copies when there is one. Only while the primary has a live token:
              after its Revoke nobody else is heard and this one may be next, so it is refused as any second station
              (409) and holds them
    source_*  dropped, with a critical Health alert: its incident adapter polls beside the primary's
    aircraft, vessels, live        answered so that it drops them; nothing kept
    stt       the same, but without the cap a station posts none: inputs its outbox has from before stay there until its
              budget drops them (or it is the primary)
    jobs, builds, logs, metrics    as any station's; its job queue is its own, and nothing is put there

Its old outbox. A refused station keeps its events, without an age limit (sizeup/cloud/outbox.py drops audio only), and
sends them all once it is let in. What began before that is acked, counted and dropped. Its own time decides, corrected by
its clock's skew; without a usable time (none, one still to come, or its clock not known: no state post to this process
yet) it is dropped as well. Stopped and let in again: a new time."""

from __future__ import annotations

import base64
import json
import math
import re
import threading
import time
import zlib
from collections import deque

from sizeup import perf
from sizeup.app import PENDING_CAP
from sizeup.cloud import client as wire
from sizeup.cloud.stations import Principal, Refused

ROLE = "listening"
CAPS = ("p25_systems", PENDING_CAP)      # the hub's caps it is told of: a new one is left out until it is listed here
POOL_OFF = {"on": False, "worker": False, "ready": 0, "max_s": 0.0, "gpu_idle": False, "gpu_idle_n": 0, "gpu_ready": 0,
            "gpu_bg": False}
COMPARED = ("traffic", "page", "page_text", "retext")
SOURCE = "source_"                       # an incident source's events (hub.py SOURCE_KINDS), a later kind too
AHEAD_S = 60.0                           # an event this far in the future: its time isn't usable
ADAPTER_HOLD_S = 300.0                   # its adapter runs: one of its events this recent (health every 60 s, seen every 120)
SAY_S = 3600.0
P25_ID = re.compile(r"\d+-(\d{10})_")     # a P25 clip's id: "<talkgroup>-<epoch s>_<frequency>..."
MAX_STOP = 64                            # streams an answer to a live post stops (contracts: station-live-answer)
LANE_N, LANE_BYTES = 500, 16 * 1024 * 1024    # events waiting for Hub.copies at most, and their size


def _nothing() -> None:
    pass


class Lane:
    """What is compared, on a thread of its own: Hub.copies never holds up an ingest. Full: the new one is left out."""

    def __init__(self, log):
        self.log = log
        self._cv = threading.Condition()
        self._q: deque = deque()
        self._bytes = 0
        self._thread: threading.Thread | None = None
        self._said: dict[str, float] = {}
        self.dropped = self.failed = 0

    def put(self, note, kw: dict) -> None:
        n = len(kw["audio"] or b"") + len(json.dumps(kw.get("data"), default=str))
        with self._cv:
            full = len(self._q) >= LANE_N or self._bytes + n > LANE_BYTES
            if full:
                self.dropped += 1
            else:
                self._q.append((note, kw, n))
                self._bytes += n
                if self._thread is None:
                    self._thread = threading.Thread(target=self._run, name="hub-compare", daemon=True)
                    self._thread.start()
                self._cv.notify()
        if full:
            self._say("copies: behind, an event left out")

    def _run(self) -> None:
        while True:
            with self._cv:
                while not self._q:
                    self._cv.wait()
                note, kw, n = self._q[0]
            try:
                note(**kw)
            except Exception as e:  # noqa: BLE001 - a comparison: never in the way of anything
                self.failed += 1
                self._say(f"copies: an event not compared: {type(e).__name__}")
            with self._cv:                       # (taken off once done: idle() is then true)
                self._q.popleft()
                self._bytes -= n
                self._cv.notify_all()

    def idle(self, wait_s: float) -> bool:
        with self._cv:
            return self._cv.wait_for(lambda: not self._q, timeout=wait_s)

    def _say(self, text: str) -> None:
        now = time.time()
        if now - self._said.get(text, 0.0) >= SAY_S:
            self._said[text] = now
            self.log(f"hub: {text}")


def began(ev: dict, skew: float | None, now: float) -> float | None:
    """When an event began, on the hub's clock: its data's start, else its clip's id, else when it was queued. None: no
    usable time."""
    d = ev.get("data") if isinstance(ev.get("data"), dict) else {}
    cid, at = d.get("id"), ev.get("at")
    cid = cid if isinstance(cid, str) else ""
    t = perf.air_start(cid, d.get("start"))
    if t is None and (m := P25_ID.match(cid)):
        t = float(m.group(1))
    if t is None and isinstance(at, (int, float)) and not isinstance(at, bool) and math.isfinite(at) and at > 0:
        t = float(at)
    if t is None or skew is None or t + skew > now + AHEAD_S:
        return None
    return t + skew


class Listen:
    def __init__(self, hub):
        self.hub = hub
        self.lane = Lane(hub.log)
        self._lock = threading.Lock()
        self._seen: dict[str, dict] = {}         # id -> {at: its acceptance, events: {type: n}, old: n, adapter: {since, at}}

    # -- who listens ---------------------------------------------------------------------------------------------------

    def states(self) -> list:
        on = self.hub.stations.listening()
        return [m for m in self.hub.station_states() if m.id in on and not self.hub.is_primary(m)] if on else []

    def take(self, sid: str):
        """The state of a listening station that posts now."""
        hub = self.hub
        if hub._primary.id == sid and (pid := hub.stations.primary_id()) and pid != sid:
            hub._take(pid)                       # (it was the hub's station, and the one that is now hasn't posted yet)
        me = hub._state_of(Principal(sid, "own"))
        if me.live.on_change is not _nothing:    # (once the primary's: its talkers no longer change the display)
            with hub._taking:
                if not hub.is_primary(me):
                    me.live.on_change = _nothing
        if me.deleted:
            me.deleted = hub.stations.row(sid) is None
        if not me.epoch:                         # (first heard of since the hub started: its own cursor)
            with hub._ingest:
                if not me.epoch and not hub.is_primary(me):
                    me.epoch, me.seq = hub._cursor_row(sid) or ("", 0)
        return me

    def _counts(self, sid: str, at: float) -> dict:
        """(_lock held) Its counts since it was let in, `at`."""
        c = self._seen.get(sid)
        if c is None or c["at"] != at:
            c = self._seen[sid] = {"at": at, "events": {}, "old": 0, "adapter": None}
        return c

    def row(self, sid: str) -> dict | None:
        """Its part of its row on the Stations card: {at, by, events, old}; None: it doesn't listen."""
        e = self.hub.stations.listening().get(sid)
        if e is None:
            return None
        with self._lock:
            c = self._counts(sid, e["at"])
            return {**e, "events": dict(c["events"]), "old": c["old"]}

    def forget(self, sid: str) -> None:
        with self._lock:
            self._seen.pop(sid, None)

    def adapters(self, now: float) -> dict[str, float]:
        """The listening stations whose incident adapter runs: id -> since when (Health's alert)."""
        on = self.hub.stations.listening() if self._seen else {}
        with self._lock:
            return {sid: a["since"] for sid, c in self._seen.items()
                    if sid in on and c["at"] == on[sid]["at"] and (a := c["adapter"]) and now - a["at"] < ADAPTER_HOLD_S}

    # -- its posts -----------------------------------------------------------------------------------------------------

    def post(self, what: str, raw: bytes | None, headers, p: Principal, me):
        """The answer to one of its posts, `what` of it (Hub.handle). Its jobs and builds are answered like any station's."""
        from sizeup.cloud import hub as h
        hub = self.hub
        entry = hub.stations.listening().get(p.id)       # (looked up once the body is in: stopped or deleted meanwhile)
        if hub.is_primary(me) or entry is None and hub.stations.primary_id() == p.id:
            return self._as_primary(what, raw, headers, p)        # (... or the hub's station meanwhile)
        if entry is None:
            return self._not_any_more(p)
        if what == "state":
            return self._state(raw, p, me)
        if what == "events":
            return self._events(raw, headers, p, me, entry["at"])
        if what == "aircraft":
            return h._json(200, {"ok": True, "every": 10.0})     # (the slowest the station takes)
        if what == "vessels":
            return h._json(200, {"ok": True, "every": 30.0})
        d = self._doc(raw, headers, h.MAX_STT_JSON if what == "stt" else h.liveaudio.MAX_BODY * 2)
        if what == "stt":                        # (a post that was under way: refused for good, so it deletes them)
            ns = [it.get("n") for it in d.get("items") or [] if isinstance(it, dict)]
            return h._json(200, {"ok": True, "stored": [], "refused": [n for n in ns if type(n) is int]})
        sids = [s.get("sid") for s in d.get("streams") or [] if isinstance(s, dict)]
        stop = list(dict.fromkeys(s for s in sids if isinstance(s, str) and 0 < len(s) <= 80))[:MAX_STOP]
        return h._json(200, {"ok": True, **({"stop": stop} if stop else {}), **self._want()})

    def _as_primary(self, what: str, raw: bytes | None, headers, p: Principal):
        """A post let in as a listener's, from what is the hub's station by now: as Hub.handle answers that one's."""
        hub = self.hub
        hub.stations.record_primary()
        me = hub._take(p.id)
        if what in ("state", "events"):
            return hub._with_want((hub._state if what == "state" else hub._events)(raw, p, me))
        if what == "live":
            return hub._with_want(hub._live(raw, headers, p))
        if what == "stt":
            return hub._stt_inputs(raw, headers, p)
        return (hub._aircraft if what == "aircraft" else hub._vessels)(raw, headers)

    def _not_any_more(self, p: Principal):
        row = self.hub.stations.row(p.id)
        if row is None or row["revoked"] is not None:
            return self.hub._refuse(Refused("token_revoked"))
        return self.hub._other_station(p)

    @staticmethod
    def _doc(raw: bytes | None, headers, most: int) -> dict:
        if raw is None:
            raise ValueError("too large")
        if (headers.get("Content-Encoding") or "").strip().lower() == "gzip":
            z = zlib.decompressobj(wbits=31)
            try:
                raw = z.decompress(raw, most)
            except zlib.error as e:
                raise ValueError(f"bad gzip: {e}") from None
            if z.unconsumed_tail:
                raise ValueError("too large")
        d = wire.loads(raw or b"{}")
        if not isinstance(d, dict) or not all(isinstance(d.get(k) or [], list) for k in ("items", "streams")):
            raise ValueError("a JSON object with a list")
        return d

    def _want(self) -> dict:
        """live_want: no channel, under the relay's rev (the station ignores a lower one than it has seen)."""
        if self.hub.relay is None:
            return {}
        w = self.hub.relay.want.signal()
        return {"live_want": {"rev": w["rev"], "lease_s": w["lease_s"], "channels": []}}

    def _state(self, raw: bytes | None, p: Principal, me):
        code, out, ctype = self.hub._state(raw, p, me)   # (what is the primary's alone goes by the primary there)
        if code != 200:
            return code, out, ctype
        d = json.loads(out)
        d.update(role=ROLE, caps=[c for c in d["caps"] if c in CAPS], pool=dict(POOL_OFF), **self._want())
        return code, wire.dumps(d, default=None), ctype

    def _events(self, raw: bytes | None, headers, p: Principal, me, since: float):
        from sizeup.cloud import hub as h
        hub = self.hub
        got = hub._batch(raw, p)
        if isinstance(got[0], int):
            return got
        epoch, events, rejected = got
        now = time.time()
        skew = me.skew if me.skew_known else None
        compared: list[dict] = []
        types: dict[str, int] = {}
        old = 0
        adapter = None
        with hub._ingest:
            was = me.epoch, me.seq
            took_over = hub.is_primary(me) or hub.stations.primary_id() == p.id
            if not took_over and not hub.stations.primary_live():
                return hub._other_station(p)     # (nothing acked: it holds them)
            if not took_over:
                hub._epoch(me, epoch)
                for seq, _i, ev in sorted(events, key=lambda x: (x[0], x[1])):
                    if seq <= me.seq:
                        continue                 # (delivered before)
                    me.seq = seq
                    kind = str(ev.get("type"))[:40]
                    types[kind] = types.get(kind, 0) + 1
                    t = began(ev, skew, now)
                    if t is None or t < since:
                        old += 1
                    elif kind.startswith(SOURCE):
                        adapter = max(adapter or 0.0, t)
                    elif kind in COMPARED and isinstance(ev.get("data"), dict):
                        compared.append(ev)
                try:
                    if hub.app.mdb.get(h.CURSOR_OF) == me.id:
                        hub._save_cursor(hub._primary)     # (the older builds' keys still say this one's: the primary's now)
                    hub._save_cursor(me)
                except Exception:                # (not the leader: nothing acked, all of it comes again)
                    me.epoch, me.seq = was
                    raise
        if took_over:
            return self._as_primary("events", raw, headers, p)
        with self._lock:
            c = self._counts(me.id, since)
            first = old and not c["old"]
            c["old"] += old
            for k, n in types.items():
                if k in c["events"] or len(c["events"]) < 40:
                    c["events"][k] = c["events"].get(k, 0) + n
            if adapter is not None:
                a = c["adapter"]
                going = a is not None and adapter - a["at"] < ADAPTER_HOLD_S
                c["adapter"] = {"since": a["since"] if going else adapter, "at": max(adapter, a["at"] if a else 0.0)}
        if first:
            hub.log(f"hub: station {me.id}: events from before it was let in (or without a usable time) are dropped")
        if hub.copies is not None and not me.deleted:
            for ev in compared:
                try:
                    audio = base64.b64decode(ev["audio"]) if ev.get("audio") else None
                except (TypeError, ValueError):
                    audio = None
                hub.compare(me, ev["type"], ev["data"], audio)
        return h._json(200, {"ok": True, "acked": me.seq, "applied": 0, **({"rejected": rejected} if rejected else {}),
                             **self._want()})
