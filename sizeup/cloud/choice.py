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
               A trunked system's also when it says it works and sends nothing at all while another sends SILENT_N
               transmissions in a row with radio ids, on talkgroups this one is known to send (_silent)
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
A button is its radio's: another radio's press is another alarm, whatever transmission it lies in. `emergency_id` in an
event says which radio pressed (optional); without it, any of its ids may have.

Words: a transmission with the alarms' own words in it (proof.hears) is an emergency from the moment they are known,
mostly its retext. When another's copy of it is the applied one, the words go through under that one's id; but another
radio's mayday (or, without ids, clearly other words) is a transmission of its own, `maybe` the applied one. A page's do,
when the applied copy gave none or is clearly the shorter.

Kept in hub.sqlite (behind its fence: a hub that can't write moves nothing and acks nothing):
    the choices, timelines and holes     else a takeover judges a backlog by the wrong station: doubles, and losses
    what was applied, and its copies' ids     else the other copy of a page alerts again after a takeover. Written by
                                         done(), after it: a crash in between may alert twice, never lose the page
    what waits or is kept, and a page or emergency being applied, without the audio     it is acked already: else a
                                         takeover loses it, or the mayday its words turn out to be; or alerts again under
                                         the other copy's id: due() gives what was being applied again, first, same id
Each call's changes go there together (_whole); refused (FencedWrite: nothing is acked), the call was never made.
In memory only: the audio of all that, and what was let go (its words may still turn out to be a mayday)."""

from __future__ import annotations

import bisect
import copy
import functools
import json
import re
import sqlite3
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Callable, Iterator

from sizeup.cad import proof
from sizeup.cad.alarms import KEYWORDS
from sizeup.cloud import copies
from sizeup.cloud.copies import KINDS, SAME, TEXTS, TOL, TOL_MORE, TOL_PAGE, TOL_PER_TX, _Copy, _length, _num, _tone, _union
from sizeup.config import PAGING_CONTINUE_S, PAGING_HANG_S
from sizeup.fence import FencedWrite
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
TRIES, RETRY_S, RETRY_MAX_S = 5, 5.0, 30.0     # a kept event that couldn't be applied; a page or an emergency: until URGENT_S
DONE_S = 60.0                   # an event given to be applied is waited for this long, when done() doesn't come
SILENT_N, SILENT_LAG_S = 5, 10.0        # a system's carrier is dead after so many in a row, the last this long ago at least
QUIET_S = 7200.0                # ... and what may still show that is kept this long
PAST_S = 8.0                    # a page's event runs on this long past what was applied: there may be a second one in it
SPARE_BYTES = 12 << 20          # joined copies' audio, for when their words turn out to be the better ones
LINE_N, HOLES_N = 200, 40       # a unit's moves and holes kept: the oldest are merged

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
    more: bool = False          # a page's words: of another part of it, to be added to those it has, not put in their place
    cid: str = ""               # its station's own id for it: what that station is asked about it by
    _ev: object = field(default=None, repr=False)
    _rec: object = field(default=None, repr=False)
    _again: object = field(default=None, repr=False)
    _row: str = ""              # the kept row that goes once this is applied
    _tries: int = 0
    _given: bool = False
    _had: object = None         # its applied one's `mayday` before it: [that], put back when this can't be applied


class _Event:
    __slots__ = ("station", "kind", "data", "audio", "at", "start", "end", "unit", "copy", "cid", "urgent", "came",
                 "deadline", "kids", "tries", "given", "row", "button", "held", "doing", "apart", "back", "to", "out")

    @property
    def slot(self) -> str:
        return "alarm" if self.kind == "alarm" else "body"


_KEPT = ("station", "key", "page", "start", "end", "err", "tones", "per_tx", "nums")    # of a _Copy, for a takeover


class _Applied:
    """One transmission that was applied: under `id`; whose event is its alarm and its body; the copies joined to it.
    button: its alarm's own copy, its ids those that may have pressed. came: its body's id at its station. lens: when each
    copy was, by "<station> <id>". read: the same of those whose words it has. who: its body's radio ids. mayday: an
    alarm word is in them: [that copy's radio ids, its words, its station, its id there, its length]. calls: [the mayday it
    had], while that one is given and not done(): a takeover gives it again."""
    __slots__ = ("id", "unit", "copy", "slots", "also", "waits", "audio", "urgent", "button", "came", "lens", "read", "mayday",
                 "who", "others", "calls")

    def doc(self) -> dict:
        return {"copy": self._flat(self.copy), "button": self._flat(self.button) if self.button is not None else None,
                "unit": self.unit, "slots": self.slots, "also": self.also, "waits": self.waits, "audio": self.audio,
                "urgent": self.urgent, "came": self.came, "lens": self.lens, "read": self.read,
                "mayday": self.calls[0] if self.calls else self.mayday,
                "who": sorted(self.who), "others": [[e.station, e.kind, e.data, e.at, e.came] for e in self.others.values()]}

    @staticmethod
    def _flat(c: _Copy) -> dict:
        return {"ids": sorted(c.ids), **{k: getattr(c, k) for k in _KEPT}}

    @staticmethod
    def _copy(d: dict) -> _Copy:
        c = _Copy()
        for k in _KEPT:
            setattr(c, k, d[k])
        c.start, c.end, c.err = float(c.start), float(c.end), float(c.err)
        c.path, c.tones, c.ids = c.key.split(":", 1)[0], [tuple(t) for t in d["tones"]], set(d["ids"])
        return c

    @classmethod
    def load(cls, rid: str, d: dict) -> _Applied:
        r = cls()
        r.id, r.unit, r.slots, r.waits = rid, d["unit"], dict(d["slots"]), d["waits"]
        r.also, r.audio, r.urgent = [tuple(x) for x in d["also"]], d["audio"], d["urgent"]
        r.came, r.lens, r.read, r.mayday = d["came"], dict(d["lens"]), [[float(x), float(y)] for x, y in d["read"]], d["mayday"]
        r.who, r.others, r.calls = set(d["who"]), {}, None                     # others: the transmissions that joined it, as they came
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


def _words(kind: str, d: dict) -> tuple[str, bool]:
    """(what an event says was said, is speech-to-text done with it)."""
    text = next((x for k in (("raw", "text") if kind.startswith("page") else ("text", "raw"))
                 if isinstance(x := d.get(k), str) and x.strip()), "")
    return text, d.get("status", "done") not in ("pending", "remote")


def _sound(u) -> bool:
    """A unit's kept choice, timeline and holes can be used."""
    def num(x) -> bool:
        return _num(x) is not None
    try:
        c = u["choice"]
        return num(u["set"]) and isinstance(u["asked"], bool) and bool(u["line"]) and isinstance(u["line"], list) and all(
            num(m["at"]) and all(isinstance(m[k], str) for k in ("station", "from", "why", "by")) for m in u["line"]) and all(
            num(h["from"]) and (h["to"] is None or num(h["to"])) and isinstance(h["who"], (str, type(None)))
            for h in u["holes"]) and all(isinstance(k, str) and num(v) for k, v in u["mute"].items()) and (
            c is None or isinstance(c["station"], str) and isinstance(c["order"], list) and isinstance(c["failover"], bool))
    except (KeyError, TypeError, AttributeError):
        return False


def _tidy(u: dict) -> None:
    """Merges the holes that overlap, and the oldest past HOLES_N; folds the oldest moves past LINE_N into one hole."""
    if (n := len(u["line"]) - LINE_N) > 0:
        u["holes"].append({"from": u["line"][0]["at"], "to": u["line"][n]["at"], "who": None})
        del u["line"][:n]
    inf, rows = float("inf"), []
    for h in sorted(u["holes"], key=lambda h: h["from"]):
        was = next((x for x in reversed(rows) if x["who"] == h["who"]), None)
        if was is not None and h["from"] <= (inf if was["to"] is None else was["to"]):
            was["to"] = None if None in (was["to"], h["to"]) else max(was["to"], h["to"])
        else:
            rows.append(dict(h))
    while len(rows) > HOLES_N and len(old := [h for h in rows if h["to"] is not None][:2]) == 2:
        a, b = old
        a.update(to=max(a["to"], b["to"]), who=a["who"] if a["who"] == b["who"] else None)
        rows = [h for h in rows if h is not b]
    u["holes"] = rows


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


def _whole(call: Callable) -> Callable:
    """What a call changes is written at its end, all of it or nothing. A hub that may not write: as if it was never made."""
    @functools.wraps(call)
    def made(self, *args, **kw):
        with self._lock:
            had = dict(self._rows), self._out.copy(), list(self._texts)
            try:
                got = call(self, *args, **kw)
                self._flush()
                return got
            except FencedWrite:
                self._undo(*had)
                raise
    return made


class Choice:
    def __init__(self, mdb, primary: Callable[[], str], best: Callable[[str], dict] | None = None,
                 clock_err: Callable[[str], float] | None = None, log: Callable[[str], None] = print,
                 clock: Callable[[], float] = time.time, distress: Callable[[str], bool] | None = None):
        """mdb: the hub's MonitorDb. primary(): the primary's id. best(key): Copies.best. clock_err(station): how far its
        corrected times may be off, s (Copies measures it). distress(text): the alarms' words are in it (the hub: with the
        phrases set in Settings)."""
        self.distress = distress or (lambda text: proof.hears(text, KEYWORDS))
        self.mdb, self.primary, self.best, self.clock_err, self.log, self.clock = mdb, primary, best, clock_err, log, clock
        self._lock = threading.RLock()
        self._loaded = False
        self._began = clock()
        # kept: unit -> {choice: {station, order, failover} | None, set, asked, line: [{at, station, from, why, by}],
        # holes: [{from, to, who}]}
        self._units: dict[str, dict] = {}
        self._rows: dict[tuple[str, str], tuple[float, str] | None] = {}   # (kind, id) -> not written yet (None: to go)
        self._left: tuple = ([], {}, [])                           # what _undo() leaves to _load()
        self._pressed: OrderedDict = OrderedDict()                 # (station, id) whose button came as an event of its own
        self._let_go: OrderedDict = OrderedDict()                  # (station, id) not applied, nor what follows it: the event
        self._spare: OrderedDict = OrderedDict()                   # (station, id) -> (audio, copy) of a joined copy
        self._spare_bytes = 0
        self._clear()
        self._sign: dict[tuple[str, str], float] = {}              # (unit, station): the last radio id or key-up it sent
        self._lag: dict[tuple[str, str], deque] = {}               # ... how long after its end a transmission came
        self._sends: dict[tuple[str, str], set[str]] = {}          # ... the talkgroups it is known to send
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

    def _clear(self) -> None:
        """What _load() makes of hub.sqlite."""
        self._recs: dict[str, _Applied] = {}
        self._ids: dict[tuple[str, str], _Applied] = {}            # (station, its id) -> where it went
        self._at: dict[str, list[tuple[float, str]]] = {}          # key -> [(start, applied id)], sorted
        self._longest: dict[str, float] = {}
        self._kept: dict[str, list[_Event]] = {}                   # unit -> by start
        self._kept_ids: dict[tuple[str, str], _Event] = {}
        self._bytes = self._n = 0
        self._out: OrderedDict = OrderedDict()                     # ... -> an event given to be applied, until done()
        self._joined: OrderedDict = OrderedDict()                  # ... -> its event: its words may be another's mayday
        self._texts: list[list] = []                              # [_Applied, Decision, until, True: whatever there is by then]

    # -- hub.sqlite --------------------------------------------------------------------------------------------------

    def _load(self) -> None:
        if self._loaded:
            return
        units, rows = {}, []
        text = self.mdb.get(KEY, "") or "{}"
        try:
            got = json.loads(text)
            for k, u in got.items():
                if isinstance(u, dict) and _sound(u):
                    units[k] = u
                else:
                    self.log(f"choice: {k[:60]}: what was kept can't be read: as if never set")
        except (ValueError, AttributeError, RecursionError) as e:
            self.log(f"choice: what was kept can't be read: nothing is set ({type(e).__name__})")
        with self.mdb._lock:
            try:
                rows = self.mdb.db.execute(f"SELECT kind, id, doc FROM {TABLE}").fetchall()
            except sqlite3.OperationalError as e:
                if "no such table" not in str(e):
                    raise
        self._units = units
        rows = {(kind, rid): doc for kind, rid, doc in rows}
        for k, x in self._rows.items():                         # (not written yet: it counts all the same)
            rows.pop(k, None) if x is None else rows.update({k: x[1]})
        for (kind, rid), doc in sorted(rows.items()):
            try:
                d = json.loads(doc)
                if kind == "applied":
                    self._index(r := _Applied.load(rid, d))
                    for station, k, data, at, came in d["others"]:
                        self._joins(r, self._event(station, k, data, at, came, None, r.unit))
                else:
                    ev = self._event(d["station"], d["kind"], d["data"], d["at"], d["came"], None, d["unit"])
                    ev.kids, ev.row, ev.urgent = [tuple(k) for k in d["kids"]], True, d["urgent"] is True
                    ev.apart = str(d.get("apart") or "")
                    if d["doing"] is True:                      # (the app may have it already: now, under the same id)
                        ev.doing, ev.deadline, ev.to, ev.out = True, 0.0, str(d.get("to") or ""), self.clock()
                        if ev.slot == "body":
                            self._out[(ev.station, ev.cid)] = ev
                    self._put(ev)
            except Exception as e:  # noqa: BLE001 - one row: the others count
                self.log(f"choice: a kept row not read: {type(e).__name__}")
        for r in self._recs.values():
            for k in r.lens:
                self._sends.setdefault((r.unit, k.rsplit(" ", 1)[0]), set()).add(r.copy.key)
            if (s := r.slots.get("body")):
                self._prove(r.unit, s, r.copy.end)
        self._take_back()
        self._loaded = True

    def _undo(self, rows: dict, out: OrderedDict, texts: list) -> None:
        """A call that may not write was never made: memory is read again from hub.sqlite (_load), and keeps what isn't there:
        what the stations said, the sound, what was let go, and what was out or waited before the call."""
        self._rows = rows
        if not self._loaded:
            return
        self._left, self._loaded = ([ev for evs in self._kept.values() for ev in evs], out, texts), False
        self._clear()

    def _take_back(self) -> None:
        kept, out, texts = self._left
        self._left = ([], {}, [])
        now = {self._row_id(ev): ev for evs in self._kept.values() for ev in evs}
        for old in kept:
            if not old.cid:
                self._put(old)                                  # (never written)
            elif (ev := now.get(self._row_id(old))) is not None:
                ev.audio, ev.given, ev.to, ev.out = old.audio, old.given, old.to, old.out
                self._bytes += len(ev.audio or b"")
                if old.tries:
                    ev.tries, ev.deadline = old.tries, old.deadline
        held = {k: ev for k, ev in self._kept_ids.items() if ev.slot == "body"}
        for k, old in out.items():
            self._out[k] = ev = held.get(k, old)
            ev.to, ev.out = old.to, old.out
        for x in texts:
            if (x[1].station, x[1].cid) not in held:            # (else they are on it)
                x[0] = x[1]._rec = self._now(x[1], x[0])
                self._texts.append(x)

    def _now(self, d: Decision, rec: _Applied) -> _Applied:
        """The applied one a decision is about, as it is since (_undo)."""
        new = self._recs.get(rec.id, rec)
        if new is not rec and d._had is not None and not new.mayday:
            new.mayday, new.calls = rec.mayday, rec.calls
        return new

    def _write(self, *todo: tuple[str, tuple]) -> None:
        """All of it, or nothing."""
        with self.mdb._lock:
            db = self.mdb.db
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute(SCHEMA)
                for sql, args in todo:
                    db.execute(sql, args)
                db.execute("COMMIT")
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def _flush(self) -> None:
        """Writes what changed. What can't be written now must not stop the event it is for: with the next (a lost lease
        does: FencedWrite)."""
        if not self._rows:
            return
        try:
            self._write(*((f"DELETE FROM {TABLE} WHERE kind = ? AND id = ?", k) if x is None else
                          (f"INSERT INTO {TABLE} (kind, id, at, doc) VALUES (?, ?, ?, ?) ON CONFLICT(kind, id) DO UPDATE SET "
                           "at = excluded.at, doc = excluded.doc", (*k, *x)) for k, x in self._rows.items()))
            self._rows.clear()
        except sqlite3.OperationalError as e:
            self.log(f"choice: not written down yet: {type(e).__name__}")
        except (sqlite3.Error, ValueError) as e:                # (one of them never will be: it mustn't hold up the next)
            self._rows.clear()
            self.log(f"choice: not written down: {type(e).__name__}")

    def _row(self, kind: str, rid: str, at: float, doc: dict) -> None:
        self._rows[(kind, rid)] = at, json.dumps(doc, separators=(",", ":"))

    def _save(self, rec: _Applied) -> None:
        self._row("applied", rec.id, rec.copy.start, rec.doc())

    def _change(self, unit: str, change: Callable[[dict], None]) -> None:
        """A unit's choice, timeline or holes: written first, then so."""
        new = dict(self._units)
        u = new[unit] = copy.deepcopy(new[unit]) if unit in new else {
            "choice": None, "set": self.clock(), "asked": False, "line": [], "holes": [], "mute": {}}
        change(u)
        _tidy(u)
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
            if unit in self._units:                             # (its pages and emergencies that wait are still applied)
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
                try:
                    self._prune(now)
                except Exception as e:  # noqa: BLE001 - the next hour
                    self.log(f"choice: old rows not removed: {type(e).__name__}")
            try:
                self._flush()
            except FencedWrite:                                 # (nothing of this call's: what couldn't be written before)
                pass
            return moves

    def _step_unit(self, unit: str, now: float) -> dict | None:
        if not self._views:
            return None
        early = now - self._began < START_S
        have = self._units[unit]["line"][-1]["station"]
        for s in {*self._views, have}:
            k, got = (unit, s), _works(self._views.get(s), unit, early)
            if got[0]:
                got = self._silent(unit, s, have, now) or got
            if k not in self._state or self._state[k][0] is not got[0]:
                self._since[k] = now
            self._state[k] = got
            if got[0]:
                self._ok_at[k] = now
        u = self._units[unit]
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

    def _silent(self, unit: str, station: str, have: str, now: float) -> tuple[bool, str] | None:
        """A system's station that says it works and decodes nothing (its `mute`, kept: since when). Until it sends something
        from after that."""
        if not unit.startswith("p25:"):
            return None
        last = max(self._proof.get((unit, station), 0.0), self._sign.get((unit, station), 0.0))
        since = self._units[unit]["mute"].get(station)
        if since is not None and last > since:
            self._change(unit, lambda u: u["mute"].pop(station))
            since = None
        if since is None and station == have:
            late = max(self._lag.get((unit, station), ()), default=0.0)     # (its word may only be slow)
            sends, rows = self._sends.get((unit, station), ()), {}
            for ev in self._kept.get(unit, ()):
                if ev.station != have and ev.kind == "traffic" and ev.copy is not None and ev.copy.ids and ev.start > last \
                        and ev.copy.key in sends and self._state.get((unit, ev.station), (None,))[0]:
                    rows.setdefault(ev.station, []).append(ev)
            for got in rows.values():
                if len(got) >= SILENT_N and now - got[SILENT_N - 1].end >= min(60.0, max(SILENT_LAG_S, 1.5 * late + 2.0)):
                    since = last if got[0].start - last < QUIET_S else got[0].start     # (since its last sign of life)
                    self._change(unit, lambda u: u["mute"].update({station: since}))
                    break
        return (False, "says it works and hears nothing") if since is not None else None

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
        if (mute := self._units[unit]["mute"].get(station)) is not None:
            return min(now, mute)
        said = self._ok_at.get((unit, station), 0.0) - SILENT_S.get(unit.split(":", 1)[0], 130.0)
        return min(now, max(said, self._proof.get((unit, station), 0.0), self._units[unit]["set"]))

    @staticmethod
    def _close(u: dict, who: str | None, now: float) -> None:
        for h in u["holes"]:
            if h["who"] == who and h["to"] is None:
                h["to"] = now + SEAM_S

    def _move(self, unit: str, to: str, why: str, by: str, now: float) -> dict:
        have = self._units[unit]["line"][-1]["station"]
        since = self._worked(unit, have, now) - (0.5 if have in self._units[unit]["mute"] else BEFORE_S)
        # (whatever the move is for: it may be dead and not show it yet)

        def change(u: dict) -> None:
            self._close(u, None, now)
            u["line"].append({"at": now, "station": to, "from": have, "why": why, "by": by})
            u["holes"].append({"from": since, "to": now + SEAM_S, "who": None})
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
        gone = {r.id: r for r in self._recs.values() if r.copy.end < now - (URGENT_S if r.urgent else APPLIED_S)}
        if not gone:
            return
        self._write((f"DELETE FROM {TABLE} WHERE kind = 'applied' AND id IN (SELECT value FROM json_each(?))",
                     (json.dumps(list(gone)),)))
        for r in gone.values():
            del self._recs[r.id]
            self._rows.pop(("applied", r.id), None)
            for k in [*r.also, *((s, r.id) for s in r.slots.values())]:
                if self._ids.get(k) is r:
                    del self._ids[k]
        for key in {r.copy.key for r in gone.values()}:
            self._at[key] = [x for x in self._at[key] if x[1] not in gone]

    # -- an event ------------------------------------------------------------------------------------------------------

    @_whole
    def decide(self, station: str, kind: str, data: dict, at: float | None, now: float | None = None,
               audio: bytes | None = None) -> Decision:
        """at: when it began, hub time (listen.py began()); None: no usable time."""
        now = self.clock() if now is None else now
        with self._lock:
            try:
                self._load()
            except sqlite3.Error as e:                          # who carries what can't be read now: no page waits for that
                self.log(f"choice: not read: {type(e).__name__}")
                d = self._plain(station, kind, data, audio)
                if d.act == DROP and (kind in ("page", "page_text", "alarm") or data.get("emergency") is True):
                    d.act, d.maybe = APPLY, "?"
                return d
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
                    self._sends.setdefault((unit, station), set()).add(ev.copy.key)
                    if kind == "traffic" and 0 <= now - ev.end < LATE_S:
                        self._lag.setdefault((unit, station), deque(maxlen=20)).append(now - ev.end)
            elif kind in MARKS and ev.start <= now + 1:
                self._sign[(unit, station)] = max(ev.start, self._sign.get((unit, station), 0.0))
            k = (station, ev.cid)
            was = (self._kept_ids.get(k) or self._out.get(k)) if ev.cid else None
            if was is not None and was.kind == kind:            # (sent again while the first waits or is out: it is that one)
                ev.kids, ev.row, ev.held, ev.to, ev.urgent = was.kids, was.row, was.held, was.to, was.urgent or ev.urgent
                self._forget(was, row=False)
                if ev.slot == "body":
                    self._out.pop(k, None)
            d = self._judge(ev, now)
            if d is None:
                self._keep(ev, now)
                return Decision(KEEP, station, kind, data, None, unit=unit, why="the carrier's is waited for" if ev.urgent
                                else "in case the carrier is down", _ev=ev)
            self._give(d, now)
            if d.act == DROP:
                self._forget(ev)
            elif d._ev is not ev or d.act == JOIN:
                self._release(ev, now, d)
            if d.act != APPLY or d._ev is not ev:               # (remembered, not its sound)
                ev.audio = None if not ev.back else ev.audio
            return d

    def _give(self, d: Decision, now: float) -> None:
        """An APPLY goes out: until done() its id and its words are as good as applied."""
        ev = d._ev
        if d.act == APPLY and ev is not None and ev.cid and ev.copy is not None and ev.slot == "body":
            ev.to, ev.out = d.data["id"] if d.kind != "alarm" else "", now
            self._out[(ev.station, ev.cid)] = ev
            while len(self._out) > 500:
                self._out.popitem(last=False)
        if d.act == APPLY and ev is not None and ev.cid and ev.copy is not None and not ev.doing and (
                ev.urgent or ev.to not in ("", ev.cid)):        # (until done(): a hub that dies in between gives it again)
            ev.doing = True
            self._save_kept(ev)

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
        ev.copy, ev.kids, ev.tries, ev.given, ev.row, ev.held, ev.button = None, [], 0, False, False, False, None
        ev.to, ev.out = "", 0.0
        ev.doing, ev.back, ev.apart = False, False, ""                        # (apart: the applied one it joined, and shouldn't have)
        page = kind in ("page", "page_text")
        if at is not None and kind not in MARKS:
            try:
                skew = at - float(data["start"])
                c = ev.copy = copies._read(station, "page" if page else "traffic", data, None, skew, now)
                c.err = float(self.clock_err(station)) if self.clock_err is not None else 0.0
                ev.end = c.end
                if kind == "alarm" or kind == "traffic" and data.get("emergency") is True:
                    by = data.get("emergency_id")               # who pressed: one of its radios
                    by = {x for x in str(by).replace(",", " ").split() if x} if isinstance(by, (str, int)) \
                        and not isinstance(by, bool) else set()
                    ev.button = copy.copy(c)
                    ev.button.ids = by or c.ids
                    if kind == "alarm":
                        ev.copy = ev.button
            except (KeyError, TypeError, ValueError):
                pass
        ev.urgent = page or kind == "alarm" or kind == "traffic" and (
            data.get("emergency") is True or self._cries(kind, data))
        comes = COMES_S.get("page" if page else kind, 0.0) + WAIT_S
        ev.deadline = min(ev.end, now) + comes if ev.copy is not None else now
        return ev

    def _cry(self, kind: str, data: dict) -> str:
        """Its words, when an alarm word is among them."""
        return next((x for k in ("text", "raw", "alt_text")
                     if isinstance(x := data.get(k), str) and x.strip() and self.distress(x)), "")

    def _cries(self, kind: str, data: dict) -> bool:
        return bool(self._cry(kind, data))

    def _another(self, ids, words: str, dur: float, had: list) -> bool:
        """A mayday is another person's than the one there is (`had`, as _Applied.mayday): a radio that one hasn't. Its radio
        being there says it is the same only when that one has just the one and this copy isn't clearly longer; else, and
        without ids, it is another's when half its words or more aren't in that one's."""
        ids, had_ids = set(ids), set(had[0])
        if ids and had_ids:
            if not ids <= had_ids:
                return True
            if len(had_ids) == 1 and dur - had[4] <= PART_S:
                return False
        a, b = ({w for w in re.findall(r"\w+", x.lower()) if not self.distress(w)} for x in (words, had[1]))
        return bool(a) and (len(a - b) >= 0.5 * len(a) if b else bool(had[1]) and len(had_ids) > 1)

    @staticmethod
    def _had(rec: _Applied) -> list:
        return rec.mayday or [sorted(rec.who), "", "", "", rec.copy.dur]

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
            if ev.urgent and (u["choice"] is not None or ev.held or ev.station == self.primary()):
                return self._apply(ev, None, now, filled=True, maybe="?")
            return self._drop(ev, "no usable time")
        if ev.apart and (rec := self._recs.get(ev.apart)) is not None and self._went(ev.station, ev.cid) is None:
            again = rec if ev.button is not None and ev.button.ids <= (rec.button or rec.copy).ids else None
            return self._apply(ev, None, now, filled=self._carried(u, ev.start) != ev.station, maybe=rec.id, again=again)
        if ev.to and "body" not in getattr(rec := self._recs.get(ev.to), "slots", ()):
            d = self._apply(ev, rec, now, filled=self._carried(u, ev.start) != ev.station)
            d.data = {**d.data, "id": ev.to}                    # (given before, and nobody said how it went: the same id)
            return d
        own = self._went(ev.station, ev.cid) or self._went(ev.station, ev.data.get("alarm_key"))
        if ev.slot == "alarm" and own is not None and own.slots.get("alarm") not in (None, ev.station) \
                and not ev.copy.ids <= (own.button or own.copy).ids:
            own = None                          # (the transmission is there, its alarm is another radio's)
        again = None                            # the applied one its button is alarmed on already
        if own is not None and own.slots.get(ev.slot) == ev.station:
            if ev.slot == "alarm" or own.came == ev.cid:
                return self._apply(ev, own, now)                # sent again: the same id, the hub knows it
            own, again = None, own                              # (its button went to the transmission before this one)
        was = self._carried(u, ev.start)
        mine = was == ev.station or self._open(u, ev)
        rec, sure = (own, True) if own is not None else self._match(ev)
        maybe = ""
        if rec is not None and "body" not in rec.slots and ev.slot == "body" and ev.button is not None and rec.button is not None \
                and ev.button.ids and rec.button.ids and not ev.button.ids <= rec.button.ids:
            rec, maybe = None, rec.id                           # (an alarm is out by itself: another radio's)
        if rec is not None and not sure and ev.urgent and (ev.slot not in rec.slots or ev.kind != "traffic"):
            rec, maybe = None, rec.id                           # in doubt an alert is given ...
        if rec is not None and "body" not in rec.slots and ev.slot == "body" and rec.slots["alarm"] != ev.station \
                and not _as_long(rec.copy, ev.copy):            # (its own station's event comes under that id, and is longer)
            rec, maybe, again = None, rec.id, rec if ev.button is not None else None
        if rec is not None and own is None and ev.copy.page and self._more_pages(ev):
            if not mine and now < ev.deadline + WAIT_S:
                return None                                     # (one of its pages is out: the carrier's other one may come)
            rec, maybe = None, rec.id
        elif (rec is None or "body" not in rec.slots) and not maybe and ev.kind != "alarm":    # (partly in something applied)
            maybe = next((r.id for r in self._near(ev.copy) if "body" in r.slots
                          and min(r.copy.end, ev.end) - max(r.copy.start, ev.start) > 0.5), "")
        if rec is not None and ev.slot == "body" and "body" not in rec.slots and any(
                k != (ev.station, ev.cid) and x.to == rec.id and now - x.out < DONE_S for k, x in self._out.items()):
            return None                                         # (one is being applied there: done() first)
        kind = ev.kind
        if rec is not None and ev.slot in rec.slots:            # ... and a transmission is a repeat
            pressed = ev.kind == "traffic" and ev.button is not None and not (
                {(ev.station, ev.cid), (ev.station, ev.data.get("alarm_key"))} & self._pressed.keys())
            cry = next((c for k, x in ((ev.kind, ev.data), *ev.kids) if (c := self._cry(k, x))), "") if ev.kind == "traffic" else ""
            if cry and (self._another(ev.copy.ids, cry, ev.copy.dur, self._had(rec))
                        or pressed and "alarm" not in rec.slots and not rec.mayday):
                # another's mayday, or a button and a mayday the applied one has neither of: a transmission of its own
                out = ev.button is not None and "alarm" in rec.slots and ev.button.ids <= (rec.button or rec.copy).ids
                rec, maybe, again = None, rec.id, rec if out else None
            elif pressed and "alarm" not in rec.slots:
                kind = "alarm"                                  # the applied copy didn't have the button
                again = None
            elif pressed and not ev.button.ids <= (rec.button or rec.copy).ids:
                rec, maybe, again = None, rec.id, None          # another radio's, and its alarm never came: with this
            elif ev.kind == "traffic" and (ev.button is None or mine) and self._mostly_new(ev):
                rec, maybe, again = None, rec.id, rec if ev.button is not None else None
            else:
                if ev.slot == "alarm":
                    self._press(ev)
                return self._join(ev, rec)
        if kind == "alarm" and not maybe:                       # (one of its radios pressed in an alarm out already)
            maybe = next((r.id for r in self._near(ev.copy, "alarm") if r is not rec and r.button is not None
                          and r.button.ids & ev.copy.ids and _over(r.button, ev.copy) > 0), "")
        if was == ev.station:
            return self._apply(ev, rec, now, maybe=maybe, kind=kind, again=again)
        if (u["choice"] is None or ev.start < u["set"]) and not (
                ev.urgent and (ev.held or ev.station == self.primary())):     # (nobody else's may be there)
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
        elif rec is None and ev.slot == "body" and (had := self._recs.get(ev.cid)) is not None and "body" in had.slots:
            data = {**data, "id": f"{ev.cid}-2"}                # (another's body is under its alarm's id: the app would drop it)
        key = data.get("alarm_key")
        if (to := self._went(ev.station, key)) is not None and to.id != key:
            data = {**data, "alarm_key": to.id}
        if again is not None:
            data = {**data, "emergency": False}
        if late and not ev.kind.startswith("page"):
            data = {**data, "late": True}
        why = (f"only {ev.station} heard it" if ev.urgent else "fills a gap") if filled else ""
        return Decision(APPLY, ev.station, kind or ev.kind, data, ev.audio, rec.id if rec is not None else "", ev.unit, why,
                        filled, late, ev.start if ev.copy is not None else None, maybe, cid=ev.cid, _ev=ev,
                        _rec=rec, _again=again)

    def _drop(self, ev: _Event, why: str) -> Decision:
        if ev.cid:
            if ev.slot == "body" and ev.kind not in MARKS or (ev.station, ev.cid) not in self._let_go:
                self._let_go[(ev.station, ev.cid)] = ev
            if not ev.held:
                ev.audio = None
            while len(self._let_go) > 2000:
                self._let_go.popitem(last=False)
        return Decision(DROP, ev.station, ev.kind, ev.data, None, unit=ev.unit, why=why, _ev=ev)

    def _join(self, ev: _Event, rec: _Applied) -> Decision:
        """Its copy of what is applied. Written down when it may be asked for after a takeover: an alert's, and the
        carrier's own (its text comes by this id)."""
        k, better = (ev.station, ev.cid), self._is_better(ev, rec)
        if ev.slot == "body":
            rec.lens[f"{ev.station} {ev.cid}"] = [ev.copy.start, ev.copy.end]
        new = ev.cid and k not in self._ids
        if new:
            self._ids[k] = rec
            rec.also.append(k)
        if ev.slot == "body" and ev.cid and not ev.copy.page:
            new = new or k not in rec.others
            self._joins(rec, ev)
        if new:
            self._save(rec)
        if ev.slot == "body":
            if ev.audio and ev.cid:
                self._spare_bytes += len(ev.audio) - len(self._spare.pop(k, (b"",))[0])
                self._spare[k] = (ev.audio, ev.copy)            # (_joined: the same bytes, let go by _spare)
                while self._spare and self._spare_bytes > SPARE_BYTES:
                    self._spare_bytes -= len(self._spare.popitem(last=False)[1][0])
            if _words(ev.kind, ev.data)[0] and (ev.copy.page or self._cries(ev.kind, ev.data)):
                d = self._after(ev.station, "page_text" if ev.copy.page else "retext", ev.data, ev.audio, ev.came)
                if d.act == APPLY:                              # its words, under the applied one's id
                    return d
        return Decision(JOIN, ev.station, ev.kind, ev.data, ev.audio, rec.id, ev.unit, "applied already",
                        heard=ev.start, better=better, cid=ev.cid, _ev=ev, _rec=rec)

    def _joins(self, rec: _Applied, ev: _Event) -> None:
        """A transmission's words may come later, and be another's mayday."""
        k = (ev.station, ev.cid)
        rec.others[k] = self._joined[k] = ev
        while len(self._joined) > 2000:
            self._joined.popitem(last=False)

    @staticmethod
    def _is_better(ev: _Event, rec: _Applied) -> bool | None:
        if not ev.audio or not rec.audio:
            return bool(ev.audio) if bool(ev.audio) != bool(rec.audio) else None
        a, b = rec.copy, ev.copy
        if a.page and abs(b.dur - a.dur) > PART_S:
            return b.dur > a.dur                                # (one of them has only a part of the page)
        if a.page and not rec.waits and not rec.read and ev.data.get("status") not in ("no_voice", "no_speech"):
            return True                                         # (nobody was heard talking in the applied one)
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
            # (an alarm by its own ids: its transmission may have joined one whose button is another radio's)
            n = 2 if ev.cid and ev.kind != "alarm" and ev.cid in (r.id, *(i for _s, i in r.also)) else self._alike(have, ev)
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
        """It has tones that are in nothing applied (named or not), or (not the same start and tones) goes on well past it, at
        either end: two pages on the air in a row, one event here."""
        near = [r for r in self._near(ev.copy) if r.copy.start < ev.end and r.copy.end > ev.start]
        have = [(t, r.copy.err) for r in near for t in r.copy.tones]
        if any(not any(_tone(x, t) and abs(x[2] - t[2]) <= TOL_PAGE + min(ev.copy.err + err, TOL_MORE) for t, err in have)
               for x in ev.copy.tones):
            return True
        if ev.copy.tones and any(abs(r.copy.start - ev.start) <= TOL_PAGE + min(ev.copy.err + r.copy.err, TOL_MORE) for r in near):
            return False                                        # (the same page, and more of it: its words go on that one)
        past = max(ev.end - max(r.copy.end for r in near), min(r.copy.start for r in near) - ev.start) if near else 0.0
        return past > PAST_S

    # -- what follows an earlier one by its id -----------------------------------------------------------------------------

    def _after(self, station: str, kind: str, data: dict, audio: bytes | None, now: float) -> Decision:
        cid = data.get("id")
        rec = self._went(station, cid)
        if rec is not None and rec.came != cid and isinstance(cid, str):
            for had in (self._kept_ids, self._out):             # (its alarm went there; its transmission isn't settled)
                if (ev := had.get((station, cid))) is not None and ev.slot == "body":
                    return self._kid(ev, station, kind, data, audio)
        if rec is None:
            if (ev := self._kept_ids.get((station, str(cid or "")))) is not None:
                return self._kid(ev, station, kind, data, audio)
            if (ev := self._out.get((station, str(cid or "")))) is not None:
                return self._kid(ev, station, kind, data, audio)
            if (ev := self._let_go.get((station, str(cid or "")))) is not None:
                if ev.kind == "traffic" and ev.copy is not None and self._cries(kind, data):
                    ev = copy.copy(ev)                          # (let go as ordinary traffic: it isn't)
                    ev.tries, ev.given, ev.kids = 0, False, list(ev.kids)
                    self._put(ev)
                    return self._kid(ev, station, kind, data, audio)
                return Decision(DROP, station, kind, data, why="its transmission isn't the hub's")
            # its clip isn't known here: from before the unit was set, or days old (a person's re-run). An id the hub
            # doesn't know changes nothing there, but a fill would be stored and waited for
            took = station == self.primary() or not data.get("fill") and any(
                m["station"] == station for u in self._units.values() for m in u["line"])
            return Decision(APPLY if took else DROP, station, kind, data, audio, why="" if took else "its clip isn't here")
        d = Decision(APPLY, station, kind, data if rec.id == cid else {**data, "id": rec.id}, audio, rec.id, rec.unit,
                     cid=str(cid), _rec=rec)
        mine = rec.slots.get("body", station) == station
        words, over = _words(kind, data)
        cries = not rec.copy.page and self._cries(kind, data)
        if cries:                                               # (the same words are out under the transmission beside it?)
            d.maybe = next((r.id for r in self._near(rec.copy, "") if r is not rec and r.mayday
                            and min(r.copy.end, rec.copy.end) - max(r.copy.start, rec.copy.start) > -BEFORE_S), "")
        if cries and not mine and (ev := self._joined.get((station, str(cid)))) is not None and self._another(
                ev.copy.ids, self._cry(kind, data), ev.copy.dur, self._had(rec)):
            return self._part(ev, rec, kind, data, audio)
        x, y = rec.lens.get(f"{station} {cid}") or (rec.copy.start, rec.copy.end)
        if cries and mine and rec.mayday and rec.mayday[2] != station and self._another(
                rec.mayday[0], rec.mayday[1], rec.mayday[4], [rec.who, self._cry(kind, data), "", "", y - x]) and (
                ev := self._joined.get((rec.mayday[2], rec.mayday[3]))) is not None:
            self._part(ev, rec, "retext", {"id": ev.cid, "text": rec.mayday[1], "status": "done", "fill": True}, None)
        if cries and not mine and not rec.mayday:
            if kind != "alt_text":                              # (`fill`: the alarms read it, whatever the row says)
                d.kind, d.data = "retext", {**{k: data[k] for k in (
                    "text", "raw", "status", "model", "confidence", "vocab_v", "late") if k in data}, "id": rec.id, "fill": True}
            d.why = "an alarm word, not in the applied copy"
            return self._called(d, rec, self._cry(kind, data))
        if kind in TEXTS and rec.copy.page and over:
            span = rec.lens.get(f"{station} {cid}") or [rec.copy.start, rec.copy.end]
            new = _beside(span, rec.read) > PART_S              # (it has a part that gave the page no words yet)
            d.more = new and _beside([min(x for x, _y in rec.read), max(y for _x, y in rec.read)], [span]) > PART_S \
                if rec.read else False
            if mine and (not rec.read or words and (new or all(_beside(x, [span]) <= PART_S for x in rec.read))):
                return d
            if not mine and words and (rec.waits or not rec.read or new):
                if not d.more and (x := self._spare.get((station, str(cid)))) is not None and not rec.waits:
                    d.audio, d.better = x[0], True
                return d
        elif mine:
            return self._called(d, rec, self._cry(kind, data)) if cries else d
        d.why = f"{rec.slots['body']}'s copy is the applied one"
        if kind in TEXTS and rec.waits and over and not mine:   # no words yet: the first there are, in a while
            self._texts.append([rec, d, now + TEXT_WAIT_S, False])
            return Decision(KEEP, station, kind, data, None, rec.id, rec.unit, "its own text is waited for")
        d.act, d.data = JOIN, data
        return d

    def _called(self, d: Decision, rec: _Applied, cry: str) -> Decision:
        """A mayday is given to an applied one: what comes before done() is compared with it already."""
        ev = self._joined.get((d.station, d.cid))
        x, y = rec.lens.get(f"{d.station} {d.cid}") or (rec.copy.start, rec.copy.end)
        d._had = [rec.mayday]
        rec.calls = rec.calls or d._had
        rec.mayday = [sorted(ev.copy.ids if ev is not None else rec.who), cry, d.station, d.cid, y - x]
        return d

    def _part(self, ev: _Event, rec: _Applied, kind: str, data: dict, audio: bytes | None) -> Decision:
        """A copy that joined holds another's mayday: due() gives it as a transmission of its own."""
        k = (ev.station, ev.cid)
        del self._joined[k]
        rec.others.pop(k, None)
        if self._ids.get(k) is rec:
            del self._ids[k]
        rec.also = [x for x in rec.also if x != k]
        rec.lens.pop(f"{ev.station} {ev.cid}", None)
        self._save(rec)
        if (x := self._spare.pop(k, None)) is not None:
            self._spare_bytes -= len(x[0])
            ev.audio = x[0]
        ev.apart, ev.tries, ev.given, ev.kids, ev.doing, ev.urgent = rec.id, 0, False, [], False, True
        ev.back = True
        if not any(e is ev for e in self._kept.get(ev.unit, ())):
            self._put(ev)
        return self._kid(ev, ev.station, kind, data, audio)

    def _kid(self, ev: _Event, station: str, kind: str, data: dict, audio: bytes | None) -> Decision:
        ev.kids = [*(x for x in ev.kids if x != (kind, data)), (kind, data)]       # (sent again: once)
        if not ev.urgent and ev.kind == "traffic" and self._cries(kind, data):
            ev.urgent, ev.deadline = True, ev.came              # an emergency now: the carrier has had its time
        self._save_kept(ev)
        return Decision(KEEP, station, kind, data, None, unit=ev.unit, why="goes where its transmission goes")

    # -- what waits ------------------------------------------------------------------------------------------------------

    def _put(self, ev: _Event) -> None:
        bisect.insort(self._kept.setdefault(ev.unit, []), ev, key=lambda e: (e.start, e.came))
        if ev.cid and (ev.slot == "body" or (ev.station, ev.cid) not in self._kept_ids):
            self._kept_ids[(ev.station, ev.cid)] = ev
        ev.held = True
        self._n += 1
        self._bytes += len(ev.audio or b"")

    @staticmethod
    def _row_id(ev: _Event) -> str:
        return f"{ev.station} {ev.kind} {ev.cid}"

    def _save_kept(self, ev: _Event) -> None:
        self._row("kept", self._row_id(ev), ev.start, {
            "station": ev.station, "kind": ev.kind, "data": ev.data, "at": ev.at, "came": ev.came, "unit": ev.unit,
            "kids": ev.kids, "urgent": ev.urgent, "doing": ev.doing, "apart": ev.apart, "to": ev.to})
        ev.row = True

    def _keep(self, ev: _Event, now: float) -> None:
        was = self._kept_ids.get((ev.station, ev.cid)) if ev.cid else None
        if was is not None and was.kind == ev.kind:             # (sent again: the hub died before it said so)
            ev.kids, ev.row, ev.urgent = was.kids, was.row, was.urgent or ev.urgent
            self._forget(was, row=False)
        if ev.cid:                                              # (not written: it is in memory all the same)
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

    def _forget(self, ev: _Event, row: bool = True) -> None:
        rows = self._kept.get(ev.unit, [])
        if ev in rows:
            rows.remove(ev)
            self._n -= 1
            self._bytes -= len(ev.audio or b"")
            if ev in (self._let_go.get((ev.station, ev.cid)), self._joined.get((ev.station, ev.cid))):
                ev.audio = None
        if self._kept_ids.get((ev.station, ev.cid)) is ev:
            del self._kept_ids[(ev.station, ev.cid)]
        if self._out.get((ev.station, ev.cid)) is ev:
            del self._out[(ev.station, ev.cid)]
        if ev.row and row:
            self._rows[("kept", self._row_id(ev))] = None

    def due(self, now: float | None = None) -> Iterator[Decision]:
        """What was kept and is to be applied (or joined) now, in order; done() after each, before the next is asked for."""
        now = self.clock() if now is None else now
        with self._lock:
            self._load()
            for rows in self._kept.values():
                for ev in rows:
                    ev.given = False
            for x in self._texts:
                x[1]._given = False
            most = 100 + 4 * (len(self._texts) + sum(1 + len(ev.kids) for rows in self._kept.values() for ev in rows))
        for _ in range(most):                                   # (each comes once; the rest, if ever, with the next due())
            if (d := self._next(now)) is None:
                return
            yield d

    @_whole
    def _next(self, now: float) -> Decision | None:
        with self._lock:
            for x in list(self._texts):
                rec, d, until, always = x
                if d._given:
                    continue
                if not always and not rec.waits:
                    self._texts.remove(x)
                elif now >= until or not always and \
                        self._state.get((rec.unit, rec.slots.get("body")), (None,))[0] is False:
                    if d._had is not None and rec.mayday and rec.mayday[2:4] != [d.station, d.cid]:
                        # (another copy's mayday went there since)
                        new = self._after(d.station, d.kind, {**d.data, "id": d.cid}, None, now)
                        if new.act != APPLY:
                            self._texts.remove(x)
                            if d._row and new.act != KEEP:
                                self._rows[("kept", d._row)] = None
                            continue
                        new._row, new._tries, new.late = d._row, d._tries, d.late
                        x[1] = d = new
                    x[3] = d._given = True                      # (it stays until done())
                    return d
            for unit in list(self._kept):
                for ev in sorted(self._kept[unit], key=lambda e: not e.doing):
                    if ev.given:
                        continue
                    ev.back = False
                    d = self._judge(ev, now) if unit in self._units else \
                        self._apply(ev, None, now, filled=True, maybe="?") if ev.urgent else self._drop(ev, "not chosen any more")
                    if d is None:
                        if self._out.get((ev.station, ev.cid)) is ev:       # (it was given; no more)
                            del self._out[(ev.station, ev.cid)]
                        quiet = unit.startswith("p25:") and self._proof.get(
                            (unit, self._carried(self._units[unit], None)), 0.0) < ev.start      # (it may turn out dead)
                        if now - ev.came > (QUIET_S if quiet else KEEP_S) and not ev.urgent:
                            self._drop(ev, "")
                            self._forget(ev)
                        continue
                    if d.act == APPLY and d._ev is ev:
                        ev.given = True
                        self._give(d, now)
                        return d
                    if d.act in (APPLY, JOIN):                  # (APPLY: the words of a copy that joins)
                        self._release(ev, now, d)
                        return d
                    self._forget(ev)
                if not self._kept[unit]:
                    del self._kept[unit]
        return None

    def _release(self, ev: _Event, now: float, d: Decision | None = None) -> None:
        """A kept event is settled (d: with its words still to apply): what followed it goes with it now. Its row goes when
        the last of that is applied."""
        if ev.back:                                             # (it holds another's mayday: it waits again, by itself)
            return
        last = d if d is not None and d._ev is None else None
        kids, ev.kids = ev.kids, []
        self._forget(ev, row=False)                             # (first: else its texts would wait for it again)
        for i, (kind, data) in enumerate(kids):
            x = self._after(ev.station, kind, data, None, now)
            if ev.back:
                ev.kids += kids[i + 1:]
                self._save_kept(ev)
                return
            if x.act == APPLY:
                if x._rec is not None and not x._rec.copy.page and now - x._rec.copy.end > LATE_S:
                    x.late, x.data = True, {**x.data, "late": True}
                self._texts.append([x._rec, x, now, True])
                last = x
        if last is not None and ev.row:
            last._row = self._row_id(ev)
        elif ev.row:
            self._rows[("kept", self._row_id(ev))] = None

    @_whole
    def done(self, d: Decision, ok: bool = True, now: float | None = None) -> None:
        """After an APPLY: it went through (ok), or the hub couldn't apply it: then it isn't applied, and another station's
        copy still can be. After a JOIN whose better copy the hub took."""
        now = self.clock() if now is None else now
        ev, rec = d._ev, d._rec
        if d.act not in (APPLY, JOIN):
            return
        with self._lock:
            self._load()
            if rec is not None:
                rec = d._rec = self._now(d, rec)
            if ev is not None and ev.cid and (was := self._kept_ids.get((ev.station, ev.cid))) not in (None, ev) \
                    and was.doing and was.kind == ev.kind:      # (read again since it was given: _undo)
                ev, ev.given = was, True
            if ev is None:                                      # (a text; or a unit nobody set)
                x = next((x for x in self._texts if x[1] is d), None)
                if not ok and x is None and d._had is not None:
                    rec.mayday, rec.calls = d._had[0], None     # (it comes again)
                if ok:
                    self._read(d, rec)
                    if x is not None:
                        self._texts.remove(x)
                    if d._row:
                        self._rows[("kept", d._row)] = None
                elif x is not None:                             # (from due(): nobody sends it again)
                    d._tries += 1
                    x[2] = now + min(RETRY_MAX_S, RETRY_S * 2 ** min(d._tries - 1, 9))
                    wakes = rec is not None and (rec.copy.page or rec.urgent or self._cries(d.kind, d.data))
                    if now - rec.copy.end >= URGENT_S if wakes else d._tries >= TRIES:
                        self.log(f"choice: {d.unit}: a {d.kind} could not be applied")
                        self._texts.remove(x)
                        if d._row:
                            self._rows[("kept", d._row)] = None
                return
            kept = ev.given
            if d.act == APPLY and ev.slot == "body" and (ev.station, ev.cid) in self._out:
                del self._out[(ev.station, ev.cid)]
            if not ok:
                ev.tries, ev.to = ev.tries + 1, ""
                if not kept:                                    # (the station sends it again, as ever)
                    if ev.kids:                                 # (what followed it is acked: it waits for it)
                        ev.doing = False
                        self._keep(ev, now)
                    elif ev.row:
                        self._rows[("kept", self._row_id(ev))] = None
                elif now - ev.came >= URGENT_S if ev.urgent else ev.tries >= TRIES:
                    self.log(f"choice: {ev.unit}: a kept {ev.kind} could not be applied")
                    self._forget(ev)
                else:                                           # (given stays set until the next due())
                    ev.deadline = now + min(RETRY_MAX_S, RETRY_S * 2 ** min(ev.tries - 1, 9))
                return
            if ev.copy is not None:
                if d.act == JOIN:
                    if not d.better or ev.apart or rec.id not in self._recs:
                        return
                    new = copy.copy(ev.copy)
                    if new.dur < rec.copy.dur:                  # (what was applied stays as long as it was)
                        new.start, new.end, new.tones = rec.copy.start, rec.copy.end, rec.copy.tones
                    self._recopy(rec, new)
                    rec.audio = True
                else:
                    rec = self._applied(d, ev, rec)
                self._save(rec)
            if d.act == APPLY and (kept or ev.row or ev.kids):             # (a JOIN was settled when it was given)
                self._release(ev, now)

    def _read(self, d: Decision, rec: _Applied | None) -> None:
        """An applied one has its words now (or none came of it)."""
        words, over = _words(d.kind, d.data)
        if rec is None or not over or d.kind not in TEXTS and d.kind != "alt_text" or d.act != APPLY:
            return
        was = (rec.waits, rec.read, rec.mayday, rec.audio)
        if d.kind in TEXTS:
            rec.waits = False
            if words:
                rec.read = [*(rec.read if d.more else ()),
                            rec.lens.get(f"{d.station} {d.cid}") or [rec.copy.start, rec.copy.end]]
        if d._had is not None:
            rec.urgent, rec.calls = True, None
        rec.audio = rec.audio or bool(d.better)
        if was != (rec.waits, rec.read, rec.mayday, rec.audio) or d._had is not None:
            self._save(rec)

    def _applied(self, d: Decision, ev: _Event, rec: _Applied | None) -> _Applied:
        if rec is None:
            rec = self._recs.get(d.data.get("id") or "")        # (done() of its alarm, say, came after this one's)
        if rec is None:
            rec = _Applied()
            rec.id, rec.unit, rec.copy, rec.slots, rec.also = d.data.get("id") or "", ev.unit, ev.copy, {}, []
            rec.waits = rec.audio = rec.urgent = False
            rec.button, rec.came, rec.lens, rec.read, rec.mayday = None, "", {}, [], None
            rec.who, rec.others, rec.calls = set(), {}, None
            self._index(rec)
        slot = "alarm" if d.kind == "alarm" else "body"
        if slot == "body" and "body" not in rec.slots:
            x = ev.data
            rec.waits = x.get("transcript_pending") == "station" or (
                ev.kind == "page" and x.get("status") == "pending" and x.get("stt") not in ("aws", "pool"))
            rec.came = ev.cid
            span = rec.lens[f"{ev.station} {ev.cid}"] = [ev.copy.start, ev.copy.end]
            words, over = _words(ev.kind, x)
            rec.read = [span] if words and over else []
            rec.who = set(ev.copy.ids)
            if not ev.copy.page and (cry := self._cry(ev.kind, x)):
                rec.mayday = [sorted(rec.who), cry, ev.station, ev.cid, ev.copy.dur]
            self._recopy(rec, ev.copy)                          # (an alarm until now: a moment only)
        rec.slots.setdefault(slot, ev.station)
        if slot == "alarm":
            rec.button = rec.button or ev.button
            self._press(ev)
            if ev.kind == "traffic" and ev.cid:                 # (its body is the applied one's: a copy that joined)
                rec.lens[f"{ev.station} {ev.cid}"] = [ev.copy.start, ev.copy.end]
                self._joins(rec, ev)
        if ev.data.get("emergency") is True:                    # (also when it was alarmed elsewhere: once is enough)
            rec.slots.setdefault("alarm", ev.station)
            if rec.button is None:
                rec.button = d._again.button or d._again.copy if d._again is not None else ev.button
        rec.urgent, rec.audio = rec.urgent or ev.urgent, rec.audio or bool(ev.audio)
        if ev.cid:
            if ev.cid != rec.id and (ev.station, ev.cid) not in rec.also:
                rec.also.append((ev.station, ev.cid))
            old = self._ids.get((ev.station, ev.cid))
            self._point((ev.station, ev.cid), rec)
            if rec.came == ev.cid and old is not None and old is not rec:
                old.also = [k for k in old.also if k != (ev.station, ev.cid)]   # (what follows it goes to its body)
                self._save(old)
                self._ids[(ev.station, ev.cid)] = rec
        return rec

    def _press(self, ev: _Event) -> None:
        self._pressed[(ev.station, ev.cid)] = None
        while len(self._pressed) > 2000:
            self._pressed.popitem(last=False)

    def _point(self, k: tuple[str, str], r: _Applied) -> None:
        """Where a station's id went: to what has its body (its alarm may be out by itself)."""
        old = self._ids.get(k)
        if old is None or "body" in r.slots or "body" not in old.slots:
            self._ids[k] = r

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
        for k in [*((s, r.id) for s in r.slots.values()), *r.also]:
            self._point(k, r)


def _over(a: _Copy, b: _Copy) -> float:
    return (min(a.end, b.end) - max(a.start, b.start)) / min(a.dur, b.dur)


def _beside(span: list[float], had: list[list[float]]) -> float:
    """How much of a span lies in none of the others, s."""
    parts = [(max(span[0], a), min(span[1], b)) for a, b in had if a < span[1] and b > span[0]]
    return span[1] - span[0] - (_length(_union(parts)) if parts else 0.0)


def _as_long(a: _Copy, b: _Copy) -> bool:
    """b is all of what the alarm a was raised on, as far as that says (at a key-up it has no length yet)."""
    return a.dur < 1.5 or abs(a.dur - b.dur) <= max(1.0, 0.1 * max(a.dur, b.dur))
