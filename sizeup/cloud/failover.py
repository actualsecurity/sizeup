"""Each channel from the station an admin chose (#1071, step 3): choice.py's decisions carried out on the running hub.

A unit (fm:<label>, airband:<label>, p25:<system>) nobody has set is the primary's, and while none is set nothing here runs,
writes or answers anything. From the first one on:

    Hub._events, Listen._events    take(): each event is decided (Choice.decide) and applied, kept, joined or dropped;
                                   due() before each batch
    the "failover" thread          every second: step() with the turn() of every station the hub takes, due(), and a sync
    Hub.taken()                    + the listening stations that can carry a set unit: carriers()

Nothing here may cost a page. decide() failing applies the primary's events as they came, and from any station the pages
and alarms; done() failing changes nothing for the event; due() failing over and over gives the pages and emergencies that
wait as they came. A refused write (FencedWrite) acks nothing and says nothing was applied: the next hub gives it again.

Times. The hub reads every stored time as the primary's clock's (HubApp._hub_time, the radio log's order, a page's date), so
another station's are put on that clock as they are applied. Whether a page waited out an outage goes by its own station's
(cut_off)."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections import OrderedDict, deque

from sizeup import fence, sourcekeys
from sizeup.cad import proof
from sizeup.cad.alarms import KEYWORDS
from sizeup.cloud.choice import APPLY, AUTO, JOIN, KEEP, Choice, Decision, unit_of

TICK_S = 1.0
HOLD_S, BATCH_S = 0.5, 0.1    # what waited is applied this long at a time: every second, and before a station's batch
MORE_S = 0.1                 # ... and the rest this much later: what came meanwhile goes first
CLOCK_WAIT_S = 15.0          # with a unit set, a station's events wait this long at most for the post that says its clock
HELD_N, HELD_FREE_S = 3, 60.0 # an event whose done() fails is sent again this often, unacked. Then it goes, and for a minute
                             # none is held for that: a choice.py that always fails must not stop the paging
BAD_N = 10                   # due() failed this often in a row: what waits is given as it came
UNCOVERED_S = 60.0           # a set unit without a working carrier this long: an alarm on Health
RESCUE_S = 600.0             # ... of the last this long
WORDS_S = 600.0              # another copy's words wait this long at most for the hub's own speech-to-text
PUSH_S = 10.0                # the channel choices looked at this often while the primary posts nothing
SAID_S = 60.0
ALERTS = ("page", "page_text", "alarm")


class NotNoted(Exception):
    """choice.py couldn't note what became of an event: it isn't acked (Hub._one), and comes again."""

    def __init__(self, n: int = 0, error: Exception | None = None):
        super().__init__("not noted")
        self.n, self.error = n, error                        # applied (1) or not; why it couldn't be applied


class Failover:
    def __init__(self, hub, log):
        self.hub, self.log = hub, log
        self.choice = Choice(hub.app.mdb, lambda: hub._primary.id, best=self._best, clock_err=self._clock_err, log=log,
                             distress=self._distress)
        self._ready = False
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._starting = threading.Lock()
        self._can: dict[str, set[str]] = {}                  # a listening station -> the units it has receivers for
        self._pages: deque = deque(maxlen=200)               # (a page's start as stored, its station, its own start)
        self._words: OrderedDict = OrderedDict()             # page id -> (its text, the Decision, since): HubApp.page_words
        self._rows: dict[str, dict] = {}                     # Choice.table() by unit, as of the last second or change
        self._from: OrderedDict = OrderedDict()              # an applied id -> (another station, its own id there)
        self._kept: OrderedDict = OrderedDict()              # (station, its id) -> (when, the page or alarm kept and its words): _rescue
        self._rescued: OrderedDict = OrderedDict()           # ... applied by _rescue: not again when due() works
        self._undone: OrderedDict = OrderedDict()            # (station, kind, its id) -> its data: applied, and not noted
        self._held: OrderedDict = OrderedDict()              # ... -> how often it was held back for that
        self._free = 0.0                                     # (monotonic) until then none is
        self._down: dict[tuple[str, str], float] = {}        # (unit, its carrier that doesn't work) -> since when
        self._bad = 0
        self._more = False                                   # due() stopped at its time: there is more
        self._pushed = 0.0
        self._said: dict[str, float] = {}

    # -- what Choice asks ------------------------------------------------------------------------------------------------

    def _best(self, key: str) -> dict:
        c = self.hub.copies
        return c.best(key) if c is not None else {"best": None, "why": ""}

    def _clock_err(self, station: str) -> float:
        return float(getattr(self.hub.copies, "_clocks", {}).get(station, (0.0, ""))[0])

    def _distress(self, text: str) -> bool:
        try:
            words = self.hub.app.cad.alarms.config()["keywords"]
        except Exception:  # noqa: BLE001 - the built-in ones then
            words = KEYWORDS
        return proof.hears(text, words)

    # -- is anything set -----------------------------------------------------------------------------------------------

    def on(self) -> bool:
        """A unit is set (or was, and its pages may still come)."""
        if not self._ready:
            if not self.hub.app.mdb.may_write():             # (not the leader yet: what it reads now isn't the last word)
                return False
            try:
                self._look()
                self._ready = True
            except sqlite3.Error as e:
                self._say("load", f"failover: what is set can't be read: {type(e).__name__}")
                return True                                  # (decide() copes: pages from any station)
        on = bool(self._rows)
        if on and self._thread is None:
            self.start()
        return on

    def _look(self) -> None:
        self._rows = {r["unit"]: r for r in self.choice.table()}

    def carrier(self, key: str) -> str:
        """Who carries a channel (a talkgroup's key: its system's)."""
        return self.choice.carrier(unit_of("activity", {"source": key}) or key)

    def carriers(self, states: list) -> list:
        """Of the listening stations, those that can carry a set unit: named for one, with a receiver for one, or not
        known yet."""
        rows = self._rows
        named = {s for r in rows.values() for s in (r["station"], *((r["choice"] or {}).get("order") or ()),
                                                    (r["choice"] or {}).get("station"))}
        return [m for m in states if m.id in named or self._can.get(m.id) is None or self._can[m.id] & rows.keys()]

    # -- an event ----------------------------------------------------------------------------------------------------------

    def waits(self, me, now: float) -> bool:
        """Its clock isn't known to this process yet: an event without a time can't be paired with the other station's."""
        if me.skew_known or not self.on():
            return False
        me.unheard_since = me.unheard_since or now
        return now - me.unheard_since < CLOCK_WAIT_S

    def take(self, me, kind: str, data: dict, audio: bytes | None, at: float | None, now: float) -> int:
        """(_ingest held) One event of a station the hub takes. -> applied (1) or not (0); raises as HubApp.apply does.
        NotNoted: it must not be acked. An event acked without its done() is one that choice.py doesn't know after a
        takeover: a mayday in its words, sent later, would find nothing."""
        data = self.hub.app.renamed(kind, data)
        key = (me.id, kind, str(data.get("id") or ""))
        try:
            n = self._take(me, kind, data, audio, at, now)
        except NotNoted as e:
            tries = self._held.pop(key, 0) + 1
            if tries < HELD_N and time.monotonic() >= self._free:
                self._held[key] = tries
                while len(self._held) > 500:
                    self._held.popitem(last=False)
                raise
            self._free = time.monotonic() + HELD_FREE_S
            if e.error is not None:
                raise e.error from None
            return e.n
        self._held.pop(key, None)
        return n

    def _take(self, me, kind: str, data: dict, audio: bytes | None, at: float | None, now: float) -> int:
        was = fence.refused()
        try:
            d = self.choice.decide(me.id, kind, data, at, now, audio)
        except Exception as e:  # noqa: BLE001
            self._fenced(e, was)
            self._say("decide", f"failover: not decided ({kind}): {type(e).__name__}: as it came")
            if not self.hub.is_primary(me) and kind not in ALERTS and data.get("emergency") is not True:
                raise NotNoted() from e
            d = Decision(APPLY, me.id, kind, data, audio, heard=at)
            if not self._was_applied(d):
                as_sent = dict(data)
                self._carry_out(d)
                self._applied(d, as_sent)
            raise NotNoted(1) from e
        if d.act == KEEP:
            self._note(d, now, audio, at)
        return self._settle(d, now)

    def due(self, now: float, hold: float = BATCH_S) -> int:
        """(_ingest held) What waited and is to be applied now, as much as goes in `hold` s: a page that comes meanwhile
        waits for no backlog. The rest keeps its order, and is the thread's."""
        n, was = 0, fence.refused()
        until, self._more = time.monotonic() + hold, False
        try:
            for d in self.choice.due(now):
                try:
                    n += self._settle(d, now, kept=True)
                except NotNoted as e:                        # (it is given again, and is acked already)
                    n += e.n
                except Exception as e:  # noqa: BLE001 - tried again (Choice.done): the others go on
                    self._fenced(e, was)
                    self._say("apply", f"failover: a kept {d.kind} not applied: {type(e).__name__}")
                if time.monotonic() >= until:
                    self._more = True
                    break
            self._bad = 0
        except Exception as e:  # noqa: BLE001
            self._fenced(e, was)
            self._bad += 1
            self._say("due", f"failover: what waits not looked at: {type(e).__name__}")
            if self._bad >= BAD_N:
                n += self._rescue()
        return n

    def _rescue(self) -> int:
        """The pages and emergencies that wait, as they came."""
        n = 0
        for key, (at, those) in list(self._kept.items()):
            was = fence.refused()
            try:
                if time.time() - at < RESCUE_S:
                    for d in those:
                        if not self._was_applied(d):
                            self._carry_out(d)
                    self._rescued[key] = True
                    n += 1
                self._kept.pop(key, None)
            except Exception as e:  # noqa: BLE001 - the next second
                self._fenced(e, was)
        return n

    def _note(self, d: Decision, now: float, audio: bytes | None = None, at: float | None = None) -> None:
        """What _rescue and origin() go by: this process's own list, beside choice.py's."""
        own = d.cid or str(d.data.get("id") or "")
        key = (d.station, own)
        if d.act == KEEP:
            if d.kind in ALERTS or d.data.get("emergency") is True:
                self._kept.setdefault(key, (now, []))[1].append(
                    Decision(APPLY, d.station, d.kind, d.data, audio, heard=at, cid=own))
        else:
            self._kept.pop(key, None)
        if d.act == APPLY and d.kind in ("page", "traffic", "alarm") and d.station != self.hub._primary.id:
            self._from[str(d.data.get("id") or "")] = (d.station, own)
        for box, n in ((self._kept, 500), (self._rescued, 500), (self._from, 5000)):
            while len(box) > n:
                box.popitem(last=False)

    def _key(self, d: Decision) -> tuple[str, str, str]:
        return d.station, d.kind, d.cid or str(d.data.get("id") or "")

    def _was_applied(self, d: Decision) -> bool:
        """It is applied already, and only its done() is missing."""
        return d.act == APPLY and self._undone.get(self._key(d)) == d.data

    def _applied(self, d: Decision, data: dict) -> None:
        self._undone[self._key(d)] = data
        while len(self._undone) > 500:
            self._undone.popitem(last=False)

    def _settle(self, d: Decision, now: float, kept: bool = False) -> int:
        if d.act != KEEP:
            self._note(d, now)
        own = d.station, d.cid or str(d.data.get("id") or "")
        if d.act == APPLY and d.kind in ("page", "alarm", "traffic") and own in self._rescued:
            self._done(d, True, now)
            del self._rescued[own]
            return 0
        if d.act != APPLY and not (d.act == JOIN and d.better and d.audio):
            return 0
        was = fence.refused()
        again, as_sent = self._was_applied(d), dict(d.data)
        try:
            if not again:
                self._carry_out(d)
        except Exception as e:  # noqa: BLE001
            try:
                self._done(d, False, now)                    # (always: another station's copy waits for this one's done())
            except NotNoted as x:
                self._fenced(e, was)
                x.error = e
                raise
            self._fenced(e, was)
            raise
        if fence.refused() != was or not self.hub.app._may_write_audio():
            self._done(d, False, now)
            raise fence.FencedWrite(f"not the leader: {d.kind} not settled")      # (the next hub gives it again)
        if not again and d.act == APPLY:
            self._applied(d, as_sent)
        if kept and d.kind.startswith("page"):
            self.hub.app.sync()                              # (acked long ago: nobody sends its row again)
        self._done(d, True, now)
        self._undone.pop(self._key(d), None)
        if d.filled and d.act == APPLY and d.kind in ("page", "alarm"):
            self.log(f"failover: {d.unit}: a {d.kind} from {d.station}: {d.why}" + (" (may be a repeat)" if d.maybe else ""))
        return int(d.act == APPLY)

    def _done(self, d: Decision, ok: bool, now: float) -> None:
        """NotNoted: it couldn't be noted."""
        was = fence.refused()
        try:
            self.choice.done(d, ok, now)
        except Exception as e:  # noqa: BLE001
            self._fenced(e, was)
            self._say("done", f"failover: {d.kind} not noted: {type(e).__name__}")
            raise NotNoted(int(ok and d.act == APPLY)) from e

    def _carry_out(self, d: Decision) -> None:
        app = self.hub.app
        if d.act == JOIN:                                    # (the better sound of one that is applied)
            app.better_clip(d.to, d.audio)
            return
        data = self._dated(d)
        if d.kind == "page_text" and d.to:
            if not app.page_words(data, d):
                self._words[str(d.data.get("id"))] = (data, d, time.time())
                while len(self._words) > 200:
                    self._words.popitem(last=False)
        else:
            app.apply(d.kind, data, d.audio)

    def _dated(self, d: Decision) -> dict:
        """Its times on the primary's clock."""
        me = self.hub.station(d.station)
        if me is None or self.hub.is_primary(me):
            return d.data
        start = d.data.get("start")
        timed = isinstance(start, (int, float)) and not isinstance(start, bool)
        by = (d.heard - start if d.heard is not None and timed else me.skew) - self.hub.skew
        out = {**d.data, **{k: d.data[k] + by for k in ("start", "end", "at")
                            if isinstance(d.data.get(k), (int, float)) and not isinstance(d.data[k], bool)}}
        if d.kind.startswith("page") and timed:
            self._pages.append((out["start"], d.station, start))
        return out

    def cut_off(self, heard: float, now: float) -> float | None:
        """Cad.heard_cut_off: a page's start as stored, by the outages of the station it came from."""
        if self._rows:
            for start, sid, own in reversed(self._pages):
                if abs(start - heard) < 0.02 and (me := self.hub.station(sid)) is not None:
                    return me.cutoff.late(own, now)
        return self.hub.cutoff.late(heard, now)

    def paging_ok(self) -> bool:
        """The hub's station is offline: every paging channel comes from another one, and that one is there."""
        if not self.on():
            return False
        keys = [f"fm:{k}" for k, v in self.hub.app._kind.items() if v == "paging"]
        by = {self.choice.carrier(k) for k in keys} - {self.hub._primary.id}
        return bool(keys) and all(self.choice.carrier(k) in by for k in keys) and all(
            (me := self.hub.station(s)) is not None and self.hub.connected(me) for s in by)

    def origin(self, cid: str) -> tuple[str | None, str]:
        """Who has the recording of a clip here, and under which id: (None, cid) for the primary's."""
        sid, own = self._from.get(cid, (None, cid))
        return (sid, own) if sid and sid != self.hub._primary.id else (None, cid)

    # -- words that wait for the hub's own speech-to-text -----------------------------------------------------------------

    def _held_words(self, now: float) -> int:
        n = 0
        for pid, (data, d, since) in list(self._words.items()):
            if self.hub.app.page_words(data, d, last=now - since > WORDS_S):
                self._words.pop(pid, None)
                n += 1
        return n

    # -- every second --------------------------------------------------------------------------------------------------------

    def start(self) -> None:
        with self._starting:
            if self._thread is None and not self._stop.is_set():
                self._thread = threading.Thread(target=self._run, name="failover", daemon=True)
                self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if (t := self._thread) is not None and t is not threading.current_thread():
            t.join(3.0)

    def _run(self) -> None:
        while not self._stop.wait(MORE_S if self._more else TICK_S):
            try:
                self.tick(time.time())
            except Exception as e:  # noqa: BLE001 - the next second (a hub that lost the lease: another one's now)
                self._say("tick", f"failover: {type(e).__name__}")

    def views(self, now: float) -> dict[str, dict]:
        """The turn() of every station the hub takes."""
        hub, out = self.hub, {}
        for me in [hub._primary, *hub.listening()]:
            v = out[me.id] = me.turn(now)
            if v["jobs"] is not None:
                self._can[me.id] = {k for k, j in v["jobs"].items() if j.get("assigned") and unit_of("activity", {"source": k}) == k}
        on = {m.id for m in hub.taken()}
        return {k: v for k, v in out.items() if k in on}

    def tick(self, now: float) -> None:
        hub = self.hub
        if not hub.app._may_write_audio() or not self.on():
            return
        self.choice.step(self.views(now), now)
        self._look()
        down = {(u, r["station"]) for u, r in self._rows.items()
                if r["choice"] is not None and r["states"].get(r["station"], (True,))[0] is not True}
        self._down = {k: self._down.get(k, now) for k in down}
        if not hub.connected() and now - self._pushed >= PUSH_S:
            self._pushed = now                               # (else each of the primary's posts looks)
            hub.app.channels_check()
        with hub._ingest:
            n = self.due(now, HOLD_S) + self._held_words(now)
            if n:
                hub.app.sync()
        if n:
            hub._primary.live.on_change()

    def _fenced(self, e: Exception, was: int) -> None:
        if isinstance(e, fence.FencedWrite) or fence.refused() != was:
            raise fence.FencedWrite("not the leader") from e

    def _say(self, what: str, text: str) -> None:
        now = time.time()
        if now - self._said.get(what, 0.0) >= SAID_S:
            self._said[what] = now
            self.log(text)

    # -- the admin's ----------------------------------------------------------------------------------------------------------

    def name(self, unit: str) -> str:
        if not unit.startswith("p25:"):
            return self.hub._live_name(unit)
        system = unit.partition(":")[2]
        for m in self.hub.station_states():
            for r in (m.status or {}).get("p25_systems") or [] if isinstance(m.status, dict) else []:
                if isinstance(r, dict) and r.get("name") == system and r.get("label"):
                    return str(r["label"])
        return "County P25" if system == sourcekeys.COUNTY else system

    def _known(self, now: float) -> set[str]:
        """The units a station the hub may take has a receiver for."""
        out: set[str] = set()
        for m in [self.hub._primary, *self.hub.listening()]:
            out |= {k for k, j in (m.turn(now)["jobs"] or {}).items() if j.get("assigned") and unit_of("activity", {"source": k}) == k}
        return out

    def set(self, unit, station, failover: bool = True) -> tuple[str, str]:
        """An admin's choice: a station's id, "auto", or "" (the primary's, as if never set). -> (before, now)."""
        now, unit, station = time.time(), str(unit or ""), str(station or "")
        u = self._rows.get(unit) if self.on() else None
        had = (u or {}).get("choice")
        if station and station != AUTO and station not in self._stations():
            raise ValueError(f"{station}: not a station the hub listens to")
        if station and unit not in self._known(now) and had is None:
            raise ValueError(f"{unit[:60]}: no station receives it")
        if station:
            self.choice.set(unit, station, failover=failover, now=now)
        elif u is not None:
            self.choice.unset(unit, now)
        self._look()
        self.on()                                            # (the first one: its thread)
        return self._word(had), self._word(self._rows.get(unit, {}).get("choice"))

    @staticmethod
    def _word(c: dict | None) -> str:
        return "the hub's station" if c is None else c["station"] + ("" if c["failover"] or c["station"] == AUTO else ", no failover")

    def _stations(self) -> list[str]:
        return [self.hub._primary.id, *(m for m in self.hub.stations.listening())]

    def report(self) -> dict:
        """GET /api/cad/health/carriers: a row per unit: who carries it, since when and why, the last moves."""
        now, rows = time.time(), {r["unit"]: r for r in self.choice.table()} if self.on() else {}
        ids = self._stations()
        if not rows and len(ids) < 2:
            return {"on": False, "stations": [], "rows": []}
        out = []
        for unit in sorted({*rows, *self._known(now)}):
            r = rows.get(unit)
            c = (r or {}).get("choice")
            out.append({"unit": unit, "name": self.name(unit), "choice": c["station"] if c else "",
                        "failover": c["failover"] if c else True, "station": r["station"] if r else ids[0],
                        "since": r["since"] if r else None, "why": r["why"] if r else "", "kept": r["kept"] if r else 0,
                        "states": {s: list(v) for s, v in r["states"].items()} if r else {},
                        "moves": [{k: m[k] for k in ("at", "from", "to", "why")} for m in (r["moves"] if r else [])[:10]]})
        return {"on": bool(rows), "at": now, "stations": ids, "rows": out}

    def uncovered(self, now: float) -> dict[str, dict]:
        """The set units whose carrier doesn't work, and nobody took over: unit -> {name, station, why, since, others}."""
        out = {}
        for (unit, have), since in list(self._down.items()):
            r = self._rows.get(unit)
            if r is not None and now - since >= UNCOVERED_S:
                out[unit] = {"name": self.name(unit), "station": have, "why": r["states"].get(have, (None, ""))[1],
                             "since": since, "others": sorted(s for s, v in r["states"].items() if s != have and v[0])}
        return out
