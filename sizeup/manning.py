"""Which rigs are manned (#1441, docs/mobile-api.md section 10.6), behind the `manning` feature. It only informs:
nothing that recommends, dispatches, alarms, automates or writes a status reads it.

    manning(units, people, duty, area, answers, now)   the whole decision, for every rig at once; pure
    Manning                                             gathers what that reads, keeps the result, says when it changed

The unit a person counts for comes from profiles.primary_units() (`counted`)."""
from __future__ import annotations

import json
import math
import threading

from sizeup import responders as R
from sizeup.cad import driverlists, profiles
from sizeup.cad import rigs as rig
from sizeup.cad.fulldept import UNMANNED
from sizeup.fence import FencedWrite

WORK_EVERY_S = 1.0           # worked out at once on a change, then at most this often
SEND_EVERY_S = 10.0          # a change is told at once; what follows within this of a sent one goes as one, at its end
FAIL_S = 30.0                # looks failing this long: nothing is served any more, rather than what was true once
AREA_RETRY_S = 10.0          # the area couldn't be read: the rest is worked out without it, and it is tried again
# "Not in the rig", by whoever said it: ours, written by not_in() alone
NOT_IN = ("CREATE TABLE IF NOT EXISTS responder_not_in (person TEXT NOT NULL, unit TEXT NOT NULL, at REAL NOT NULL, "
          "PRIMARY KEY (person, unit))")
# Who was in a rig on a call, as Follow's mark had it: the mark is gone once the trip is over
RODE = ("CREATE TABLE IF NOT EXISTS manning_rode (person TEXT NOT NULL, unit TEXT NOT NULL, call INTEGER NOT NULL, "
        "at REAL NOT NULL, PRIMARY KEY (person, unit, call))")
# A rig found back by a phone at its firehouse: kept, as that person may leave again
BACK = ("CREATE TABLE IF NOT EXISTS manning_back (unit INTEGER NOT NULL, cleared_at REAL NOT NULL, at REAL NOT NULL, "
        "PRIMARY KEY (unit, cleared_at))")
# Statuses of a rig that has gone which stamp no time: staging, out at, cancelled en route
WENT_TOO = ("ST", "OA", "CE")


def _qualified(p: dict, code: str) -> bool:
    """Does a driving qualification, with no list, make them this rig's driver? can: None, any rig."""
    return p["qualified"] and (p.get("can") is None or code in p["can"])


