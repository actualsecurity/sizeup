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

One record per (station, id, alarm or body): an _Event, in one state, with the words that followed it and aren't applied yet:
    WAITS       kept here, in case the carrier's doesn't come
    GIVEN       handed out to be applied, until done(). Nobody says how it went for DONE_S: due() gives it again, same id, as a
                new hub would, each time until somebody does
    APPLIED     under `to`: what is on the log and alarmed (an _Applied), with the copies joined to it
    JOINED      a copy of what is applied under `to`. Its words may turn out to be another's mayday: then it waits again
    LET_GO      not applied. Its words may turn out to be a mayday: then it waits
A call (decide, done, due's next) touches the records it changes (_touch); at its end they are written together (_whole).
Refused (FencedWrite: nothing is acked), they are put back: the call was never made. Not possible now (a full disk): they
wait in _late, and step() writes them in pieces.

Kept in hub.sqlite (behind its fence: a hub that can't write moves nothing and acks nothing):
    the choices, timelines and holes     else a takeover judges a backlog by the wrong station: doubles, and losses
    what was applied, with its copies     else the other copy of a page alerts again after a takeover. Written by done(),
                                         after it: a crash in between may alert twice, never lose the page
    what waits, and a page or emergency given, without the audio     it is acked already: else a takeover loses it, or
                                         the mayday its words turn out to be; or alerts again under the other copy's id:
                                         due() gives it again, first, same id
In memory only: the audio of all that, and what was let go."""

from __future__ import annotations

import bisect
import copy
import functools
import itertools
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
WAITS, GIVEN, APPLIED, JOINED, LET_GO = "waits", "given", "applied", "joined", "let go"     # an _Event's state ("": none)
SETTLED = (APPLIED, JOINED)
AUTO = "auto"
AFTER = frozenset((*TEXTS, "rerun", "alt_text"))     # events that follow an earlier one, by its id
MARKS = frozenset(("heard", "activity"))             # a radio id heard, a minute's key-ups: of a unit, no transmission

WAIT_S = 2.0                    # a page only another station heard: applied this long after the carrier's should be here,
COMES_S = {"page": PAGING_HANG_S + PAGING_CONTINUE_S + 0.5}     # ... which is this long after it ended (radio/page.py PageHold)
KEEP_S = 300.0                  # what others heard is kept this long after it came ...
KEEP_N, KEEP_BYTES = 3000, 36 << 20     # ... at most; past it the oldest ordinary ones go, their audio first (the audio of
#                                 joined copies counts: their words may turn out to be the better ones)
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
DONE_S = 5.0                    # an event given to be applied is waited for this long, when done() doesn't come
LATE_N, FULL_S = 200, 5.0       # rows that couldn't be written: so many a second later on, and tried again after this
SAY_S = 60.0                    # the same trouble is logged this often at most
SILENT_N, SILENT_LAG_S = 5, 10.0        # a system's carrier is dead after so many in a row, the last this long ago at least
QUIET_S = 7200.0                # ... and what may still show that is kept this long
PAST_S = 8.0                    # a page's event runs on this long past what was applied: there may be a second one in it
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
    _word: object = field(default=None, repr=False)     # (its record's key, the word of it this is)
    _had: object = None         # its applied one's `mayday` before it: [that], put back when this can't be applied


class _Event:
    """What a station sent under an id of its own. words: [kind, data, not before, tries, round] each, what followed it and
    isn't applied. held: it is acked, nobody sends it again. gives: [kind, id, maybe, again's id] it was given as. round:
    of due(), it was given in. pressed: its button came as an alarm. span: its copy's start and end. row: what the file has."""
    __slots__ = ("station", "kind", "data", "audio", "at", "start", "end", "unit", "copy", "cid", "n", "urgent", "came",
                 "deadline", "words", "tries", "round", "button", "held", "apart", "state", "to", "gives", "out", "pressed",
                 "span", "row")

    @property
    def slot(self) -> str:
        return "alarm" if self.kind == "alarm" else "body"

    @property
    def key(self) -> tuple:
        return self.station, self.slot, self.cid or self.n

    @property
    def name(self) -> tuple[str, str]:
        return "kept", f"{self.station} {self.kind} {self.cid}"

    def doc(self) -> dict | None:
        """Its row (None: none), while it isn't settled."""
        gives = self.gives if self.state == GIVEN and (self.urgent or self.to != self.cid) else None
        if not self.cid or not (self.state == WAITS or self.state == GIVEN and (self.held or gives or self.words)):
            return None
        return {"station": self.station, "kind": self.kind, "data": self.data, "at": self.at, "came": self.came,
                "unit": self.unit, "words": [w[:4] for w in self.words], "urgent": self.urgent, "apart": self.apart,
                "gives": gives}


_KEPT = ("station", "key", "page", "start", "end", "err", "tones", "per_tx", "nums")    # of a _Copy, for a takeover


class _Applied:
    """One transmission that was applied: under `id`; whose event is its alarm and its body; of: the records under it.
    button: its alarm's own copy, its ids those that may have pressed. came: its body's id at its station. read: when the
    copies were whose words it has. who: its body's radio ids. mayday: an alarm word is in them: [that copy's radio ids, its
    words, its station, its id there, its length]. calls: [the mayday it had], while that one is given and not done(): a
    takeover gives it again."""
    __slots__ = ("id", "unit", "copy", "slots", "of", "waits", "audio", "urgent", "button", "came", "read", "mayday", "who",
                 "calls", "start", "row", "gone")

    @property
    def name(self) -> tuple[str, str]:
        return "applied", self.id

    def also(self) -> list[tuple[str, str]]:
        """The other ids it has."""
        return [(e.station, e.cid) for e in self.of.values() if e.cid != self.id or e.state == JOINED]

    def doc(self) -> dict | None:
        return None if self.gone else {
            "copy": self._flat(self.copy), "button": self._flat(self.button) if self.button is not None else None,
            "unit": self.unit, "slots": self.slots, "waits": self.waits, "audio": self.audio, "urgent": self.urgent,
            "came": self.came, "read": self.read, "mayday": self.calls[0] if self.calls else self.mayday,
            "who": sorted(self.who), "of": [[e.station, e.kind, e.cid, e.state, e.pressed, e.span, [w[:4] for w in e.words],
                                             e.data if e.state == JOINED else None, e.at, e.came] for e in self.of.values()]}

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
        r.audio, r.urgent, r.came, r.mayday = d["audio"], d["urgent"], d["came"], d["mayday"]
        r.read, r.who, r.calls, r.gone = [[float(x), float(y)] for x, y in d["read"]], set(d["who"]), None, False
        r.copy, r.button = cls._copy(d["copy"]), cls._copy(d["button"]) if d["button"] else None
        r.of, r.row, r.start = {}, 0, r.copy.start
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
            self._rows, self._was = {}, {}
            try:
                got = call(self, *args, **kw)
                self._save(self._rows)
                return got
            except FencedWrite:
                self._undo()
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
        self._ids: dict[tuple, _Event] = {}                        # (station, alarm or body, its id) -> its record
        self._recs: dict[str, _Applied] = {}
        self._rows: dict[tuple[str, str], _Event | _Applied] = {}  # what this call changed, by row
        self._late: dict[tuple[str, str], _Event | _Applied] = {}  # what couldn't be written yet
        self._late_at = 0.0                                        # ... is tried again then
        self._told: dict[str, float] = {}
        self._was: dict[int, tuple] = {}                           # what this call touched: (it, as it was, was it there)
        self._round = 1                                            # of due()
        self._events = 0
        self._reindex()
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

    def _reindex(self) -> None:
        """The records by what is asked of them: all of it from _ids and _recs."""
        self._at: dict[str, list[tuple[float, str]]] = {}          # key -> [(start, applied id)], sorted
        self._longest: dict[str, float] = {}
        self._kept: dict[str, list[_Event]] = {}                   # unit -> what waits here, by start
        self._urgent: dict[str, int] = {}                          # unit -> how many of them are pages, buttons, maydays
        self._given: dict[tuple, _Event] = {}
        self._texts: dict[tuple, _Event] = {}                      # settled, with words still to apply
        self._let_go: dict[tuple, _Event] = {}
        self._sound: dict[tuple, _Event] = {}                      # those with their audio
        self._n = self._bytes = 0
        for r in self._recs.values():
            r.of = {}
            self._place(r)
        for ev in list(self._ids.values()):
            self._index(ev)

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
        for kind, rid, doc in rows:
            try:
                d = json.loads(doc)
                if kind == "applied":
                    x, evs = _Applied.load(rid, d), []
                    for station, k, cid, state, pressed, span, words, data, at, came in d["of"]:
                        evs.append(ev := self._event(station, k, data or {"id": cid}, at, came, None, x.unit))
                        ev.state, ev.to, ev.pressed, ev.span, ev.held = state, rid, pressed, span, True
                        ev.words = [[*w, 0] for w in words]
                    self._recs[rid] = x
                else:
                    evs = [x := self._event(d["station"], d["kind"], d["data"], d["at"], d["came"], None, d["unit"])]
                    x.state, x.held, x.urgent, x.apart = WAITS, True, d["urgent"] is True, str(d["apart"])
                    x.words = [[*w, 0] for w in d["words"]]
                    if d["gives"]:                              # (the app may have it already: now, under the same id)
                        x.state, x.gives, x.to, x.out = GIVEN, d["gives"], d["gives"][1], self.clock()
                x.row = hash(doc)
                self._ids.update((ev.key, ev) for ev in evs)
            except Exception as e:  # noqa: BLE001 - one row: the others count
                self.log(f"choice: a kept row not read: {type(e).__name__}")
        self._reindex()
        for r in self._recs.values():
            for ev in r.of.values():
                self._sends.setdefault((r.unit, ev.station), set()).add(r.copy.key)
            if (s := r.slots.get("body")):
                self._prove(r.unit, s, r.copy.end)
        self._loaded = True

    def _touch(self, x: _Event | _Applied) -> None:
        """Before a record is changed: as it was is kept until the call is through, and its row is written then (a settled
        one's is its applied one's)."""
        if id(x) not in self._was:
            there = self._ids.get(x.key) is x if isinstance(x, _Event) else self._recs.get(x.id) is x
            self._was[id(x)] = x, {k: copy.deepcopy(v) if k == "words" else copy.copy(v) if isinstance(v, (list, dict, set)) else v
                                   for k in x.__slots__ for v in (getattr(x, k),)}, there
        self._rows[x.name] = x
        if isinstance(x, _Event) and x.state in SETTLED and x.to in self._recs:
            self._touch(self._recs[x.to])

    def _undo(self) -> None:
        """A call that may not write was never made."""
        for x, was, _there in self._was.values():               # (first all out, then in again what was there)
            box, k = (self._ids, x.key) if isinstance(x, _Event) else (self._recs, x.id)
            if box.get(k) is x:
                del box[k]
            for name, v in was.items():
                setattr(x, name, v)
        for x, _was, there in self._was.values():
            if there:
                box, k = (self._ids, x.key) if isinstance(x, _Event) else (self._recs, x.id)
                box[k] = x
        self._reindex()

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

    def _save(self, rows: dict) -> bool:
        """Writes these records' rows. What can't be written now must not stop the event it is for: it is late (a lost lease
        does: FencedWrite)."""
        todo, new = [], []
        for name, x in rows.items():
            text = None if (d := x.doc()) is None else json.dumps(d, separators=(",", ":"))
            row = 0 if text is None else hash(text)
            if row != x.row:
                new.append((x, row))
                todo.append((f"DELETE FROM {TABLE} WHERE kind = ? AND id = ?", name) if text is None else
                            (f"INSERT INTO {TABLE} (kind, id, at, doc) VALUES (?, ?, ?, ?) ON CONFLICT(kind, id) DO UPDATE SET "
                             "at = excluded.at, doc = excluded.doc", (*name, x.start, text)))
        try:
            if todo:
                self._write(*todo)
            for x, row in new:
                x.row = row
        except sqlite3.OperationalError as e:
            self._late.update((x.name, x) for x, _row in new)
            self._say("late", f"not written down yet: {type(e).__name__}: {len(self._late)} rows wait")
            return False
        except (sqlite3.Error, ValueError) as e:                # (one of them never will be: it mustn't hold up the others)
            if len(rows) > 1:
                return all([self._save({name: x}) for name, x in rows.items()])
            self._say("bad", f"a row not written down: {type(e).__name__}")
        for name in rows:
            self._late.pop(name, None)
        return True

    def _catch_up(self, now: float) -> None:
        """What couldn't be written, a piece of it."""
        if self._late and not 0 <= self._late_at - now <= FULL_S \
                and not self._save(dict(itertools.islice(self._late.items(), LATE_N))):
            self._late_at = now + FULL_S

    def _say(self, what: str, text: str) -> None:
        if not 0 <= (now := self.clock()) - self._told.get(what, -SAY_S) < SAY_S:
            self._told[what] = now
            self.log(f"choice: {text}")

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
            try:
                self._catch_up(now)
            except FencedWrite:
                pass
            if not self._units:
                return []
            moves = []
            for unit in list(self._units):
                try:
                    if (m := self._step_unit(unit, now)):
                        moves.append(m)
                except Exception as e:  # noqa: BLE001 - one unit (or a hub that lost the lease): the others go on
                    self._say(unit, f"{unit}: not decided: {type(e).__name__}")
            try:
                self._tend(now)
            except FencedWrite:
                pass
            except Exception as e:  # noqa: BLE001 - the next hour
                self._say("old", f"old rows not removed: {type(e).__name__}")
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

    @_whole
    def _tend(self, now: float) -> None:
        """What is old goes, every hour."""
        if now - self._pruned < 3600:
            return
        self._pruned = now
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
        for r in [r for r in self._recs.values() if r.copy.end < now - (URGENT_S if r.urgent else APPLIED_S)]:
            for ev in list(r.of.values()):
                self._remove(ev)
            self._touch(r)
            self._at[r.copy.key].remove((r.copy.start, r.id))
            del self._recs[r.id]
            r.gone = True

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
                                  or self._open(station, data.get("id")) is not None):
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
            if (was := self._ids.get(ev.key)) is not None and was.state in (WAITS, GIVEN) and was.kind == kind:
                # (sent again while the first waits or is out: it is that one)
                ev.words, ev.held, ev.gives, ev.to, ev.apart = list(was.words), was.held, was.gives, was.to, was.apart
                ev.out = was.out
                ev.urgent = was.urgent or ev.urgent
            d = self._judge(ev, now)
            if d is None:
                self._set(ev, WAITS)
                self._bound()
                return Decision(KEEP, station, kind, data, None, unit=unit, why="the carrier's is waited for" if ev.urgent
                                else "in case the carrier is down", _ev=ev)
            if d.act == APPLY and d._ev is ev:
                self._give(d, now)
            return d

    def _give(self, d: Decision, now: float) -> None:
        """An event goes out to be applied: until done() what follows it, and another's copy of it, waits for that."""
        ev = d._ev
        if not ev.held and (not ev.cid or ev.copy is None or (x := self._ids.get(ev.key)) is not None and x.state in SETTLED):
            return                                              # (sent again after it was applied, or by nothing to call it)
        self._touch(ev)
        ev.gives = [d.kind, d.data.get("id") or "", d.maybe, d._again.id if d._again is not None else ""]
        ev.to, ev.out, ev.round = ev.gives[1], ev.out or now, self._round     # (out: since it was given first)
        self._set(ev, GIVEN)

    def _taken(self, ev: _Event, rid: str, slot: str) -> _Event | None:
        """Another's that is given as this applied one's body, or alarm."""
        return next((x for x in self._given.values() if x.to == rid and x.key != ev.key
                     and (x.gives[0] == "alarm") is (slot == "alarm")), None) if rid else None

    def _went(self, station: str, cid) -> _Applied | None:
        """What a station's own id was applied under, or joined: its body, else its alarm."""
        for slot in ("body", "alarm"):
            if cid and isinstance(cid, str) and (ev := self._ids.get((station, slot, cid))) is not None and ev.state in SETTLED:
                return self._recs[ev.to]
        return None

    def _open(self, station: str, cid) -> _Event | None:
        """The record of a station's own id that isn't settled."""
        for slot in ("body", "alarm"):
            if cid and isinstance(cid, str) and (ev := self._ids.get((station, slot, cid))) is not None and ev.state in (WAITS, GIVEN):
                return ev
        return None

    def _plain(self, station: str, kind: str, data: dict, audio: bytes | None, unit: str = "") -> Decision:
        mine = station == self.primary()
        return Decision(APPLY if mine else DROP, station, kind, data, audio, unit=unit, why="" if mine else "the primary's")

    def _event(self, station: str, kind: str, data: dict, at: float | None, now: float, audio: bytes | None,
               unit: str) -> _Event:
        ev = _Event()
        ev.station, ev.kind, ev.data, ev.audio, ev.at, ev.unit, ev.came = station, kind, data, audio, at, unit, now
        ev.cid = data["id"] if isinstance(data.get("id"), str) else ""
        ev.start = ev.end = at if at is not None else now
        ev.copy, ev.button, ev.span, ev.words, ev.gives = None, None, None, [], None
        ev.tries, ev.round, ev.row, ev.out, ev.held, ev.pressed = 0, 0, 0, 0.0, False, False
        ev.state = ev.to = ev.apart = ""                        # (apart: the applied one it joined, and shouldn't have)
        ev.n = self._events = self._events + 1
        page = kind in ("page", "page_text")
        if at is not None and kind not in MARKS:
            try:
                skew = at - float(data["start"])
                c = ev.copy = copies._read(station, "page" if page else "traffic", data, None, skew, now)
                c.err = float(self.clock_err(station)) if self.clock_err is not None else 0.0
                ev.end, ev.span = c.end, [c.start, c.end]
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
        if ev.gives:                            # given before, and nobody said how it went: the same again, the app may have it
            kind, to, maybe, other = ev.gives
            if ("alarm" if kind == "alarm" else "body") not in getattr(rec := self._recs.get(to), "slots", ()):
                d = self._apply(ev, rec, now, self._carried(u, ev.start) != ev.station, maybe, kind, self._recs.get(other))
                d.data = {**d.data, "id": to}
                return d
        if ev.apart and (rec := self._recs.get(ev.apart)) is not None:
            again = rec if ev.button is not None and ev.button.ids <= (rec.button or rec.copy).ids else None
            return self._apply(ev, None, now, filled=self._carried(u, ev.start) != ev.station, maybe=rec.id, again=again)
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
        mine = was == ev.station or self._hole(u, ev)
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
        kind = ev.kind
        if rec is not None and ev.slot in rec.slots:            # ... and a transmission is a repeat
            pressed = ev.kind == "traffic" and ev.button is not None and not any(
                x is not None and x.pressed and x.state in SETTLED for cid in (ev.cid, ev.data.get("alarm_key"))
                for x in (self._ids.get((ev.station, slot, cid)) for slot in ("alarm", "body")))
            cry = next((c for k, x in ((ev.kind, ev.data), *(w[:2] for w in ev.words)) if (c := self._cry(k, x))), "") if ev.kind == "traffic" else ""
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
                return self._join(ev, rec, now)
        slot = "alarm" if kind == "alarm" else "body"
        if rec is not None and slot not in rec.slots and (x := self._taken(ev, rec.id, slot)) is not None:
            if now - x.out < DONE_S:
                return None                                     # (one is being applied there: done() first)
            rec, maybe, again, kind = None, rec.id, None, ev.kind       # (the app may have it: this one by itself)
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
    def _hole(u: dict, ev: _Event) -> bool:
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
            if not self._hole(u, ev):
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
        elif rec is None and (self._taken(ev, ev.cid, ev.slot) or ev.slot == "body" and "body" in getattr(
                self._recs.get(ev.cid), "slots", ())):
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
        x = self._ids.get(ev.key)
        if ev.cid and (x is None or x.state not in SETTLED):
            self._set(ev, LET_GO)
            if len(self._let_go) > 2000:
                self._remove(next(iter(self._let_go.values())))
        elif x is ev:
            self._remove(ev)
        return Decision(DROP, ev.station, ev.kind, ev.data, None, unit=ev.unit, why=why, _ev=ev)

    def _join(self, ev: _Event, rec: _Applied, now: float) -> Decision:
        """Its copy of what is applied. Its own words may be wanted there: then they go first."""
        d = Decision(JOIN, ev.station, ev.kind, ev.data, ev.audio, rec.id, ev.unit, "applied already", heard=ev.start,
                     better=self._is_better(ev, rec), cid=ev.cid, _ev=ev, _rec=rec)
        if not ev.cid:
            if ev.held:
                self._remove(ev)
            return d
        self._touch(ev)
        ev.pressed = ev.pressed or ev.slot == "alarm"
        self._set(ev, JOINED, rec)
        self._bound()
        if ev.slot == "body" and _words(ev.kind, ev.data)[0] and (ev.copy.page or self._cries(ev.kind, ev.data)):
            what = ["page_text" if ev.copy.page else "retext", ev.data]
            self._follow(ev, *what, first=True)
            return self._word(ev, next(w for w in ev.words if w[:2] == what), now) or d
        return d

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
            n = 2 if ev.cid and ev.kind != "alarm" and ev.cid in (r.id, *(i for _s, i in r.also())) else self._alike(have, ev)
            # (a second event of one station's for it: only another part of it)
            if n == 2 or n and (_over(have, ev.copy) >= 0.5 or all(s != ev.station for s, _i in r.also())):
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

    def _after(self, station: str, kind: str, data: dict, audio: bytes | None, now: float, last: bool = False) -> Decision:
        """last: it has waited for the applied one's own text as long as it may."""
        cid = data.get("id")
        ev = self._ids.get((station, "body", cid)) if isinstance(cid, str) and cid else None
        rec = self._went(station, cid)
        if (x := self._open(station, cid)) is not None and (x is ev or rec is None and ev is None):   # (or its alarm's)
            return self._follow(x, kind, data)
        if rec is None:
            if ev is not None:                                  # let go as ordinary traffic: with a mayday it isn't
                if ev.kind == "traffic" and ev.copy is not None and self._cries(kind, data):
                    self._touch(ev)
                    ev.tries = ev.round = 0
                    self._set(ev, WAITS)
                    return self._follow(ev, kind, data)
                return Decision(DROP, station, kind, data, why="its transmission isn't the hub's")
            # its clip isn't known here: from before the unit was set, or days old (a person's re-run). An id the hub
            # doesn't know changes nothing there, but a fill would be stored and waited for
            took = station == self.primary() or not data.get("fill") and any(
                m["station"] == station for u in self._units.values() for m in u["line"])
            return Decision(APPLY if took else DROP, station, kind, data, audio, why="" if took else "its clip isn't here")
        if rec.calls and rec.mayday and rec.mayday[2:4] == [station, cid]:
            self._touch(rec)                                    # (given before, and nobody said how it went)
            rec.mayday, rec.calls = rec.calls[0], None
        d = Decision(APPLY, station, kind, data if rec.id == cid else {**data, "id": rec.id}, audio, rec.id, rec.unit,
                     cid=str(cid), _rec=rec)
        mine = rec.slots.get("body", station) == station
        words, over = _words(kind, data)
        cries = not rec.copy.page and self._cries(kind, data)
        if cries:                                               # (the same words are out under the transmission beside it?)
            d.maybe = next((r.id for r in self._near(rec.copy, "") if r is not rec and r.mayday
                            and min(r.copy.end, rec.copy.end) - max(r.copy.start, rec.copy.start) > -BEFORE_S), "")
        joined = ev is not None and ev.state == JOINED
        if cries and not mine and joined and self._another(ev.copy.ids, self._cry(kind, data), ev.copy.dur, self._had(rec)):
            return self._part(ev, rec, kind, data)
        x, y = span = ev.span if ev is not None and ev.state in SETTLED and ev.span else [rec.copy.start, rec.copy.end]
        if cries and mine and rec.mayday and rec.mayday[2] != station and self._another(
                rec.mayday[0], rec.mayday[1], rec.mayday[4], [rec.who, self._cry(kind, data), "", "", y - x]) and (
                other := self._ids.get((rec.mayday[2], "body", rec.mayday[3]))) is not None and other.state == JOINED:
            self._part(other, rec, "retext", {"id": other.cid, "text": rec.mayday[1], "status": "done", "fill": True})
        if cries and not mine and not rec.mayday:
            if kind != "alt_text":                              # (`fill`: the alarms read it, whatever the row says)
                d.kind, d.data = "retext", {**{k: data[k] for k in (
                    "text", "raw", "status", "model", "confidence", "vocab_v", "late") if k in data}, "id": rec.id, "fill": True}
            d.why = "an alarm word, not in the applied copy"
            return self._called(d, rec, self._cry(kind, data), ev if joined else None, span)
        if kind in TEXTS and rec.copy.page and over:
            new = _beside(span, rec.read) > PART_S              # (it has a part that gave the page no words yet)
            d.more = new and _beside([min(x for x, _y in rec.read), max(y for _x, y in rec.read)], [span]) > PART_S \
                if rec.read else False
            if mine and (not rec.read or words and (new or all(_beside(x, [span]) <= PART_S for x in rec.read))):
                return d
            if not mine and words and (rec.waits or not rec.read or new):
                if not d.more and joined and ev.audio and not rec.waits:
                    d.audio, d.better = ev.audio, True
                return d
        elif mine:
            return self._called(d, rec, self._cry(kind, data), None, span) if cries else d
        d.why = f"{rec.slots['body']}'s copy is the applied one"
        if kind in TEXTS and rec.waits and over and not mine:   # no words yet: the first there are, in a while
            if last:
                return d
            if ev is not None:
                self._follow(ev, kind, data, now + TEXT_WAIT_S)
            return Decision(KEEP, station, kind, data, None, rec.id, rec.unit, "its own text is waited for")
        d.act, d.data = JOIN, data
        return d

    def _called(self, d: Decision, rec: _Applied, cry: str, ev: _Event | None, span: list[float]) -> Decision:
        """A mayday is given to an applied one: what comes before done() is compared with it already."""
        self._touch(rec)
        d._had = [rec.mayday]
        rec.calls = rec.calls or d._had
        rec.mayday = [sorted(ev.copy.ids if ev is not None else rec.who), cry, d.station, d.cid, span[1] - span[0]]
        return d

    def _part(self, ev: _Event, rec: _Applied, kind: str, data: dict) -> Decision:
        """A copy that joined holds another's mayday: due() gives it as a transmission of its own."""
        self._touch(ev)
        ev.apart, ev.tries, ev.round, ev.gives, ev.urgent = rec.id, 0, 0, None, True
        self._set(ev, WAITS)
        return self._follow(ev, kind, data)

    def _follow(self, ev: _Event, kind: str, data: dict, at: float = 0.0, first: bool = False) -> Decision:
        """What goes where its transmission goes (sent again: once). at: not before."""
        self._touch(ev)
        had = next((i for i, w in enumerate(ev.words) if w[:2] == [kind, data]), None)
        if had is not None and (at or first or had == len(ev.words) - 1):
            ev.words[had][2], ev.words[had][4] = at, 0
        else:
            ev.words = [w for w in ev.words if w[:2] != [kind, data]]
            ev.words.insert(0 if first else len(ev.words), [kind, data, at, 0, 0])
        if not ev.urgent and ev.kind == "traffic" and ev.state not in SETTLED and self._cries(kind, data):
            self._index(ev, out=True)
            ev.urgent, ev.deadline = True, ev.came              # an emergency now: the carrier has had its time
            self._index(ev)
        if ev.state in SETTLED:
            self._texts[ev.key] = ev
        return Decision(KEEP, ev.station, kind, data, None, unit=ev.unit, why="goes where its transmission goes")

    def _said(self, ev: _Event, w: list) -> None:
        """A word of a settled one is done with."""
        self._touch(ev)
        ev.words = [x for x in ev.words if x[:2] != w[:2]]
        if not ev.words:
            self._texts.pop(ev.key, None)

    def _word(self, ev: _Event, w: list, now: float) -> Decision | None:
        """A settled one's word, if it is to be applied now."""
        rec, (kind, data, at, tries, given) = self._recs[ev.to], w
        if given == self._round or now < at and (tries or rec.waits and self._state.get(
                (rec.unit, rec.slots.get("body")), (None,))[0] is not False):
            return None
        d = self._after(ev.station, kind, data, ev.audio if data == ev.data else None, now, last=at > 0)
        if d.act != APPLY:
            if d.act != KEEP:
                self._said(ev, w)
            return None
        self._touch(ev)
        w[4], d._word = self._round, (ev.key, w)
        if (tries or not at) and not rec.copy.page and now - rec.copy.end > LATE_S:
            d.late, d.data = True, {**d.data, "late": True}
        return d

    # -- what waits ------------------------------------------------------------------------------------------------------

    def _set(self, ev: _Event, state: str, rec: _Applied | None = None) -> None:
        """A record is in this state now: under `rec` when it is settled. In place of the one there was by its id."""
        if (old := self._ids.get(ev.key)) is not None and old is not ev:
            self._touch(ev)
            if old.kind == ev.kind:
                ev.words = [*(w for w in old.words if w[:2] not in [x[:2] for x in ev.words]), *ev.words]
                ev.row = old.row
            self._remove(old)
        self._touch(ev)
        self._index(ev, out=True)
        ev.state, ev.held = state, ev.held or state == WAITS
        if state != GIVEN:
            ev.gives, ev.to = None, rec.id if rec is not None else ""
        if state in (APPLIED, LET_GO):
            ev.audio = None
        if state == APPLIED:
            ev.data = {}                                        # (nobody asks any more)
        self._ids[ev.key] = ev
        self._index(ev)
        self._touch(ev)                                         # (and what it is settled under now)

    def _remove(self, ev: _Event) -> None:
        self._touch(ev)
        self._index(ev, out=True)
        if self._ids.get(ev.key) is ev:
            del self._ids[ev.key]
        ev.state = ""

    def _index(self, ev: _Event, out: bool = False) -> None:
        """Into the lists its state says, or out of them."""
        if self._ids.get(ev.key) is not ev:
            return
        boxes = []
        if ev.state in (WAITS, GIVEN) and ev.held:
            rows = self._kept.setdefault(ev.unit, [])
            rows.remove(ev) if out else bisect.insort(rows, ev, key=lambda e: (e.start, e.came))
            self._n += -1 if out else 1
            if not rows:
                del self._kept[ev.unit]
            if ev.urgent and (n := self._urgent.pop(ev.unit, 0) + (-1 if out else 1)):
                self._urgent[ev.unit] = n
        elif ev.state in SETTLED:
            boxes = [self._recs[ev.to].of] + [self._texts] * bool(ev.words)
        elif ev.state == LET_GO:
            boxes = [self._let_go]
        if ev.state == GIVEN:
            boxes.append(self._given)
        if ev.audio:
            boxes.append(self._sound)
            self._bytes += -len(ev.audio) if out else len(ev.audio)
        for box in boxes:
            if out:
                del box[ev.key]
            else:
                box[ev.key] = ev

    def _bound(self) -> None:
        if self._n <= KEEP_N and self._bytes <= KEEP_BYTES:
            return
        for e in sorted({**self._sound, **{e.key: e for rows in self._kept.values() for e in rows}}.values(),
                        key=lambda e: (e.urgent, e.came)):
            if self._bytes > KEEP_BYTES and e.audio:
                self._touch(e)
                del self._sound[e.key]
                self._bytes -= len(e.audio)
                e.audio = None
            if self._n > KEEP_N and not e.urgent and e.state in (WAITS, GIVEN) and e.held:
                self._drop(e, "")
                self.dropped += 1
            if self._n <= KEEP_N and self._bytes <= KEEP_BYTES:
                return

    def due(self, now: float | None = None) -> Iterator[Decision]:
        """What was kept and is to be applied (or joined) now, in order; done() after each, before the next is asked for."""
        now = self.clock() if now is None else now
        with self._lock:
            self._load()
            self._round += 1
            most = 100 + 4 * sum(1 + len(ev.words) for rows in (self._texts.values(), *self._kept.values()) for ev in rows)
        for _ in range(most):                                   # (each comes once; the rest, if ever, with the next due())
            if (d := self._next(now)) is None:
                return
            yield d

    @_whole
    def _next(self, now: float) -> Decision | None:
        for ev in [x for x in self._given.values() if not x.held and now - x.out >= DONE_S]:
            self._touch(ev)                                     # (done() doesn't come: kept here now, as by a new hub)
            self._index(ev, out=True)
            ev.held = True
            self._index(ev)
        for ev in list(self._texts.values()):
            for w in list(ev.words):
                if ev.state in SETTLED and (d := self._word(ev, w, now)) is not None:
                    return d
        for unit in [*self._urgent, *(x for x in self._kept if x not in self._urgent)]:     # (what wakes people first)
            for ev in sorted(self._kept[unit], key=lambda e: e.state != GIVEN):
                if ev.round == self._round:
                    continue
                d = self._judge(ev, now) if unit in self._units else \
                    self._apply(ev, None, now, filled=True, maybe="?") if ev.urgent else self._drop(ev, "not chosen any more")
                if d is None:
                    if ev.state == GIVEN and not ev.tries:      # (given, and nobody said how it went; no more)
                        self._set(ev, WAITS)
                    quiet = unit.startswith("p25:") and self._proof.get(
                        (unit, self._carried(self._units[unit], None)), 0.0) < ev.start      # (it may turn out dead)
                    if now - ev.came > (QUIET_S if quiet else KEEP_S) and not ev.urgent:
                        self._drop(ev, "")
                elif d.act != DROP:
                    if d.act == APPLY and d._ev is ev:
                        self._give(d, now)
                    return d
        return None

    @_whole
    def done(self, d: Decision, ok: bool = True, now: float | None = None) -> None:
        """After an APPLY: it went through (ok), or the hub couldn't apply it: then it isn't applied, and another station's
        copy still can be. After a JOIN whose better copy the hub took."""
        now = self.clock() if now is None else now
        ev, rec = d._ev, d._rec
        if d.act not in (APPLY, JOIN):
            return
        self._load()
        if ev is None:                                          # (a text; or a unit nobody set)
            key, w = d._word or (None, None)
            w = (of := self._ids.get(key)) and next((x for x in of.words if x[:2] == w[:2]), None)
            if ok:
                self._read(d, rec)
            elif d._had is not None:
                self._touch(rec)
                rec.mayday, rec.calls = d._had[0], None         # (it comes again)
            if w and not ok:                                    # (from due(): nobody sends it again)
                self._touch(of)
                w = next(x for x in of.words if x[:2] == w[:2])
                w[2], w[3] = now + min(RETRY_MAX_S, RETRY_S * 2 ** min(w[3], 9)), w[3] + 1
                wakes = rec.copy.page or rec.urgent or self._cries(d.kind, d.data)
                if now - rec.copy.end >= URGENT_S if wakes else w[3] >= TRIES:
                    self.log(f"choice: {d.unit}: a {d.kind} could not be applied")
                    ok = True
            if w and ok:
                self._said(of, w)
            return
        there = self._ids.get(ev.key) is ev
        if d.act == JOIN:
            if ok and d.better and ev.state == JOINED and rec.id in self._recs:
                new = copy.copy(ev.copy)
                if new.dur < rec.copy.dur:                      # (what was applied stays as long as it was)
                    new.start, new.end, new.tones = rec.copy.start, rec.copy.end, rec.copy.tones
                self._recopy(rec, new)
                rec.audio = True
        elif ok and ev.copy is not None:
            self._applied(d, ev, rec)
        elif ok and there and ev.state == GIVEN:
            self._remove(ev)
        elif not ok and there and ev.state == GIVEN:
            self._touch(ev)
            ev.tries, ev.out = ev.tries + 1, 0.0
            if not ev.held and not ev.words:                    # (the station sends it again, as ever)
                self._remove(ev)
            elif ev.held and (now - ev.came >= URGENT_S if ev.urgent else ev.tries >= TRIES):
                self.log(f"choice: {ev.unit}: a kept {ev.kind} could not be applied")
                self._remove(ev)
            else:                                               # (what followed it is acked: it waits for it)
                if ev.held:
                    ev.deadline = now + min(RETRY_MAX_S, RETRY_S * 2 ** min(ev.tries - 1, 9))
                self._set(ev, WAITS)

    def _read(self, d: Decision, rec: _Applied | None) -> None:
        """An applied one has its words now (or none came of it)."""
        words, over = _words(d.kind, d.data)
        if rec is None or not over or d.kind not in TEXTS and d.kind != "alt_text" or d.act != APPLY:
            return
        self._touch(rec)
        if d.kind in TEXTS:
            rec.waits = False
            if words:
                ev = self._ids.get((d.station, "body", d.cid))
                rec.read = [*(rec.read if d.more else ()), (ev.span if ev is not None and ev.state in SETTLED else None)
                            or [rec.copy.start, rec.copy.end]]
        if d._had is not None:
            rec.urgent, rec.calls = True, None
        rec.audio = rec.audio or bool(d.better)

    def _applied(self, d: Decision, ev: _Event, rec: _Applied | None) -> None:
        rid = d.data.get("id") or ""
        rec = self._recs.get(rec.id if rec is not None else rid)        # (done() of its alarm, say, came after this one's)
        if rec is None:
            rec = _Applied()
            rec.id, rec.unit, rec.copy, rec.slots, rec.of, rec.start = rid, ev.unit, ev.copy, {}, {}, ev.copy.start
            rec.waits = rec.audio = rec.urgent = rec.gone = False
            rec.button, rec.came, rec.read, rec.mayday, rec.calls, rec.who, rec.row = None, "", [], None, None, set(), 0
            self._touch(rec)
            self._recs[rid] = rec
            self._place(rec)
        self._touch(rec)
        self._touch(ev)
        slot = "alarm" if d.kind == "alarm" else "body"
        if slot == "body" and "body" not in rec.slots:
            x = ev.data
            rec.waits = x.get("transcript_pending") == "station" or (
                ev.kind == "page" and x.get("status") == "pending" and x.get("stt") not in ("aws", "pool"))
            rec.came = ev.cid
            words, over = _words(ev.kind, x)
            rec.read = [ev.span] if words and over else []
            rec.who = set(ev.copy.ids)
            if not ev.copy.page and (cry := self._cry(ev.kind, x)):
                rec.mayday = [sorted(rec.who), cry, ev.station, ev.cid, ev.copy.dur]
            self._recopy(rec, ev.copy)                          # (an alarm until now: a moment only)
        rec.slots.setdefault(slot, ev.station)
        if slot == "alarm":
            rec.button, ev.pressed = rec.button or ev.button, True
        if ev.data.get("emergency") is True:                    # (also when it was alarmed elsewhere: once is enough)
            rec.slots.setdefault("alarm", ev.station)
            if rec.button is None:
                rec.button = d._again.button or d._again.copy if d._again is not None else ev.button
        rec.urgent, rec.audio = rec.urgent or ev.urgent, rec.audio or bool(ev.audio)
        if ev.cid:                                              # (given as an alarm: its body is the applied one's)
            self._set(ev, APPLIED if slot == ev.slot else JOINED, rec)
        elif ev.held:
            self._remove(ev)

    def _recopy(self, r: _Applied, c: _Copy) -> None:
        self._touch(r)
        self._at[r.copy.key].remove((r.copy.start, r.id))
        r.copy, r.start = c, c.start
        self._place(r)

    def _place(self, r: _Applied) -> None:
        bisect.insort(self._at.setdefault(r.copy.key, []), (r.copy.start, r.id))
        self._longest[r.copy.key] = max(r.copy.dur, self._longest.get(r.copy.key, 0.0))


def _over(a: _Copy, b: _Copy) -> float:
    return (min(a.end, b.end) - max(a.start, b.start)) / min(a.dur, b.dur)


def _beside(span: list[float], had: list[list[float]]) -> float:
    """How much of a span lies in none of the others, s."""
    parts = [(max(span[0], a), min(span[1], b)) for a, b in had if a < span[1] and b > span[0]]
    return span[1] - span[0] - (_length(_union(parts)) if parts else 0.0)


def _as_long(a: _Copy, b: _Copy) -> bool:
    """b is all of what the alarm a was raised on, as far as that says (at a key-up it has no length yet)."""
    return a.dur < 1.5 or abs(a.dur - b.dur) <= max(1.0, 0.1 * max(a.dur, b.dur))
