"""Which station the hub takes each channel from, and what it does with what the others heard of it (#1071, step 3).

The pure decision, wired to nothing yet. It pages firefighters, so, in this order: no page lost, no page alerted twice,
no transmission on the log twice.

    decide()   an event as it comes: APPLY, JOIN (another station's copy of it is applied: never again), KEEP or DROP
    due()      what was kept and is to be applied now. Before every batch of events and every second
    done()     an APPLY went through (or not), or a JOIN's better copy was used. Until then it isn't applied
    step()     every second, with every taken station's turn(): who carries what, moved when it must be
    set()      the admin's choice

A unit is fm:<label>, airband:<label> or p25:<system>: a trunked system is one unit, its talkgroups, radio ids and activity
come from one station. A unit nobody has set is the primary's, and nothing here costs or changes anything for it: what
another station hears of it is dropped. So is everything with one station.

Who carries it: a kept timeline. An event goes by who carried its unit when it was on the air (`at`, hub time), never by
when it came. A move:
    down       at once: the carrier is unheard, or its job doesn't work (turn(): its receiver, recorder, control channel),
               and another is known to work. Not known (null) is never "works": nothing moves to it, and a carrier that
               isn't known counts as down after UNKNOWN_S. Nobody known to work: it stays
    reception  Copies.best() names another (it has its own margin and hold)
    back       to the preferred one
    the last two only once that one has worked without a break for HOLDS, longer after repeated moves
A pin moves only when its `failover` is on.

What may be applied from a station that didn't carry it: "holes", spans of air time.
    any station     from when the carrier last provably worked until the move (or until it works again); and SEAM_S round
                    every move: two clocks may put one transmission on two sides of it
    the old carrier from the move until it is back: what its outbox still has and nobody else heard
    pages, emergencies   always, when the carrier's copy isn't there WAIT_S after it should be; at once when it is down
An applied event from there is `filled`; `late` says it is old (LATE_S), so that it isn't alerted as new.

Pairing is copies.py's own, without the audio. In doubt a page or an emergency is applied and says what it may repeat
(`maybe`), anything else is taken for the repeat: two alerts are better than none, a lost "10-4" better than a log twice.

Kept in hub.sqlite (behind its fence: a hub that can't write moves nothing and acks nothing):
    the choices, timelines and holes     else a takeover judges a backlog by the wrong station: doubles, and losses
    what was applied, and its copies' ids     else the other copy of a page alerts again after a takeover. Written by
                                         done(), after it: a crash in between may alert twice, never lose the page
    a page or emergency that waits, without its audio     it is acked already: else a takeover in those seconds loses it
In memory only: what ordinary traffic the others heard (KEEP_S, KEEP_BYTES). A hub that dies while a carrier's failure
isn't noticed yet loses what was kept until then."""

from __future__ import annotations

import bisect
import copy
import json
import sqlite3
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable, Iterator

from sizeup.cloud import copies
from sizeup.cloud.copies import KINDS, SAME, TEXTS, TOL, TOL_MORE, TOL_PAGE, TOL_PER_TX, _Copy, _length, _num, _tone, _union
from sizeup.config import PAGING_CONTINUE_S, PAGING_HANG_S
from sizeup.sourcekeys import COUNTY

APPLY, JOIN, KEEP, DROP = "apply", "join", "keep", "drop"
AUTO = "auto"
AFTER = frozenset((*TEXTS, "rerun", "alt_text"))     # events that follow an earlier one, by its id
MARKS = frozenset(("heard", "activity"))             # a radio id heard, a minute's key-ups: of a unit, no transmission

WAIT_S = 2.0                    # a page only another station heard: applied this long after the carrier's should be here,
COMES_S = {"page": PAGING_HANG_S + PAGING_CONTINUE_S + 0.5}     # ... which is this long after it ended (radio/page.py PageHold)
KEEP_S = 300.0                  # what others heard is kept this long after it came ...
KEEP_N, KEEP_BYTES = 3000, 24 << 20     # ... at most; past it the oldest ordinary ones go, their audio first
SILENT_S = {"p25": 130.0, "fm": 20.0, "airband": 20.0}  # a receiver that says it works may have been dead this long (the
#                                 recorder's watchdog: CC_SILENT_S; a stalled receiver 5 s, an unheard station 15 s)
UNKNOWN_S = 15.0                # a carrier nobody can tell about counts as down after this
START_S = 20.0                  # a station not heard yet isn't "unheard" before this long after the hub's start
SEAM_S = 5.0
HOLDS = (600.0, 1800.0, 3600.0)     # worked this long before it gets a unit (back): after 1, 2, 3+ moves in FLAP_S
FLAP_S = 6 * 3600.0
BEST_EVERY_S = 60.0
BEST_SHARE = 2 / 3              # a system's better station: on talkgroups with this share of the transmissions compared
TEXT_WAIT_S = 45.0              # an applied transmission's own text, before a joined copy's stands in
LATE_S = 120.0                  # as hub.py LATE_FILL_S: an alarm this old is labelled late
PART_S = 3.0                    # a transmission only partly applied: this much of it not (or over half) is worth a repeat
APPLIED_S = 24 * 3600.0         # what was applied is remembered this long; an older copy can't be told from a new one
URGENT_S = 7 * 86400.0          # ... pages and emergencies (cad/service.py PAGE_LATE_MAX_S), timelines, holes
MARK_S = 300.0                  # a radio id is sent this often at most
BEFORE_S = 15.0                 # a gap begins this much earlier: what the carrier had heard and not sent yet
TRIES, RETRY_S = 5, 5.0         # a kept event that couldn't be applied

KEY = "station_choice"
TABLE = "station_choice"
SCHEMA = (f"CREATE TABLE IF NOT EXISTS {TABLE} (kind TEXT NOT NULL, id TEXT NOT NULL, at REAL NOT NULL, doc TEXT NOT NULL, "
          "PRIMARY KEY (kind, id)) WITHOUT ROWID")