def manning(units: list[dict], people: dict, duty: dict, area: set, answers: dict, now: float) -> dict[str, dict]:
    """unit code -> {state, by?, coming?, area?, crew?, crew_coming?}, people by their ids; a unit nothing is known of
    is left out.

    units    [{name, car, house, left, oos}]: the department's apparatus and tied chiefs' cars. house: its own
             firehouse's id or None. left: it is out, or returning. oos: out of service (an unmanned one is not: the
             people on duty for it are who would man it).
    people   id -> {counts: unit code | None, drives: set of codes, qualified: a driving qualification and no driver
             list, home: their company's home firehouse id | None, tie: the unit their phone is tied to | None,
             not_in: units they have said they aren't in, since their last answer or duty change}
    duty     id -> the firehouse they are on duty at (None: none), on duty only
    area     ids in the area
    answers  id -> their latest unexpired answer other than "not coming" on an open call: {status, to, place, rig: unit code | None, at, eta_at,
             seen: their phone was seen at the firehouse}; a rig they are in: {in_rig: unit code} (with or without one)
    now      unused by the rules themselves (nothing turns by time); kept so that the caller's clock is the one"""
    by_name = {u["name"]: u for u in units}
    ridden = {a["in_rig"] for a in answers.values() if a.get("in_rig")}
    manned: dict[str, set] = {}
    coming: dict[str, dict] = {}
    could: dict[str, set] = {}
    near: dict[str, set] = {}
    crew_coming: dict[str, set] = {}
    home_car: set = set()                                # chiefs' cars whose own chief is in the area: manned, no name
    gone: set = set()                                    # on a call, or left: they man nothing and are nobody's crew
    on_way: set = set()                                  # counted in coming or crew_coming: not as crew too
    at: dict = {}                                        # id -> the firehouse they are at, for crew

    for pid, p in people.items():
        ans = answers.get(pid) or {}
        live = ans if ans.get("status") in ("responding", "arrived") else {}
        # (arrived, and neither at a firehouse they named nor "to the station": they may be at the scene, so they count
        # for nothing until they say more)
        if ans.get("in_rig") or live.get("to") == "scene" \
                or (live.get("status") == "arrived" and live.get("to") != "station" and not live.get("place")):
            gone.add(pid)
            continue
        counts = by_name.get(p["counts"])
        pick = by_name.get(live.get("rig")) if live.get("to") == "station" else None
        on = pid in duty
        place = live.get("place")
        no = p.get("not_in") or set()
        if pick is not None and pick["name"] in no:
            pick = None
        if live.get("to") == "station" and place and (live.get("status") == "arrived" or live.get("seen")):
            at[pid] = place                              # they are there, whatever their duty says and whatever they drive

        def there(u: dict) -> bool:
            home = p["home"] if u["name"] == p["counts"] else None    # their company's home: for their own unit only
            houses = {place} if place else {u["house"], home} - {None}
            return live.get("status") == "arrived" or bool(live.get("seen")) or (on and duty[pid] in houses)

        if pick is not None:                             # a pick wins, and they count for nothing else
            if pick["car"] and pick["name"] == p["counts"] and pid in area:
                home_car.add(pick["name"])                # (their own, and they are near: manned before they are there)
            if pick["left"]:
                gone.add(pid)
                continue
            code = pick["name"]
            if code in p["drives"] or _qualified(p, code):
                if there(pick):
                    manned.setdefault(code, set()).add(pid)
                    at[pid] = place or duty.get(pid) or pick["house"]          # where they said, before where on duty
                else:
                    coming.setdefault(code, {})[pid] = {"person": pid, "at": live["at"],
                                                        **({"eta_at": live["eta_at"]} if live.get("eta_at") else {})}
                    on_way.add(pid)
            elif not there(pick):
                crew_coming.setdefault(code, set()).add(pid)
                on_way.add(pid)
            continue

        tie = by_name.get(p.get("tie"))
        if any(u is not None and u["left"] for u in (counts, tie)):   # their rig has left: taken to be with it
            gone.add(pid)
            continue
        drives = set(p["drives"]) | ({p["counts"]} if p["counts"] and _qualified(p, p["counts"]) else set())
        listed, drives = drives, drives - no            # (`counts` stays: no other rig becomes theirs by it)
        in_area = not on and pid in area and pid not in at
        # (their own car, on duty or not, wherever in the area they are: an answer for another rig never gets here)
        if pid in area and counts is not None and counts["car"] and counts["name"] not in no:
            home_car.add(counts["name"])

        # an answer to a firehouse with no rig picked: the unit they count for, if it is kept there, and only that
        if live.get("to") == "station" and place and counts is not None and counts["name"] in drives \
                and place in (counts["house"], p["home"]):
            code = counts["name"]
            if there(counts):
                manned.setdefault(code, set()).add(pid)
                at[pid] = place
                in_area = False
            else:
                coming.setdefault(code, {})[pid] = {"person": pid, "at": live["at"],
                                                    **({"eta_at": live["eta_at"]} if live.get("eta_at") else {})}
                on_way.add(pid)

        if pid in on_way or not (on or in_area):          # coming: nothing else is said of them
            continue
        only = None
        if counts is None and on and duty[pid] is not None:      # no unit to count for: the only rig listed there
            here = [c for c in listed if c in by_name and by_name[c]["house"] == duty[pid] and not by_name[c]["oos"]]
            if here and all(by_name[c]["left"] for c in here):   # it has left: they are not one for elsewhere, nor crew
                gone.add(pid)
                continue
            only = here[0] if len(here) == 1 else None
        here = at.get(pid, duty.get(pid))                 # where an answer put them, before where they are on duty
        near_it = here is not None or pid in area         # on duty: at any firehouse, or at none and in the area
        for code in drives:
            u = by_name.get(code)
            if u is None:
                continue
            if in_area:
                near.setdefault(code, set()).add(pid)
            elif code == only or (counts is not None and code == counts["name"] and (counts["car"] or near_it)):
                manned.setdefault(code, set()).add(pid)
                at.setdefault(pid, duty[pid])
            else:
                could.setdefault(code, set()).add(pid)

    out: dict[str, dict] = {}
    for u in units:
        code = u["name"]
        if u["left"] or u["oos"] or code in ridden:
            continue
        m, c = manned.get(code, set()), coming.get(code, {})
        cb, ar, cc = could.get(code, set()), near.get(code, set()), len(crew_coming.get(code, ()))
        if m or code in home_car:                        # (`by` never from the area: it promises a number only)
            got, by = {"state": "manned", **({"by": sorted(m)} if m else {})}, m
        elif c:
            got, by = {"state": "coming", "coming": sorted(
                c.values(), key=lambda x: (x.get("eta_at", math.inf), x["at"], x["person"]))}, set()
        elif cb or ar:
            got, by = {"state": "could_be", **({"by": sorted(cb)} if cb else {})}, cb
        elif cc:
            got, by = {"state": "crew_coming"}, set()
        else:
            continue
        if ar and code not in home_car:
            got["area"] = len(ar)
        if cc:
            got["crew_coming"] = cc
        if not u["car"]:
            # (a manned one's crew is at its own firehouse, wherever its driver is)
            own = {u["house"]} - {None} if got["state"] == "manned" else set()
            houses = own or ({at.get(x, duty.get(x)) for x in by} or {u["house"]}) - {None}
            crew = sum(1 for x, h in duty.items()
                       if at.get(x, h) in houses and x not in by and x not in gone and x not in on_way)
            if crew:
                got["crew"] = crew
        out[code] = got
    return out