@dataclass(slots=True)
class Decision:
    act: str
    station: str
    kind: str                   # what to apply it as: an emergency on a transmission already applied becomes an "alarm"
    data: dict                  # ... with this (the id it goes under, `late`), not with what came
    audio: bytes | None = None
    to: str = ""                # the applied id it goes under or joins ("" none)
    unit: str = ""
    why: str = ""
    filled: bool = False        # from a station that did not carry the unit then
    late: bool = False          # ... and older than LATE_S
    heard: float | None = None  # its start, hub time
    maybe: str = ""             # the applied id it may be a repeat of ("?": no usable time)
    better: bool | None = None  # JOIN: its copy is better than the applied one (None: can't tell)
    _ev: object = field(default=None, repr=False)
    _rec: object = field(default=None, repr=False)
    _again: object = field(default=None, repr=False)


class _Event:
    __slots__ = ("station", "kind", "data", "audio", "at", "start", "end", "unit", "copy", "cid", "urgent", "came",
                 "deadline", "kids", "tries", "given", "row")

    @property
    def slot(self) -> str:
        return "alarm" if self.kind == "alarm" else "body"


_KEPT = ("station", "key", "page", "start", "end", "err", "tones", "per_tx", "nums")    # of a _Copy, for a takeover


class _Applied:
    """One transmission that was applied: under `id`; whose event is its alarm and its body; the copies joined to it.
    button: its alarm's own copy, when that came as an event of its own. came: its body's id at its station."""
    __slots__ = ("id", "unit", "copy", "slots", "also", "waits", "audio", "urgent", "button", "came")

    def doc(self) -> dict:
        return {"copy": self._flat(self.copy), "button": self._flat(self.button) if self.button is not None else None,
                "unit": self.unit, "slots": self.slots, "also": self.also, "waits": self.waits, "audio": self.audio,
                "urgent": self.urgent, "came": self.came}

    @staticmethod
    def _flat(c: _Copy) -> dict:
        return {"ids": sorted(c.ids), **{k: getattr(c, k) for k in _KEPT}}

    @staticmethod
    def _copy(d: dict) -> _Copy:
        c = _Copy()
        for k in _KEPT:
            setattr(c, k, d[k])
        c.path, c.tones, c.ids = c.key.split(":", 1)[0], [tuple(t) for t in d["tones"]], set(d["ids"])
        return c

    @classmethod
    def load(cls, rid: str, d: dict) -> _Applied:
        r = cls()
        r.id, r.unit, r.slots, r.waits = rid, d["unit"], dict(d["slots"]), d["waits"]
        r.also, r.audio, r.urgent = [tuple(x) for x in d["also"]], d["audio"], d["urgent"]
        r.came = d["came"]
        r.copy, r.button = cls._copy(d["copy"]), cls._copy(d["button"]) if d["button"] else None
        return r


class _ByKeys:
    """copies.py's pairing by tones, radio ids and times alone (the audio of what was applied isn't at hand)."""
    pair = copies.Copies._pair

    @staticmethod
    def _correlate(*_a) -> None:
        return None


def unit_of(kind: str, d: dict) -> str | None:
    """The unit an event is of; None: of none (an incident source's), or it doesn't say."""
    try:
        if kind in KINDS or kind in ("alarm", "page_text"):
            key = copies.channel_key("page" if kind.startswith("page") else "traffic", d)
        elif kind == "activity":
            key = d["source"]
        elif kind == "heard":
            key = f"fm:{d['channel']}" if d["system"] in ("mdc", "fleetsync") else \
                f"p25:{COUNTY if d['system'] == 'p25' else d['system']}"
        else:
            return None
        return ":".join(key.split(":")[:2]) if key.startswith("p25:") else key
    except (KeyError, ValueError, AttributeError):
        return None


def _works(view: dict | None, unit: str, early: bool) -> tuple[bool | None, str]:
    """Does a station receive the unit now, by its turn(): (True, False or None: not known, why not)."""
    if view is None:
        return False, "not a station any more"
    if not view.get("connected"):
        return (None, "not heard yet") if early and not view.get("reported") else (False, "unheard")
    jobs = view.get("jobs")
    if jobs is None:
        return None, "not said"
    j = jobs.get(unit)
    if j is None or not j.get("assigned"):
        return False, "does not receive it"
    w = j.get("working")
    return (w if isinstance(w, bool) else None), str(j.get("why") or ("" if w else "not said"))