class Manning:
    """One per hub. turn() on the responders' thread; current() and get() answer from memory."""

    def __init__(self, responders, cad, follow=None, counted=None, area: bool = True, log=print):
        """counted(store, companies, rows) -> {operator id: the unit code they count for}: profiles.primary_units.
        area: the feature is on."""
        self.responders, self.cad, self.store, self.follow = responders, cad, cad.store, follow
        self.counted = counted or profiles.primary_units
        self.area, self.log = area, log
        self.on_change = None                            # () -> None: tell the apps' open streams
        self.mono = responders.clock
        self._result: tuple[dict, dict] = ({}, {})       # (unit id -> Manning with Persons, the same by names)
        self.version = 0                                 # moves when the result does
        self._cleared: list[float] = []                  # when a returning rig's hour ends
        self._key = None
        self._next = math.inf                            # when something runs out by itself
        self._worked = -math.inf
        self._failing: float | None = None               # since when no look has worked
        self._area_down = False                          # the last read of it failed
        self._area_failed = -math.inf                    # ... when
        self._area_reads = 0                             # reads finished, on their own thread
        self._reader: threading.Thread | None = None
        self._away: dict[int, float] = {}                # unit id -> returning until then, last we saw
        self._sent = (-math.inf, ({}, {}))               # (when, the result told)
        self._lock = threading.Lock()

    # -- "Not in the rig" -------------------------------------------------------------------------------------------

    def not_in(self, person, unit: str) -> None:
        """Said by Follow.say(False) and Rigs.not_in_rig: they don't count for this unit until their next answer or duty
        change. Never fails what they were doing, a standby's fence included."""
        r = self.responders
        try:
            now = r.clock()
            with r._tx() as db:
                db.execute(NOT_IN)
                db.execute("DELETE FROM responder_not_in WHERE at < ?", (now - R.KEEP_S,))
                db.execute("INSERT OR REPLACE INTO responder_not_in (person, unit, at) VALUES (?, ?, ?)",
                           (str(person), unit, now))
        except Exception as e:  # noqa: BLE001
            self.log(f"manning: not in the rig: {type(e).__name__}")

    def in_rig(self, person, unit: str) -> None:
        """"I'm in the rig" (Follow.say(True), Rigs.choose_phone) takes back "Not in the rig". Never fails the tap."""
        r = self.responders
        try:
            if r._rows("SELECT 1 FROM responder_not_in WHERE person = ? AND unit = ?", (str(person), unit)):
                with r._tx() as db:
                    db.execute("DELETE FROM responder_not_in WHERE person = ? AND unit = ?", (str(person), unit))
        except Exception as e:  # noqa: BLE001
            self.log(f"manning: in the rig: {type(e).__name__}")

    def _not_in(self) -> dict[str, set]:
        """person -> units. One lifted by a later answer or duty change is taken out for good."""
        r = self.responders
        rows = r._rows("SELECT person, unit, at FROM responder_not_in")
        if not rows:
            return {}
        who = sorted({p for p, _u, _at in rows})
        last = dict(r._rows(f"SELECT person, MAX(acted_at) FROM responder_changes WHERE applied = 1 AND person IN "
                            f"({','.join('?' * len(who))}) AND (thing = 'duty' OR (thing >= 'call:' AND "
                            f"thing < 'call;')) AND json_extract(body, '$.auto') IS NULL "
                            "AND json_extract(body, '$.by_hub') IS NULL GROUP BY person", who))   # (by hand: not the hub's)
        auto = r._cache[0]["auto"] if r._cache else {}
        out: dict = {}
        lifted = []
        for person, unit, at in rows:
            own = auto.get(person) or {}
            if last.get(person, 0.0) > at or own.get("changed", 0.0) > at and own["changed"] != own.get("quiet"):
                lifted.append((person, unit))
            else:
                out.setdefault(person, set()).add(unit)
        if lifted:
            with r._tx() as db:
                db.executemany("DELETE FROM responder_not_in WHERE person = ? AND unit = ?", lifted)
        return out

    # -- the way back -----------------------------------------------------------------------------------------------

    def _rode(self, now: float) -> set:
        """(person, unit id, call) of everyone Follow has had in a rig lately, noted while its mark still says so."""
        r = self.responders
        had = set(r._rows("SELECT person, unit, call FROM manning_rode WHERE at >= ?", (now - R.KEEP_S,)))
        new = []
        for person, doc in r._rows("SELECT person, doc FROM responder_follow"):
            mark = json.loads(doc)
            if mark.get("in_rig") is True and (row := (person, str(mark["unit"]), mark["call"])) not in had:
                new.append(row)
        if new:
            with r._tx() as db:
                db.execute(RODE)
                db.execute("DELETE FROM manning_rode WHERE at < ?", (now - R.KEEP_S,))
                db.executemany("INSERT OR REPLACE INTO manning_rode VALUES (?, ?, ?, ?)", [(*x, now) for x in new])
        return had | set(new)

    def _with(self, unit: int, call: int, rode: set) -> set:
        """Who said they were with this rig on this call: answered to the scene with it, or in it. Not one who has
        said otherwise since."""
        r = self.responders
        cards = {int(t[5:]) for t in r._call(call).since}          # the cards that are one call with it
        marks = ",".join("?" * len(cards))
        out = {p for p, u, c in rode if u == str(unit) and c in cards}
        for person, text in r._rows(f"SELECT person, body FROM responder_changes WHERE applied = 1 AND thing IN "
                                    f"({marks}) ORDER BY id", [f"call:{c}" for c in cards]):
            body = json.loads(text)
            status, picked = body.get("status"), str((body.get("rig") or {}).get("id") or "")
            if status in ("responding", "arrived") and body.get("to") == "scene" and picked == str(unit):
                out.add(person)
            elif status == "not_coming" or status == "responding" and (body.get("to") == "station"
                                                                       or picked != str(unit)):
                out.discard(person)
        return out - {p for p, in r._rows(f"SELECT person FROM responder_follow_no WHERE unit = ? AND incident IN "
                                          f"({marks})", (str(unit), *cards))}

    def _way_back(self, phones: dict, house_of: dict, now: float) -> tuple[dict[int, dict], set]:
        """(unit id -> the clear it is on its way back from; the units with a clear in the hour that are on none). Only
        a rig something says went is on its way. It is back once in quarters, or once somebody who was with it on that
        call is found at its firehouse by their phone, there since after the clear."""
        lists, quarters = self.store.lists, self.cad.eta.quarters_status
        rows = self.store.manning_clears(now - rig.RETURN_MAX_S, [s for s in WENT_TOO if s in lists.status_ids],
                                         quarters, rig.TAKEN_BACK_S)
        rode = self._rode(now)
        if not rows:
            return {}, set()
        r = self.responders
        found = {(u, c): at for u, c, at in r._rows("SELECT unit, cleared_at, at FROM manning_back")}

        def over(clear: dict, by: float) -> bool:
            back = found.get((clear["unit_id"], clear["cleared_at"]))
            return any(t is not None and t <= by for t in (clear["housed"], back))

        out: dict[int, dict] = {}
        for row in rows:
            uid = row["unit_id"]
            before = out.get(uid)
            if before is not None and over(before, row["assigned_at"]):
                del out[uid]
                before = None
            if row["went"] or before is not None:        # (dispatched again before it was back: from this one now)
                out[uid] = row
        for uid, clear in list(out.items()):
            if over(clear, now):
                del out[uid]
                continue
            house = house_of.get(uid)
            there = {p for p, (h, since) in phones.items() if h == house and since > clear["cleared_at"]} if house else set()
            if there and there & self._with(uid, clear["incident_id"], rode):
                with r._tx() as db:
                    db.execute(BACK)
                    db.execute("DELETE FROM manning_back WHERE cleared_at < ?", (now - R.KEEP_S,))
                    db.execute("INSERT OR IGNORE INTO manning_back VALUES (?, ?, ?)", (uid, clear["cleared_at"], now))
                del out[uid]
        return out, {row["unit_id"] for row in rows} - set(out)

    # -- the area ---------------------------------------------------------------------------------------------------

    def _area_state(self, now: float, ends: list) -> dict | None:
        """The area object from the copy in memory; None while it can't be had. It is never read here: this thread also
        puts chiefs' cars on calls, and a store can hang. An old copy is read again on a thread of its own, after a
        failure no sooner than AREA_RETRY_S."""
        kept = self.responders._cache
        if kept is not None and now - kept[2] < R.BLOB_RELOAD_S:
            self._area_down = False
            return kept[0]
        ends.append(now + AREA_RETRY_S)
        if (self._reader is None or not self._reader.is_alive()) and now - self._area_failed >= AREA_RETRY_S:
            self._reader = threading.Thread(target=self._read_area, name="manning-area", daemon=True)
            self._reader.start()
        return None if kept is None or self._area_down else kept[0]

    def _read_area(self) -> None:
        r = self.responders
        try:
            r._keep(*r._read())
            self._area_down = False
        except Exception as e:  # noqa: BLE001 - the rest is still true without it
            if not self._area_down:
                self.log(f"manning: the area: {type(e).__name__}")
            self._area_down, self._area_failed = True, r.clock()
        self._area_reads += 1

    # -- what is served --------------------------------------------------------------------------------------------

    def current(self) -> dict[str, dict]:
        """unit id -> Manning (schemas/Manning.yaml); {} on a task that isn't the leader."""
        return self._result[0] if self.responders.mdb.may_write() else {}

    def console(self) -> dict[str, dict]:
        """The same, with the people as the console's duty list shows them."""
        return self._result[1] if self.responders.mdb.may_write() else {}

    # -- one look --------------------------------------------------------------------------------------------------

    def turn(self) -> None:
        with self._lock:
            now = self.responders.clock()
            try:
                self._look(now)
            except FencedWrite:
                raise
            except Exception:
                if self._failing is None:
                    self._failing = now
                self._key, self._worked = None, now          # tried again, and at most as often
                if now - self._failing >= FAIL_S and self._result != ({}, {}):
                    self._result = ({}, {})
                    self.version += 1
                self._tell(now)
                raise
            self._tell(now)

    def _look(self, now: float) -> None:
        key = self._stamp()
        if (key != self._key or now >= self._next) and now - self._worked >= WORK_EVERY_S:
            result = self._work(now)
            self._key, self._worked, self._failing = key, now, None
            if result != self._result:
                self._result = result
                self.version += 1

    def _tell(self, now: float) -> None:
        when, told = self._sent
        if told != self._result and now - when >= SEND_EVERY_S:
            self._sent = (now, self._result)
            if self.on_change is not None:
                try:
                    self.on_change()
                except FencedWrite:
                    raise
                except Exception:  # noqa: BLE001 - never fails the work
                    pass

    def _stamp(self) -> tuple:
        """What moves when anything read below does (the CAD's rev has units, people and Settings)."""
        r = self.responders
        marks = () if self.follow is None else (
            *r._rows("SELECT person, device, doc FROM responder_follow"),
            *r._rows("SELECT person, unit, incident FROM responder_follow_no"))
        no = tuple(r._rows("SELECT person, unit, at FROM responder_not_in"))          # ("Not in the rig" alone)
        sharing = tuple(r._rows("SELECT person, sharing, device, gen FROM responder_sharing"))
        area = r._cache[0]["n"] if r._cache is not None else None      # (the area object's count of writes)
        return (self.store.rev, r.version(), area, self._area_reads, hash(sharing), hash(marks), hash(no))

    def _units(self, house_of: dict, people: list[dict], counted: set, phones: dict, now: float) -> list[dict]:
        lists = self.store.lists
        all_ = self.store.units()
        tied = {r["rig_unit"] for r in people if r["rig_unit"]} | counted   # (a chief's car may be set, not tied)
        ours = driverlists.ours(all_, lists.unit_kinds)
        cars = [u for u in all_ if u["kind"] == "chief" and u["board"] != "" and u["response"] == "fire"
                and not u["placeholder"] and u["name"] in tied]
        back, home = self._way_back(phones, {u["id"]: house_of.get(u["station"]) for u in [*ours, *cars]}, now)
        quarters = self.cad.eta.quarters_status
        out = []
        self._cleared = []
        for u in [*ours, *cars]:
            role = lists.role(u["status"])
            oos = role == "oos" and u["status"] != UNMANNED
            if u["id"] in home:                          # (whatever was seen of it before)
                self._away.pop(u["id"], None)
            returning = role == "free" and u["status"] != quarters and not u["incident_ids"] and u["id"] in back
            if returning:
                self._away[u["id"]] = back[u["id"]]["cleared_at"] + rig.RETURN_MAX_S
            elif u["status"] == quarters or self._away.get(u["id"], now) <= now:
                self._away.pop(u["id"], None)
            # (dispatched again on the way back: still not at the firehouse)
            returning = returning or u["id"] in self._away and (role == "dispatched" or u["status"] in R.WAITING)
            if returning:
                self._cleared.append(self._away[u["id"]])
            left = returning or not (role in ("free", "dispatched", "oos") or u["status"] in R.WAITING)
            out.append({"id": u["id"], "name": u["name"], "car": u["kind"] == "chief",
                        "house": house_of.get(u["station"]), "left": left, "oos": oos})
        return out

    def _answers(self, codes: dict[str, str], now: float, ends: list) -> dict:
        r = self.responders
        out: dict = {}
        with r.calls.once():
            # (every open call, read as its list shows it: that takes in an answer given on a card since merged into it,
            # or dismissed. The cost grows with the open calls, not with the closed ones.)
            answered = r._rows("SELECT 1 FROM responder_changes WHERE applied = 1 AND thing >= 'call:' AND "
                               "thing < 'call;' LIMIT 1")
            open_ = self.store.q("SELECT id FROM incidents WHERE status NOT IN ('closed', 'dismissed') ORDER BY id") \
                if answered else []
            for call in open_:
                card = call["id"]
                for person, row in r.standing(card).items():
                    b = row["body"]
                    if b["status"] == "not_coming":      # it never takes the place of an answer to another call
                        continue
                    if b["status"] == "responding":
                        end = max(row["acted_at"], b.get("eta_at") or 0) + R.RESPONDING_S
                        if now >= end:
                            continue
                        ends.append(end)
                    if b.get("to") == "station":         # a day on, it says nothing; "to the scene" stands with the call
                        if now >= row["acted_at"] + R.DUTY_S:
                            continue
                        ends.append(row["acted_at"] + R.DUTY_S)
                    if person in out and out[person]["at"] >= row["acted_at"]:
                        continue
                    chosen = (b.get("rig") or {}).get("id")
                    out[person] = {"status": b["status"], "to": b.get("to"), "place": b.get("place") and
                                   b["place"]["id"], "rig": codes.get(str(chosen)), "at": row["acted_at"],
                                   "eta_at": b.get("eta_at"), "device": row["device"], "card": card}
            if self.follow is None:
                return out
            for person, device, doc in r._rows("SELECT person, device, doc FROM responder_follow"):
                mark = json.loads(doc)
                if "ended" in mark or mark.get("gone") and not mark.get("in_rig"):
                    continue
                code = codes.get(str(mark.get("unit")))
                if mark.get("in_rig") is True:
                    out.setdefault(person, {"at": 0.0})["in_rig"] = code
                    continue
                a = out.get(person)
                if "seen" in mark and a and code and a.get("device") == device and a.get("rig") == code \
                        and self.follow._same_call(mark, a["card"]):       # seen for this call, not for another
                    a["seen"] = True
            ids = {v: k for k, v in codes.items()}
            for person, a in out.items():                # "Not in the rig" cancels the pick, for its own call
                if a.get("rig") and self.follow._said_no(person, int(ids[a["rig"]]), a["card"]):
                    a["rig"] = None
        return out

    def _work(self, now: float) -> tuple[dict, dict]:
        r = self.responders
        profiles_on, lists_on = self.cad.profiles, getattr(self.cad, "driver_lists", False)
        cols = ["id", "rig_unit", *(("company", "quals", "primary_unit") if profiles_on else ()), *(("rigs",) if lists_on else ())]
        rows = self.store.q(f"SELECT {', '.join(cols)} FROM operators WHERE active = 1")
        have = self.cad.settings.profile_lists() if profiles_on else {"companies": [], "quals": []}
        sites = {f["name"]: f["id"] for f in self.cad.firehouses if f.get("id")}
        homes = {c["id"]: c.get("firehouse") or None for c in have["companies"]}
        drivers = {q["id"] for q in have["quals"] if q.get("driver") is True}
        # (with profiles off no company or set unit is read: only the tie counts)
        counted = self.counted(self.store, have["companies"], rows)
        ends: list[float] = []
        area, phones = set(), {}                         # phones: id -> (the firehouse it is at, since when)
        if r.blob is not None:
            state = self._area_state(now, ends) if self.area else None
            if state is not None:
                consents = {p: {"sharing": sh, "device": d, "gen": g} for p, sh, d, g in
                            r._rows("SELECT person, sharing, device, gen FROM responder_sharing")}
                for person, entry in state["people"].items():
                    value = r._value(consents.get(person), entry)
                    if not value:
                        continue
                    if value.get("house"):
                        phones[person] = (value["house"], value["house_since"])
                    if value["inside"]:
                        area.add(person)
                        ends.append(value["at"] + R.AREA_S)
        units = self._units(sites, rows, set(counted.values()), phones, now)
        cars = {u["name"] for u in units if u["car"]}
        people, ours = {}, None
        for row in rows:
            listed = set(driverlists.codes(row.get("rigs")))
            counts = counted.get(row["id"])
            tied = {row["rig_unit"]} if row["rig_unit"] else set()
            qualified = not listed and bool(drivers & set((row.get("quals") or "").split(",")))
            drives = listed | tied
            if counts in cars:                           # a chief: their own car is theirs to man
                drives.add(counts)
            can = None                                   # without a list: the kinds they are qualified for (#1475)
            if lists_on and qualified:
                if ours is None:
                    ours = driverlists.ours(self.store.units(), self.cad.lists.unit_kinds)
                can = driverlists.by_quals(have["quals"], set((row.get("quals") or "").split(",")), ours)
            people[str(row["id"])] = {"counts": counts, "drives": drives, "qualified": qualified, "can": can,
                                      "home": homes.get(row.get("company")), "tie": row["rig_unit"] or None}
        for person, units_ in self._not_in().items():
            if person in people:
                people[person]["not_in"] = units_

        duty, duty_ends = r.counted_duty()
        ends += duty_ends
        codes = {str(u["id"]): u["name"] for u in units}
        answers = self._answers(codes, now, ends)
        got = manning(units, people, duty, area, answers, now)
        self._next = min((t for t in [*ends, *self._cleared] if t > now), default=math.inf)

        persons = r.people.active()
        unit_ids = {u["name"]: str(u["id"]) for u in units}

        def shown(item: dict, person) -> dict:
            out = {k: v for k, v in item.items() if k not in ("by", "coming")}
            if item.get("by"):
                out["by"] = [person(persons[p]) for p in item["by"] if p in persons]
            if item.get("coming"):
                out["coming"] = [{**c, "person": person(persons[c["person"]])} for c in item["coming"]
                                 if c["person"] in persons]
            return out

        def named(p: dict) -> dict:
            return {k: v for k, v in p.items() if k != "id"}

        return ({unit_ids[c]: shown(m, lambda p: p) for c, m in got.items()},
                {unit_ids[c]: shown(m, named) for c, m in got.items()})