class Choice:
    def __init__(self, mdb, primary: Callable[[], str], best: Callable[[str], dict] | None = None,
                 clock_err: Callable[[str], float] | None = None, log: Callable[[str], None] = print,
                 clock: Callable[[], float] = time.time):
        """mdb: the hub's MonitorDb. primary(): the primary's id. best(key): Copies.best. clock_err(station): how far its
        corrected times may be off, s (Copies measures it)."""
        self.mdb, self.primary, self.best, self.clock_err, self.log, self.clock = mdb, primary, best, clock_err, log, clock
        self._lock = threading.RLock()
        self._loaded = False
        self._began = clock()
        # kept: unit -> {choice: {station, order, failover} | None, set, asked, line: [{at, station, from, why, by}],
        # holes: [{from, to, who}]}
        self._units: dict[str, dict] = {}
        self._recs: dict[str, _Applied] = {}
        self._ids: dict[tuple[str, str], _Applied] = {}            # (station, its id) -> where it went
        self._at: dict[str, list[tuple[float, str]]] = {}          # key -> [(start, applied id)], sorted
        self._longest: dict[str, float] = {}
        self._kept: dict[str, list[_Event]] = {}                   # unit -> by start
        self._kept_ids: dict[tuple[str, str], _Event] = {}
        self._bytes = self._n = 0
        self._let_go: OrderedDict = OrderedDict()                  # (station, id) not applied: nor is what follows it
        self._texts: list[tuple[_Applied, Decision, float, bool]] = []     # (.., until, True: whatever there is by then)
        self._marks: OrderedDict = OrderedDict()
        self._views: dict[str, dict] = {}
        self._alone = ""                                           # the only station there is
        self._state: dict[tuple[str, str], tuple[bool | None, str]] = {}   # (unit, station) -> _works()
        self._since: dict[tuple[str, str], float] = {}             # ... in that state since
        self._ok_at: dict[tuple[str, str], float] = {}             # ... said to work last
        self._proof: dict[tuple[str, str], float] = {}             # ... the end of the last transmission it sent
        self._keys: dict[str, set[str]] = {}                       # a system's talkgroups heard
        self._best: dict[str, tuple[float, str | None, str]] = {}
        self._pruned = self._began
        self.dropped = 0                                           # kept events let go for want of room

    # -- hub.sqlite --------------------------------------------------------------------------------------------------

    def _load(self) -> None:
        if self._loaded:
            return
        units = json.loads(self.mdb.get(KEY, "") or "{}")
        rows = []
        with self.mdb._lock:
            try:
                rows = self.mdb.db.execute(f"SELECT kind, id, doc FROM {TABLE}").fetchall()
            except sqlite3.OperationalError as e:
                if "no such table" not in str(e):
                    raise
        self._units = units
        for kind, rid, doc in rows:
            try:
                d = json.loads(doc)
                if kind == "applied":
                    self._index(_Applied.load(rid, d))
                else:
                    ev = self._event(d["station"], d["kind"], d["data"], d["at"], d["came"], None, d["unit"])
                    ev.kids, ev.row = [tuple(k) for k in d["kids"]], True
                    self._put(ev)
            except (KeyError, TypeError, ValueError) as e:
                self.log(f"choice: a kept row not read: {type(e).__name__}")
        for r in self._recs.values():
            if (s := r.slots.get("body")):
                self._prove(r.unit, s, r.copy.end)
        self._loaded = True

    def _write(self, sql: str, args: tuple) -> None:
        with self.mdb._lock:
            self.mdb.db.execute(SCHEMA)
            self.mdb.db.execute(sql, args)

    def _save_row(self, kind: str, rid: str, at: float, doc: dict) -> None:
        self._write(f"INSERT INTO {TABLE} (kind, id, at, doc) VALUES (?, ?, ?, ?) ON CONFLICT(kind, id) DO UPDATE SET "
                    "at = excluded.at, doc = excluded.doc", (kind, rid, at, json.dumps(doc, separators=(",", ":"))))

    def _change(self, unit: str, change: Callable[[dict], None]) -> None:
        """A unit's choice, timeline or holes: written first, then so."""
        new = dict(self._units)
        u = new[unit] = copy.deepcopy(new[unit]) if unit in new else {
            "choice": None, "set": self.clock(), "asked": False, "line": [], "holes": []}
        change(u)
        self.mdb.put(KEY, json.dumps(new, separators=(",", ":"), sort_keys=True))
        self._units = new

    # -- the admin's choice ------------------------------------------------------------------------------------------

    def set(self, unit: str, station: str, order: tuple | list = (), failover: bool = True, now: float | None = None) -> None:
        """station: an id (a pin), or AUTO with the order of preference (the primary first when it names none).
        failover: may a pin move while its station is down? On unless the admin takes it off: who pins a channel wants that
        station's sound, not silence. A pin goes over once its station is known to work."""
        now = self.clock() if now is None else now
        if unit_of("activity", {"source": unit}) != unit or not station \
                or not unit.partition(":")[2] or unit.split(":", 1)[0] not in SILENT_S:
            raise ValueError("a unit (fm:<label>, airband:<label>, p25:<system>) and a station")
        with self._lock:
            self._load()

            def change(u: dict) -> None:
                if u["choice"] is None:
                    u["set"] = now
                u["choice"] = {"station": station, "order": [str(s) for s in order], "failover": bool(failover)}
                u["asked"] = station != AUTO
                if not u["line"]:
                    u["line"].append({"at": now, "station": self.primary(), "from": "", "why": "chosen", "by": "admin"})
            self._change(unit, change)
            self._best.pop(unit, None)
            if self._views:
                self._step_unit(unit, now)

    def unset(self, unit: str, now: float | None = None) -> None:
        """The primary's again, as if never set."""
        now = self.clock() if now is None else now
        with self._lock:
            self._load()
            if unit in self._units:
                self._change(unit, lambda u: u.update(choice=None, asked=True))
                if self._views:
                    self._step_unit(unit, now)

    def table(self) -> list[dict]:
        """A row per unit that was set: {unit, choice, station, since, why, states, moves (newest first)}."""
        with self._lock:
            self._load()
            return [{"unit": k, "choice": u["choice"], "station": u["line"][-1]["station"], "since": u["line"][-1]["at"],
                     "why": u["line"][-1]["why"], "kept": len(self._kept.get(k, ())),
                     "states": {s: self._state[(x, s)] for x, s in self._state if x == k},
                     "moves": [dict(m, unit=k, to=m["station"]) for m in reversed(u["line"]) if m["from"]]}
                    for k, u in sorted(self._units.items())]

    def carrier(self, unit: str, at: float | None = None) -> str:
        """Who carries a unit, or carried it then."""
        with self._lock:
            self._load()
            u = self._units.get(unit)
            return self._carried(u, at) if u else self.primary()

    @staticmethod
    def _carried(u: dict, at: float | None) -> str:
        line = u["line"]
        return next((m["station"] for m in reversed(line) if at is None or m["at"] <= at), line[0]["station"])

    # -- who carries it ------------------------------------------------------------------------------------------------

    def step(self, views: dict[str, dict], now: float | None = None) -> list[dict]:
        """views: {id: turn()} of every station the hub takes. -> the moves made: {unit, from, to, at, why, by}."""
        now = self.clock() if now is None else now
        with self._lock:
            self._load()
            self._views = views
            self._alone = next(iter(views)) if len(views) == 1 else ""
            if not self._units:
                return []
            moves = []
            for unit in list(self._units):
                try:
                    if (m := self._step_unit(unit, now)):
                        moves.append(m)
                except Exception as e:  # noqa: BLE001 - one unit (or a hub that lost the lease): the others go on
                    self.log(f"choice: {unit}: not decided: {type(e).__name__}")
            if now - self._pruned >= 3600:
                self._pruned = now
                self._prune(now)
            return moves

    def _step_unit(self, unit: str, now: float) -> dict | None:
        u = self._units[unit]
        if not self._views:
            return None
        early = now - self._began < START_S
        have = u["line"][-1]["station"]
        for s in {*self._views, have}:
            k, got = (unit, s), _works(self._views.get(s), unit, early)
            if k not in self._state or self._state[k][0] is not got[0]:
                self._since[k] = now
            self._state[k] = got
            if got[0]:
                self._ok_at[k] = now
        ok = [s for s in self._order(u) if s in self._views and self._state[(unit, s)][0]]
        for s in ok:                                            # an old carrier that is back
            if any(h["who"] == s and h["to"] is None for h in u["holes"]):
                self._change(unit, lambda u, s=s: self._close(u, s, now))
                u = self._units[unit]
        state, why = self._state[(unit, have)]
        gone = have not in self._views
        if state is None and (early or now - self._since[(unit, have)] < UNKNOWN_S):
            return None
        c = u["choice"]
        if not state:
            if not gone and (c is None or not (c["failover"] or c["station"] == AUTO)) and not u["asked"]:
                return None                                     # (its pages and emergencies still come from the others)
            if ok:
                return self._move(unit, ok[0], why or "down", "down", now)
            if c is not None and not any(h["who"] is None and h["to"] is None for h in u["holes"]):
                since = self._worked(unit, have, now)
                self._change(unit, lambda u: u["holes"].append({"from": since, "to": None, "who": None}))
            return None
        if any(h["who"] is None and h["to"] is None for h in u["holes"]):
            self._change(unit, lambda u: self._close(u, None, now))
            u = self._units[unit]
        to, why, by = self._target(unit, u, ok, now)
        if to == have:
            if u["asked"]:
                self._change(unit, lambda u: u.update(asked=False))
            return None
        if to not in ok:
            return None
        recent = sum(m["by"] in ("down", "reception") and now - m["at"] < FLAP_S for m in u["line"])
        if not u["asked"] and now - self._since[(unit, to)] < HOLDS[min(max(recent, 1), len(HOLDS)) - 1]:
            return None
        return self._move(unit, to, why, by, now)

    def _order(self, u: dict) -> list[str]:
        """The stations, the preferred first."""
        c = u["choice"] or {}
        pin = [c["station"]] if c and c["station"] != AUTO else []
        return list(dict.fromkeys([*pin, *c.get("order", ()), self.primary(), *sorted(self._views)]))

    def _target(self, unit: str, u: dict, ok: list[str], now: float) -> tuple[str, str, str]:
        c, have = u["choice"], u["line"][-1]
        if c is None:
            return self.primary(), "not chosen any more", "admin"
        if c["station"] != AUTO:
            return c["station"], ("chosen" if u["asked"] else "works again"), ("admin" if u["asked"] else "back")
        best, why = self._better(unit, now)
        if best in ok:
            return best, why, "reception"
        if have["by"] == "reception" and best is None:
            return have["station"], "", ""                      # (best() can't tell: it stays as it is)
        return (ok[0] if ok else have["station"]), "works again", "back"

    def _better(self, unit: str, now: float) -> tuple[str | None, str]:
        """Copies.best() for a unit. A trunked system's: the station best on talkgroups that hold BEST_SHARE of all the
        transmissions that say something; those that are about the same count against a move."""
        if self.best is None:
            return None, ""
        kept = self._best.get(unit)
        if kept and 0 <= now - kept[0] < BEST_EVERY_S:
            return kept[1:]
        votes: dict[str | None, int] = {}
        why = ""
        for key in sorted(self._keys.get(unit, ())) if unit.startswith("p25:") else [unit]:
            try:
                b = self.best(key)
                votes[b["best"]] = votes.get(b["best"], 0) + max(
                    [int(v["n"]) for v in b.values() if isinstance(v, dict)] or [0], default=0)
                why = why or (b["why"] if b["best"] else "")
            except Exception as e:  # noqa: BLE001 - a measurement: then it says nothing
                self.log(f"choice: {unit}: reception not known: {type(e).__name__}")
        total = sum(votes.values())
        best = next((s for s, n in votes.items() if s and total and n >= BEST_SHARE * total), None)
        if unit.startswith("p25:") and best:
            why = f"better on {100 * votes[best] // total} % of {total} transmissions"
        self._best[unit] = (now, best, f"reception: {why}" if best else "")
        return self._best[unit][1:]

    def _prove(self, unit: str, station: str, end: float) -> None:
        self._proof[(unit, station)] = max(end, self._proof.get((unit, station), 0.0))

    def _worked(self, unit: str, station: str, now: float) -> float:
        """When it last provably received the unit: a transmission of it, or its word, less what a dead receiver takes to
        show. Neither (a hub just started, a quiet channel): since the unit was set."""
        said = self._ok_at.get((unit, station), 0.0) - SILENT_S.get(unit.split(":", 1)[0], 130.0)
        return min(now, max(said, self._proof.get((unit, station), 0.0), self._units[unit]["set"]))

    @staticmethod
    def _close(u: dict, who: str | None, now: float) -> None:
        for h in u["holes"]:
            if h["who"] == who and h["to"] is None:
                h["to"] = now + SEAM_S

    def _move(self, unit: str, to: str, why: str, by: str, now: float) -> dict:
        have = self._units[unit]["line"][-1]["station"]
        since = self._worked(unit, have, now)                   # (whatever the move is for: it may be dead and not show it yet)

        def change(u: dict) -> None:
            self._close(u, None, now)
            u["line"].append({"at": now, "station": to, "from": have, "why": why, "by": by})
            u["holes"].append({"from": since - BEFORE_S, "to": now + SEAM_S, "who": None})
            if by == "down":
                u["holes"].append({"from": now, "to": None, "who": have})
            if to == (u["choice"]["station"] if u["choice"] else self.primary()):
                u["asked"] = False
        self._change(unit, change)
        self.log(f"choice: {unit}: from {have} to {to}: {why}")
        return {"unit": unit, "from": have, "to": to, "at": now, "why": why, "by": by}

    def _prune(self, now: float) -> None:
        for unit, u in list(self._units.items()):
            old = now - URGENT_S
            line = [m for i, m in enumerate(u["line"]) if i == len(u["line"]) - 1 or u["line"][i + 1]["at"] > old]
            holes = [h for h in u["holes"] if h["to"] is None or h["to"] > old]
            if u["choice"] is None and u["line"][-1]["at"] < old:
                left = {k: v for k, v in self._units.items() if k != unit}
                self.mdb.put(KEY, json.dumps(left, separators=(",", ":"), sort_keys=True))
                self._units = left
            elif len(line) < len(u["line"]) or len(holes) < len(u["holes"]):
                self._change(unit, lambda u, a=line, b=holes: u.update(line=a, holes=b))
        gone = [r for r in self._recs.values() if r.copy.end < now - (URGENT_S if r.urgent else APPLIED_S)]
        for r in gone:
            self._write(f"DELETE FROM {TABLE} WHERE kind = 'applied' AND id = ?", (r.id,))
            del self._recs[r.id]
            self._at[r.copy.key].remove((r.copy.start, r.id))
            for k in [*r.also, *((s, r.id) for s in r.slots.values())]:
                if self._ids.get(k) is r:
                    del self._ids[k]

    # -- an event ------------------------------------------------------------------------------------------------------

    def decide(self, station: str, kind: str, data: dict, at: float | None, now: float | None = None,
               audio: bytes | None = None) -> Decision:
        """at: when it began, hub time (listen.py began()); None: no usable time."""
        now = self.clock() if now is None else now
        with self._lock:
            self._load()
            if not self._units:
                return self._plain(station, kind, data, audio)
            # (a page's text whose page never came is that page)
            if kind in AFTER and (kind != "page_text" or self._went(station, data.get("id")) is not None
                                  or (station, str(data.get("id") or "")) in self._kept_ids):
                return self._after(station, kind, data, audio, now)
            unit = unit_of(kind, data)
            u = self._units.get(unit)
            if u is None:
                return self._plain(station, kind, data, audio, unit or "")
            if self._alone == station == self._carried(u, None):
                return Decision(APPLY, station, kind, data, audio, unit=unit)
            ev = self._event(station, kind, data, at, now, audio, unit)
            if ev.copy is not None:
                if ev.end <= now + 1:
                    self._prove(unit, station, ev.end)
                if unit.startswith("p25:"):
                    self._keys.setdefault(unit, set()).add(ev.copy.key)
            d = self._judge(ev, now)
            if d is None:
                self._keep(ev, now)
                return Decision(KEEP, station, kind, data, None, unit=unit, why="the carrier's is waited for" if ev.urgent
                                else "in case the carrier is down", _ev=ev)
            return d

    def _went(self, station: str, cid) -> _Applied | None:
        """What a station's own id was applied under, or joined."""
        return self._ids.get((station, cid)) if isinstance(cid, str) and cid else None

    def _plain(self, station: str, kind: str, data: dict, audio: bytes | None, unit: str = "") -> Decision:
        mine = station == self.primary()
        return Decision(APPLY if mine else DROP, station, kind, data, audio, unit=unit, why="" if mine else "the primary's")

    def _event(self, station: str, kind: str, data: dict, at: float | None, now: float, audio: bytes | None,
               unit: str) -> _Event:
        ev = _Event()
        ev.station, ev.kind, ev.data, ev.audio, ev.at, ev.unit, ev.came = station, kind, data, audio, at, unit, now
        ev.cid = data["id"] if isinstance(data.get("id"), str) else ""
        ev.start = ev.end = at if at is not None else now
        ev.copy, ev.kids, ev.tries, ev.given, ev.row = None, [], 0, False, False
        page = kind in ("page", "page_text")
        if at is not None and kind not in MARKS:
            try:
                skew = at - float(data["start"])
                c = ev.copy = copies._read(station, "page" if page else "traffic", data, None, skew, now)
                c.err = float(self.clock_err(station)) if self.clock_err is not None else 0.0
                ev.end = c.end
            except (KeyError, TypeError, ValueError):
                pass
        ev.urgent = page or kind == "alarm" or kind == "traffic" and data.get("emergency") is True
        comes = COMES_S.get("page" if page else kind, 0.0) + WAIT_S
        ev.deadline = min(ev.end, now) + comes if ev.copy is not None else now
        return ev

    def _judge(self, ev: _Event, now: float) -> Decision | None:
        """None: it waits."""
        u = self._units[ev.unit]
        if ev.kind in MARKS:
            return self._mark(ev, u, now)
        if ev.tries and now < ev.deadline:
            return None
        if ev.copy is None:                     # when it was on the air isn't known: nothing to pair it by
            if ev.station == self._carried(u, None):
                return self._apply(ev, None, now)
            if ev.urgent and u["choice"] is not None:
                return self._apply(ev, None, now, filled=True, maybe="?")
            return self._drop(ev, "no usable time")
        own = self._went(ev.station, ev.cid) or self._went(ev.station, ev.data.get("alarm_key"))
        again = None                            # the applied one its button is alarmed on already
        if own is not None and own.slots.get(ev.slot) == ev.station:
            if ev.slot == "alarm" or own.came == ev.cid:
                return self._apply(ev, own, now)                # sent again: the same id, the hub knows it
            own, again = None, own                              # (its button went to the transmission before this one)
        was = self._carried(u, ev.start)
        mine = was == ev.station or self._open(u, ev)
        rec, sure = (own, True) if own is not None else self._match(ev)
        maybe = ""
        if rec is not None and not sure and ev.urgent and (ev.slot not in rec.slots or ev.kind != "traffic"):
            rec, maybe = None, rec.id                           # in doubt an alert is given ...
        if rec is not None and "body" not in rec.slots and ev.slot == "body" and rec.slots["alarm"] != ev.station \
                and not _as_long(rec.copy, ev.copy):            # (its own station's event comes under that id, and is longer)
            rec, maybe, again = None, rec.id, rec if ev.urgent else None
        if rec is not None and own is None and ev.copy.page and self._more_pages(ev):
            if not mine and now < ev.deadline + WAIT_S:
                return None                                     # (one of its pages is out: the carrier's other one may come)
            rec, maybe = None, rec.id
        elif (rec is None or "body" not in rec.slots) and not maybe and ev.kind != "alarm":    # (partly in something applied)
            maybe = next((r.id for r in self._near(ev.copy) if "body" in r.slots
                          and min(r.copy.end, ev.end) - max(r.copy.start, ev.start) > 0.5), "")
        kind = ev.kind
        if rec is not None and ev.slot in rec.slots:            # ... and a transmission is a repeat
            if ev.kind == "traffic" and ev.urgent and "alarm" not in rec.slots:
                kind = "alarm"                                  # the applied copy didn't have the button
                again = None
            elif ev.kind == "traffic" and (not ev.urgent or mine) and self._mostly_new(ev):
                rec, maybe, again = None, rec.id, rec if ev.urgent else None
            else:
                return self._join(ev, rec)
        if kind == "alarm" and not maybe:                       # (one of its radios pressed in an alarm out already)
            maybe = next((r.id for r in self._near(ev.copy, "alarm") if r is not rec and r.button is not None
                          and r.button.ids & ev.copy.ids and _over(r.button, ev.copy) > 0), "")
        if was == ev.station:
            return self._apply(ev, rec, now, maybe=maybe, kind=kind, again=again)
        if u["choice"] is None or ev.start < u["set"]:
            return self._drop(ev, "from before it was chosen" if u["choice"] else "the primary's")
        old = ev.start < now - (URGENT_S if ev.urgent else APPLIED_S)
        if ev.urgent or rec is not None and "alarm" in rec.slots:
            if now >= ev.deadline or self._state.get((ev.unit, was), (None,))[0] is False or mine:
                return self._apply(ev, rec, now, filled=True, maybe=maybe or ("?" if old else ""), kind=kind, again=again)
            return None
        if old:
            return self._drop(ev, "too old to tell from what was applied")
        if mine:
            return self._apply(ev, rec, now, filled=True, maybe=maybe, kind=kind)
        if not (u["choice"]["failover"] or u["choice"]["station"] == AUTO):
            return self._drop(ev, "pinned")
        return None

    @staticmethod
    def _open(u: dict, ev: _Event) -> bool:
        return any(h["who"] in (None, ev.station) and h["from"] <= ev.end and ev.start < (h["to"] or float("inf"))
                   for h in u["holes"])

    def _mark(self, ev: _Event, u: dict, now: float) -> Decision | None:
        d = ev.data
        sig = (ev.kind, d.get("source"), d.get("minute")) if ev.kind == "activity" else \
            (ev.kind, d.get("system"), d.get("radio_id"), d.get("alias"))
        if self._carried(u, ev.start) != ev.station:
            had = self._marks.get(sig)
            if had is not None and (ev.kind == "activity" or abs(ev.start - had) < MARK_S):
                return self._drop(ev, "the carrier's is there")
            if u["choice"] is None or ev.start < max(u["set"], now - APPLIED_S):
                return self._drop(ev, "the primary's")
            if not self._open(u, ev):
                return None
        self._marks[sig] = ev.start
        self._marks.move_to_end(sig)
        while len(self._marks) > 5000:
            self._marks.popitem(last=False)
        return Decision(APPLY, ev.station, ev.kind, d, None, unit=ev.unit, heard=ev.start, _ev=ev,
                        filled=self._carried(u, ev.start) != ev.station)

    def _apply(self, ev: _Event, rec: _Applied | None, now: float, filled: bool = False, maybe: str = "",
               kind: str = "", again: _Applied | None = None) -> Decision:
        """again: what its emergency button is alarmed on already: not by this one too."""
        data, late = ev.data, filled and now - ev.end > LATE_S
        if rec is not None and rec.id != ev.cid:
            data = {**data, "id": rec.id}
        key = data.get("alarm_key")
        if (to := self._went(ev.station, key)) is not None and to.id != key:
            data = {**data, "alarm_key": to.id}
        if again is not None:
            data = {**data, "emergency": False}
        if late and not ev.kind.startswith("page"):
            data = {**data, "late": True}
        why = (f"only {ev.station} heard it" if ev.urgent else "fills a gap") if filled else ""
        return Decision(APPLY, ev.station, kind or ev.kind, data, ev.audio, rec.id if rec is not None else "", ev.unit, why,
                        filled, late, ev.start if ev.copy is not None else None, maybe, None, ev, rec, again)

    def _drop(self, ev: _Event, why: str) -> Decision:
        if ev.cid:
            self._let_go[(ev.station, ev.cid)] = None
            while len(self._let_go) > 5000:
                self._let_go.popitem(last=False)
        return Decision(DROP, ev.station, ev.kind, ev.data, None, unit=ev.unit, why=why, _ev=ev)

    def _join(self, ev: _Event, rec: _Applied) -> Decision:
        """Its copy of what is applied. Written down when it may be asked for after a takeover: an alert's, and the
        carrier's own (its text comes by this id)."""
        k = (ev.station, ev.cid)
        if ev.cid and k not in self._ids:
            self._ids[k] = rec
            rec.also.append(k)
            if rec.urgent or self._carried(self._units[ev.unit], ev.start) == ev.station:
                self._save_row("applied", rec.id, rec.copy.start, rec.doc())
        return Decision(JOIN, ev.station, ev.kind, ev.data, ev.audio, rec.id, ev.unit, "applied already",
                        heard=ev.start, better=self._is_better(ev, rec), _ev=ev, _rec=rec)

    @staticmethod
    def _is_better(ev: _Event, rec: _Applied) -> bool | None:
        if not ev.audio or not rec.audio:
            return bool(ev.audio) if bool(ev.audio) != bool(rec.audio) else None
        a, b = rec.copy, ev.copy
        whole = _length(_union([(a.start, a.end), (b.start, b.end)]))
        got = copies.scores(a.path, {"a": ([(a.nums, a.dur)], min(1.0, a.dur / whole)),
                                     "b": ([(b.nums, b.dur)], min(1.0, b.dur / whole))})
        return got["b"] - got["a"] > SAME[a.path] if len(got) == 2 else None

    # -- pairing -------------------------------------------------------------------------------------------------------

    def _near(self, c: _Copy, slot: str = "body") -> Iterator[_Applied]:
        """What other stations' events were applied on the channel round then."""
        rows, pad = self._at.get(c.key, []), 2 * TOL_MORE + TOL_PAGE
        i = bisect.bisect_left(rows, (c.start - self._longest.get(c.key, 0.0) - pad, ""))
        while i < len(rows) and rows[i][0] <= c.end + pad:
            r = self._recs[rows[i][1]]
            if r.slots.get(slot) != c.station:
                yield r
            i += 1

    def _match(self, ev: _Event) -> tuple[_Applied | None, bool]:
        """(the applied transmission it is a copy of, is that sure)."""
        found = None
        for r in self._near(ev.copy, ev.slot):
            have = r.button if ev.kind == "alarm" and r.button is not None else r.copy
            n = 2 if ev.cid and ev.cid in (r.id, *(i for _s, i in r.also)) else self._alike(have, ev)
            # (a second event of one station's for it: only another part of it)
            if n == 2 or n and (_over(have, ev.copy) >= 0.5 or all(s != ev.station for s, _i in r.also)):
                rank = (n, have is r.button, _over(have, ev.copy), -abs(have.start - ev.copy.start))
                if found is None or rank > found[0]:
                    found = rank, r
        return (found[1], found[0][0] == 2) if found else (None, False)

    @staticmethod
    def _alike(a: _Copy, ev: _Event) -> int:
        """2 one transmission, 1 it may be, 0 not."""
        b = ev.copy
        if a.page is not b.page:
            return 0
        err = a.err + b.err
        base = TOL_PAGE if a.page else TOL_PER_TX if a.per_tx and b.per_tx else TOL[a.path]
        over = _over(a, b)
        if ev.kind == "alarm" and a.ids and b.ids:              # a button is its radio's: one press, or two
            if a.ids & b.ids and min(a.end, b.end) - max(a.start, b.start) > -err:
                return 2 if b.ids <= a.ids else 1               # (1: another radio's too)
            if not a.ids & b.ids:
                return 0
        if abs(a.start - b.start) > base + min(err, TOL_MORE) and over < 0.5:
            return 0
        others = bool(a.ids and b.ids and not a.ids & b.ids)
        if _ByKeys().pair(a, b) is not None:
            return 2
        differ = others or bool(a.tones and b.tones) and not any(_tone(x, y) for x in a.tones for y in b.tones)
        if differ:
            return int(over >= 0.5)                             # (one station's one may be another's two)
        return 2 if over >= 0.8 and err <= 1.0 else 1           # (one channel carries one transmission at a time)

    def _mostly_new(self, ev: _Event) -> bool:
        """Most of it isn't in anything applied: the carrier died in the middle of it."""
        c = ev.copy
        had = [(max(c.start, r.copy.start), min(c.end, r.copy.end)) for r in self._near(c)
               if r.copy.start < c.end and r.copy.end > c.start and "body" in r.slots]
        new = c.dur - (_length(_union(had)) if had else 0.0)
        return new > PART_S or new > 1.0 and new > 0.5 * c.dur

    def _more_pages(self, ev: _Event) -> bool:
        """It has another department's tones too, in nothing applied: two pages on the air in a row, one event here."""
        named = [i for i, t in enumerate(ev.data.get("tones") or ()) if isinstance(t, dict) and t.get("names")]
        if len(ev.copy.tones) != len(ev.data.get("tones") or ()):
            return False
        have = [(t, r.copy.err) for r in self._near(ev.copy) for t in r.copy.tones]
        return any(not any(_tone(ev.copy.tones[i], t) and abs(ev.copy.tones[i][2] - t[2])
                           <= TOL_PAGE + min(ev.copy.err + err, TOL_MORE) for t, err in have) for i in named)

    # -- what follows an earlier one by its id -----------------------------------------------------------------------------

    def _after(self, station: str, kind: str, data: dict, audio: bytes | None, now: float) -> Decision:
        cid = data.get("id")
        rec = self._went(station, cid)
        if rec is None:
            if (ev := self._kept_ids.get((station, str(cid or "")))) is not None:
                return self._kid(ev, station, kind, data, audio)
            if (station, str(cid or "")) in self._let_go:
                return Decision(DROP, station, kind, data, why="its transmission isn't the hub's")
            # its clip isn't known here: from before the unit was set, or days old (a person's re-run). An id the hub
            # doesn't know changes nothing there, but a fill would be stored and waited for
            took = station == self.primary() or not data.get("fill") and any(
                m["station"] == station for u in self._units.values() for m in u["line"])
            return Decision(APPLY if took else DROP, station, kind, data, audio, why="" if took else "its clip isn't here")
        d = Decision(APPLY, station, kind, data if rec.id == cid else {**data, "id": rec.id}, audio, rec.id, rec.unit, _rec=rec)
        if rec.slots.get("body", station) == station:
            return d
        d.why = f"{rec.slots['body']}'s copy is the applied one"
        if kind in TEXTS and rec.waits:                         # no words yet: a page takes the first there are
            if rec.copy.page:
                return d
            self._texts.append((rec, d, now + TEXT_WAIT_S, False))
            return Decision(KEEP, station, kind, data, None, rec.id, rec.unit, "its own text is waited for")
        d.act, d.data = JOIN, data
        return d

    def _kid(self, ev: _Event, station: str, kind: str, data: dict, audio: bytes | None) -> Decision:
        ev.kids.append((kind, data))
        if ev.row:
            self._save_kept(ev)
        return Decision(KEEP, station, kind, data, None, unit=ev.unit, why="goes where its transmission goes")

    # -- what waits ------------------------------------------------------------------------------------------------------

    def _put(self, ev: _Event) -> None:
        bisect.insort(self._kept.setdefault(ev.unit, []), ev, key=lambda e: (e.start, e.came))
        if ev.cid and (ev.slot == "body" or (ev.station, ev.cid) not in self._kept_ids):
            self._kept_ids[(ev.station, ev.cid)] = ev
        self._n += 1
        self._bytes += len(ev.audio or b"")

    def _save_kept(self, ev: _Event) -> None:
        self._save_row("kept", f"{ev.station} {ev.kind} {ev.cid}", ev.start, {
            "station": ev.station, "kind": ev.kind, "data": ev.data, "at": ev.at, "came": ev.came, "unit": ev.unit,
            "kids": ev.kids})
        ev.row = True

    def _keep(self, ev: _Event, now: float) -> None:
        if ev.urgent:
            self._save_kept(ev)
        self._put(ev)
        if self._n <= KEEP_N and self._bytes <= KEEP_BYTES:
            return
        for e in sorted((e for rows in self._kept.values() for e in rows), key=lambda e: (e.urgent, e.came)):
            if self._bytes > KEEP_BYTES:
                self._bytes -= len(e.audio or b"")
                e.audio = None
            if self._n > KEEP_N and not e.urgent:
                self._drop(e, "")
                self._forget(e)
                self.dropped += 1
            if self._n <= KEEP_N and self._bytes <= KEEP_BYTES:
                return

    def _forget(self, ev: _Event) -> None:
        if ev.row:
            self._write(f"DELETE FROM {TABLE} WHERE kind = 'kept' AND id = ?", (f"{ev.station} {ev.kind} {ev.cid}",))
        rows = self._kept.get(ev.unit, [])
        if ev in rows:
            rows.remove(ev)
            self._n -= 1
            self._bytes -= len(ev.audio or b"")
        if self._kept_ids.get((ev.station, ev.cid)) is ev:
            del self._kept_ids[(ev.station, ev.cid)]

    def due(self, now: float | None = None) -> Iterator[Decision]:
        """What was kept and is to be applied (or joined) now, in order; done() after each, before the next is asked for."""
        now = self.clock() if now is None else now
        with self._lock:
            self._load()
            for rows in self._kept.values():
                for ev in rows:
                    ev.given = False
        while (d := self._next(now)) is not None:
            yield d

    def _next(self, now: float) -> Decision | None:
        with self._lock:
            for x in list(self._texts):
                rec, d, until, always = x
                down = self._state.get((rec.unit, rec.slots.get("body")), (None,))[0] is False
                if always or not rec.waits or now >= until or down:
                    self._texts.remove(x)
                    if always or rec.waits:
                        return d
            for unit in list(self._kept):
                for ev in list(self._kept[unit]):
                    if ev.given:
                        continue
                    d = self._judge(ev, now) if unit in self._units else self._drop(ev, "not chosen any more")
                    if d is None:
                        if now - ev.came > KEEP_S and not ev.urgent:
                            self._drop(ev, "")
                            self._forget(ev)
                        continue
                    if d.act == APPLY:
                        ev.given = True
                        return d
                    self._forget(ev)
                    if d.act == JOIN:
                        self._kids(ev, now)
                        return d
                if not self._kept[unit]:
                    del self._kept[unit]
        return None

    def _kids(self, ev: _Event, now: float) -> None:
        """What followed a kept event: now with it."""
        for kind, data in ev.kids:
            d = self._after(ev.station, kind, data, None, now)
            if d.act == APPLY:
                self._texts.append((d._rec, d, now, True))
        ev.kids = []

    def done(self, d: Decision, ok: bool = True, now: float | None = None) -> None:
        """After an APPLY: it went through (ok), or the hub couldn't apply it: then it isn't applied, and another station's
        copy still can be. After a JOIN whose better copy the hub took."""
        now = self.clock() if now is None else now
        ev, rec = d._ev, d._rec
        if d.act not in (APPLY, JOIN):
            return
        with self._lock:
            if ev is None:                                      # (a text; or a unit nobody set)
                if ok and rec is not None and rec.waits and d.act == APPLY and d.kind in TEXTS \
                        and d.data.get("status", "done") != "pending":
                    rec.waits = False
                    self._save_row("applied", rec.id, rec.copy.start, rec.doc())
                return
            kept = ev.given
            if not ok:
                ev.tries += 1
                if kept and ev.tries >= TRIES:
                    self.log(f"choice: {ev.unit}: a kept {ev.kind} could not be applied")
                    self._forget(ev)
                elif kept:
                    ev.deadline = now + RETRY_S                 # (given stays set until the next due())
                return
            if ev.copy is not None:
                if d.act == JOIN:
                    self._recopy(rec, ev.copy)
                    rec.audio = bool(ev.audio)
                else:
                    rec = self._applied(d, ev, rec)
                self._save_row("applied", rec.id, rec.copy.start, rec.doc())
            if kept:
                self._forget(ev)
                self._kids(ev, now)

    def _applied(self, d: Decision, ev: _Event, rec: _Applied | None) -> _Applied:
        if rec is None:
            rec = _Applied()
            rec.id, rec.unit, rec.copy, rec.slots, rec.also = ev.cid, ev.unit, ev.copy, {}, []
            rec.waits = rec.audio = rec.urgent = False
            rec.button, rec.came = None, ""
            self._index(rec)
        slot = "alarm" if d.kind == "alarm" else "body"
        if slot == "body" and "body" not in rec.slots:
            x = ev.data
            rec.waits = x.get("transcript_pending") == "station" or (
                ev.kind == "page" and x.get("status") == "pending" and x.get("stt") not in ("aws", "pool"))
            rec.came = ev.cid
            self._recopy(rec, ev.copy)                          # (an alarm until now: a moment only)
        rec.slots.setdefault(slot, ev.station)
        if slot == "alarm" and rec.button is None:
            rec.button = ev.copy
        if ev.data.get("emergency") is True:                    # (also when it was alarmed elsewhere: once is enough)
            rec.slots.setdefault("alarm", ev.station)
            if d._again is not None and rec.button is None:
                rec.button = d._again.button or d._again.copy
        rec.urgent, rec.audio = rec.urgent or ev.urgent, rec.audio or bool(ev.audio)
        if ev.cid:
            if ev.cid != rec.id and (ev.station, ev.cid) not in rec.also:
                rec.also.append((ev.station, ev.cid))
            self._ids[(ev.station, ev.cid)] = rec
        return rec

    def _recopy(self, r: _Applied, c: _Copy) -> None:
        self._at[r.copy.key].remove((r.copy.start, r.id))
        del self._recs[r.id]
        r.copy = c
        self._index(r)

    def _index(self, r: _Applied) -> None:
        if (old := self._recs.get(r.id)) is not None:
            self._at[old.copy.key].remove((old.copy.start, old.id))
        self._recs[r.id] = r
        bisect.insort(self._at.setdefault(r.copy.key, []), (r.copy.start, r.id))
        self._longest[r.copy.key] = max(r.copy.dur, self._longest.get(r.copy.key, 0.0))
        for s in r.slots.values():
            self._ids[(s, r.id)] = r
        for k in r.also:
            self._ids[k] = r


def _over(a: _Copy, b: _Copy) -> float:
    return (min(a.end, b.end) - max(a.start, b.start)) / min(a.dur, b.dur)


def _as_long(a: _Copy, b: _Copy) -> bool:
    """b is all of what the alarm a was raised on, as far as that says (at a key-up it has no length yet)."""
    return a.dur < 1.5 or abs(a.dur - b.dur) <= max(1.0, 0.3 * max(a.dur, b.dur))
