"""A chief's answer in the app puts a unit on the call (#1422, docs/mobile-api.md section 10.3), behind the `chief_cars`
feature, and "Responding with the rig" does too (#1401, section 6.2), behind `rig_follow`. The one place an answer
writes to the board, and only with location allowed on the phone that answered:

    to the scene, with a rig      `rig_follow`, anyone who may be asked about a rig: that rig, Responding once their
                                  phone is near and the rig's radio has been heard (#1656; follow.py's heard())
    to the scene                  `chief_cars`, a person tied to a unit of the chief officer kind: their car, Responding
    to the station, with a rig    that rig, Dispatched once their phone is at the firehouse (follow.py's marks), and
                                  Responding only on their own word that they are in it and out
    anything else                 nothing; a changed answer takes off what the app put on and nothing else confirmed

The answer is saved and answered first (sizeup/responders.py). The writes happen here, afterwards, on the responders'
thread of the leader (turn()), with the CAD's own writes (Store.assign, Store.set_unit_status) as by=APP. hub.sqlite
keeps what became of each answer (responder_units), so that a retry, a handover or a second look writes nothing again;
cad.sqlite keeps the mark of what only the app put on (app_units). No transaction of the hub's database
begins under the CAD's lock, and the CAD's lock is never taken inside one.

    turn()                       one look: take off, then put on
    put(person, unit, card)      their "with the rig" answer's rig, now that their phone is in it (follow.py)
    take_off(person, card)       "Not in the rig": what the app put on for their answer comes off
    my_unit(person, incident)    ResponseList / ResponseResult `my_unit`, or None
    car_of(email), is_car(unit), allowed(email, device)   for the car's own location (cad/rigs.py, follow.py)"""
from __future__ import annotations

import contextlib
import json
import threading
from collections.abc import Callable

from sizeup import responders as R
from sizeup.cad import rigs as rig
from sizeup.cad.automode import _hm
from sizeup.cad.oos import cause as oos_cause
from sizeup.cad.store import APP, CadError, OosLocked, app_only, assumed
from sizeup.fence import FencedWrite

FRESH_S = 120.0                  # an answer puts a unit on only when tapped at most this long before the hub got it
LOOK_S = 2 * rig.FOLLOW_PICK_S   # answers received this recently are looked at
CANCELLED = "CE"                 # Cancelled enroute
OPEN = ("pending", "active")
CALLS = "thing >= 'call:' AND thing < 'call;'"
TABLE = ("CREATE TABLE IF NOT EXISTS responder_units (change INTEGER NOT NULL, person TEXT NOT NULL, received REAL NOT "
         "NULL, card INTEGER NOT NULL, unit INTEGER NOT NULL, state TEXT NOT NULL, why TEXT NOT NULL, aid INTEGER, "
         "rs INTEGER NOT NULL DEFAULT 0, took INTEGER NOT NULL DEFAULT 0, at REAL NOT NULL, "
         "PRIMARY KEY (change, person, received))")


class ChiefCars:
    def __init__(self, responders, cad, follow, log=print, chiefs: bool = True):
        self.responders, self.cad, self.store, self.follow, self.log = responders, cad, cad.store, follow, log
        self.chiefs = chiefs            # `chief_cars`: without it there are no cars and a pick to the station writes nothing
        self._lock = threading.RLock()                     # one look at a time
        self._yes: dict[tuple[str, str], float] | None = None   # (email, device) -> when they said yes
        self._units: tuple | None = None                   # this look's (rev, units, our rigs)

    # -- the cars and their owners ---------------------------------------------------------------------------------

    def _ties(self) -> dict[str, dict]:
        """person (operators.id as text) -> {email, unit}: active people tied to a chief's car of ours."""
        if not self.chiefs:
            return {}
        rows = self.store.q("SELECT o.id AS person, o.email, u.id AS unit, u.name FROM operators o JOIN units u ON "
                            "u.name = o.rig_unit WHERE o.active = 1 AND o.email != '' AND u.kind = 'chief' "
                            "AND u.board != ''")
        lists = self.store.lists
        return {str(r["person"]): {"email": r["email"], "unit": r["unit"]} for r in rows
                if lists.response(r["name"]) == "fire" and not lists.placeholder(r["name"])}

    def car_of(self, email: str) -> int | None:
        email = (email or "").strip().lower()
        return next((t["unit"] for t in self._ties().values() if t["email"] == email), None) if email else None

    def is_car(self, unit: str) -> bool:
        return self.chiefs and self.store.one("SELECT 1 AS x FROM units WHERE name = ? AND kind = 'chief'",
                                              (unit,)) is not None

    def refresh(self) -> None:
        """Who has said yes, on which phone (kept here: the places are read without the hub's database)."""
        ties = self._ties()
        rows = self.responders._rows("SELECT person, device, acted_at FROM responder_rig_sharing WHERE sharing = 'on'")
        self._yes = {(ties[p]["email"], d): at for p, d, at in rows if p in ties}

    def allowed(self, email: str, device: str) -> bool:
        if self._yes is None:
            self.refresh()
        return (email, device) in self._yes

    def allowed_since(self, email: str, device: str) -> float:
        return (self._yes or {}).get((email, device), 0.0)

    # -- what is stored --------------------------------------------------------------------------------------------

    def _standing(self, card: int) -> dict:
        try:
            return self.responders.standing(card)
        except R.NoSuchCall:
            return {}

    def _effective(self, person: str, row: dict | None) -> dict | None:
        """The answer that says which unit: the standing one, or, once they have arrived, the "responding" it follows.
        None: it says none (not coming, or an automation's)."""
        if row is None or row["body"].get("auto"):
            return None
        body = row["body"]
        if body["status"] == "responding":
            return row
        if body["status"] != "arrived":
            return None
        said = self._said(person, row)
        if said is None or said["body"]["status"] != "responding":
            return None
        same = said["body"].get("to") == body.get("to") and said["body"].get("rig") == body.get("rig")
        return said if same else None

    def _said(self, person: str, row: dict) -> dict | None:
        """What they last said by hand before this "arrived" that was not itself an arrival."""
        for i, device, acted, received, text in self.responders._rows(
                "SELECT id, device, acted_at, received_at, body FROM responder_changes WHERE person = ? AND thing = ? "
                "AND applied = 1 AND id < ? ORDER BY id DESC", (person, row["thing"], row["id"])):
            got = json.loads(text)
            if got["status"] != "arrived" and not got.get("auto"):
                return {"id": i, "device": got.get("by_device") or device, "acted_at": acted,
                        "received_at": received, "body": got,
                        "thing": row["thing"]}
        return None

    def _record(self, eff: dict, person: str) -> dict | None:
        rows = self.responders._rows("SELECT unit, state, why, aid, rs FROM responder_units WHERE change = ? AND "
                                     "person = ? AND received = ?", (eff["id"], person, eff["received_at"]))
        return dict(zip(("unit", "state", "why", "aid", "rs"), rows[0])) if rows else None

    def _keep(self, eff: dict, person: str, card: int, unit: int, state: str, why: str = "", aid: int | None = None,
              rs: int = 0) -> None:
        old = self._record(eff, person)
        new = {"unit": unit, "state": state, "why": why, "aid": aid, "rs": rs}
        if old == new:
            return
        with self.responders._tx() as db:
            db.execute(TABLE)
            # (that the app itself took an assignment off stays written: it may put the unit on that call again)
            ours = db.execute("SELECT aid FROM responder_units WHERE change = ? AND person = ? AND received = ? AND "
                              "took = 1", (eff["id"], person, eff["received_at"])).fetchone()
            took = int(ours is not None and aid is None)
            db.execute("INSERT OR REPLACE INTO responder_units (change, person, received, card, unit, state, why, aid, "
                       "rs, took, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (eff["id"], person, eff["received_at"], card, unit, state, why, ours[0] if took else aid, rs, took,
                        self.cad.clock()))

    def _marked(self, person: str, eff: dict, unit: int, cards: set[int]) -> int | None:
        """The open assignment this very answer made (it is marked before what became of it is kept)."""
        seq = self.responders._rows("SELECT seq FROM responder_changes WHERE id = ?", (eff["id"],))[0][0]
        a = self._on(unit, cards)
        if a is None or not self.store.one("SELECT 1 AS x FROM app_units WHERE assignment_id = ? AND person = ? AND "
                                           "seq = ? AND added_at >= ?",
                                           (a["id"], person, seq, eff["received_at"] - 1)):
            return None
        return a["id"]

    def _ours(self) -> set[int]:
        """The assignments the app itself took off."""
        return {r[0] for r in self.responders._rows("SELECT aid FROM responder_units WHERE took = 1")}

    def _name(self, person: str) -> str:
        return (self.responders.people.active().get(person) or {}).get("name") or f"member {person}"

    def _crew(self, person: str, unit: int) -> bool:
        """Is this a rig they don't drive (#1678)? Their answer then never puts it on a call or keeps it there."""
        rigs = self.responders.rigs
        what = rigs.find(str(unit)) if rigs is not None else None
        return what is not None and not rigs.drives(person, what["name"])

    def _wants(self, person: str, body: dict, car: int | None) -> int | None:
        """The unit an answer asks for: the rig "with the rig" names (`rig_follow`), else their car to the scene, and a
        chief's picked rig to the station (`chief_cars`)."""
        picked = str((body.get("rig") or {}).get("id") or "")
        picked = int(picked) if picked.isdigit() else None
        if picked not in (None, car) and self._crew(person, picked):
            return None                                     # (crew: not their car either, they are with that rig)
        if body.get("to") == "scene":
            return picked if picked is not None and self.follow.following else car
        if body.get("to") != "station" or car is None or picked in (None, car):
            return None
        return picked

    def _tie(self, person: str, ties: dict) -> dict:
        """{email, unit}: their chief's car, unit None for everyone else."""
        return ties.get(person) or {"email": self.follow._email(person), "unit": None}

    def _family(self, iid: int) -> set[int]:
        return {iid, *self.responders.calls.family(iid)[1]}

    def _on(self, unit: int, cards: set[int]) -> dict | None:
        marks = ",".join("?" * len(cards))
        return self.store.one(f"SELECT * FROM assignments WHERE unit_id = ? AND cleared_at IS NULL AND incident_id IN "
                              f"({marks})", (unit, *cards))

    # -- one look --------------------------------------------------------------------------------------------------

    def turn(self) -> None:
        with self._lock:
            self.refresh()
            if not self.cad.may_write() or not self.responders.mdb.may_write():
                return
            rigs = self.responders.rigs
            with rigs.one_read() if rigs is not None else contextlib.nullcontext():
                for step in (self._take_off, self._put_on):
                    try:
                        step()
                    except FencedWrite:
                        return                             # no longer the leader: the next one looks
                    except Exception as e:  # noqa: BLE001 - the class only; tried again at the next turn
                        self.log(f"chief cars: {type(e).__name__}")

    def _take_off(self) -> None:
        """A changed answer: what the app put on, and nothing has confirmed since, comes off."""
        ties = self._ties()
        for r in self.store.q(
                "SELECT p.assignment_id AS aid, p.person, p.added_at, a.incident_id AS iid, a.unit_id AS uid, u.kind "
                "FROM app_units p CROSS JOIN assignments a ON a.id = p.assignment_id JOIN units u ON u.id = a.unit_id "
                "WHERE p.confirmed_at IS NULL AND a.cleared_at IS NULL"):
            # (one who said "Not in the rig" has gone from it, whatever their answer says)
            gone = self.follow.following and self.follow.not_in(r["person"], r["uid"], r["iid"], r["added_at"])
            if not gone and not self._answer_changed(r):
                continue
            if self._held(r["iid"], r["person"], r["uid"], ties):
                continue
            self._remove(r, f"App answer changed, {self._name(r['person'])}")

    def _answer_changed(self, r: dict) -> bool:
        """Has the answer the app put this unit on for been changed since, or withdrawn, to something that doesn't ask
        for it?"""
        row = self._standing(r["iid"]).get(r["person"])
        if row is not None and row["body"]["status"] == "arrived":      # arriving changes nothing
            row = self._said(r["person"], row)
        put = self.responders._rows("SELECT MAX(change) FROM responder_units WHERE aid = ? AND person = ?",
                                    (r["aid"], r["person"]))
        put = put[0][0] if put else None
        if row is None:
            was = self.responders._rows("SELECT applied FROM responder_changes WHERE id = ?", (put,)) if put else []
            return self.follow.following and bool(was) and not was[0][0]
        if not (row["id"] > put if put is not None else row["received_at"] > r["added_at"]):
            return False
        body = row["body"]
        picked = str((body.get("rig") or {}).get("id") or "")
        return body["status"] == "not_coming" or not (
            body.get("to") == "scene" and r["kind"] == "chief" and not picked
            or body.get("to") in ("station", "scene") and picked == str(r["uid"]))

    def _movable(self, person: str, unit: int, keep: set[int], ties: dict, before: float) -> list[dict]:
        """This person's app-only rows of the unit on calls outside `keep`, put on before then, that no other person's
        standing answer asks for: what a put on another call may move it off."""
        return [r for r in self.store.q(
            "SELECT p.assignment_id AS aid, p.person, p.added_at, a.incident_id AS iid, a.unit_id AS uid FROM "
            "app_units p CROSS JOIN assignments a ON a.id = p.assignment_id WHERE p.confirmed_at IS NULL AND "
            "a.cleared_at IS NULL AND p.person = ? AND a.unit_id = ?", (person, unit))
            if r["iid"] not in keep and r["added_at"] < before and not self._held(r["iid"], person, unit, ties)]

    def _remove(self, r: dict, why: str) -> bool:
        """One app-only unit off its call. False: it is not app-only any more, or out of service holds it."""
        name = self._name(r["person"])
        operator = f"{name} · app answer"
        code = CANCELLED if CANCELLED in self.store.lists.status_ids else self.store.lists.status_for("free")
        # (one only made firm by their word goes back to assumed: the rule's rig is never taken off the call)
        unfirmed = self.store.app_unfirm(r["aid"], operator, why)
        if unfirmed is not None:
            if unfirmed:
                with self.responders._tx() as db:      # (said as "off"; the assignment is still open, so not "ours")
                    db.execute(TABLE)
                    db.execute("UPDATE responder_units SET took = 1, aid = NULL WHERE aid = ?", (r["aid"],))
                self._give_back(r["iid"], r["uid"], operator)
                self.cad.auto.recheck_close([r["iid"]])
                self.cad.radiolog.units_soon(r["iid"])
            return unfirmed
        # kept first: stopped between the two databases, a take-off of ours is not read as a person's. Never under the
        # store's lock: whoever holds the hub's database may be waiting for that one
        undo = self._took(r)
        done = False
        try:
            with self.store.lock:                      # (nothing confirms it between the look and the write)
                if self.store.one(f"SELECT 1 AS x FROM assignments a WHERE a.id = ? AND a.cleared_at IS NULL AND "
                                  f"{app_only('a')}", (r["aid"],)):
                    done = self.store.app_undo(r["aid"], operator, why)
                    if not done:
                        try:
                            self.store.set_unit_status(r["uid"], code, operator, why=why, by=APP,
                                                       cause=oos_cause(APP, f"app answer from {name}", "free",
                                                                       incident_id=r["iid"]))
                            done = True
                        except OosLocked:
                            pass
                    if done:
                        self._give_back(r["iid"], r["uid"], operator)
        except BaseException:
            # still on the call: it was not taken off. (Off, and only what followed failed: the take-off stands.)
            if self.store.one("SELECT 1 AS x FROM assignments WHERE id = ? AND cleared_at IS NULL", (r["aid"],)):
                undo()
            raise
        if not done:
            undo()
            return False
        self.cad.auto.recheck_close([r["iid"]])        # as the board's own take-off
        self.cad.radiolog.units_soon(r["iid"])
        return True

    def take_off(self, person: str, card: int) -> None:
        """"Not in the rig": what the app put on for this person's answer on the call, or for the rig it names, comes
        off while nothing but the app has said it is there, unless somebody else's standing answer asks for it. Their
        answer doesn't put it on again."""
        with self._lock:
            self.refresh()
            if not self.cad.may_write() or not self.responders.mdb.may_write():
                return
            ties = self._ties()
            eff = self._effective(person, self._standing(card).get(person))
            want = self._wants(person, eff["body"], self._tie(person, ties)["unit"]) if eff is not None else None
            cards, gone = self._family(card), False
            marks = ",".join("?" * len(cards))
            if want is not None:
                self._unpair(person, want, cards, ties)
            for r in self.store.q(
                    "SELECT p.assignment_id AS aid, p.person, p.added_at, a.incident_id AS iid, a.unit_id AS uid FROM "
                    "app_units p CROSS JOIN assignments a ON a.id = p.assignment_id WHERE p.confirmed_at IS NULL AND "
                    f"a.cleared_at IS NULL AND a.incident_id IN ({marks}) AND (p.person = ? OR a.unit_id = ?)",
                    (*cards, person, want)):
                if not self._held(r["iid"], person, r["uid"], ties) \
                        and self._remove(r, f"Not in the rig, {self._name(person)}"):
                    gone = gone or r["uid"] == want
            if want is not None:
                rec = self._record(eff, person)
                if gone or rec is None or rec["state"] == "waiting" or rec["why"] == "no_location":
                    self._keep(eff, person, card, want, "off")

    def _unpair(self, person: str, uid: int, cards: set[int], ties: dict) -> None:
        """"Not in the rig" after the pair (#1656): what the pair confirmed is the app's word again, so that it comes
        off with the rest. Not once its en route stands (not_in_step left it), the county lists it, or another person's
        answer asks for it."""
        marks = ",".join("?" * len(cards))
        for (aid,) in self.responders._rows(f"SELECT aid FROM responder_units WHERE why = 'pair' AND unit = ? AND card "
                                            f"IN ({marks}) AND aid IS NOT NULL", (uid, *cards)):
            a = self.store.one("SELECT a.incident_id AS iid, u.name FROM assignments a JOIN units u ON u.id = a.unit_id "
                               "WHERE a.id = ? AND a.cleared_at IS NULL AND a.enroute_at IS NULL AND a.onscene_at IS "
                               "NULL", (aid,))
            if a is None or self._held(a["iid"], person, uid, ties) or self._listed(a["iid"], a["name"]):
                continue
            with self.store.tx() as db:
                db.execute("UPDATE app_units SET confirmed_at = NULL WHERE assignment_id = ?", (aid,))

    def _listed(self, iid: int, name: str) -> bool:
        """Does a report of the county's have this unit on the call?"""
        rows = [*self.store.q("SELECT seen FROM auto_incidents WHERE incident_id = ?", (iid,)),
                *self.store.q("SELECT seen FROM auto_runs WHERE incident_id = ?", (iid,))]
        return any(str(n).casefold() == name.casefold()
                   for r in rows for n in json.loads(r["seen"] or "{}").get("units") or [])

    def _took(self, r: dict) -> Callable[[], None]:
        """Written down as the app's own take-off; the returned call takes that back, for one that didn't happen."""
        with self.responders._tx() as db:
            db.execute(TABLE)
            if not db.execute("UPDATE responder_units SET took = 1 WHERE aid = ?", (r["aid"],)).rowcount:
                db.execute("INSERT OR REPLACE INTO responder_units (change, person, received, card, unit, state, why, "
                           "aid, rs, took, at) VALUES (0, ?, ?, ?, ?, 'off', '', ?, 0, 1, ?)",
                           (r["person"], r["added_at"], r["iid"], r["uid"], r["aid"], self.cad.clock()))

        def undo():                     # by the assignment: one left by a task that stopped half way goes too
            with self.responders._tx() as db:
                db.execute("DELETE FROM responder_units WHERE aid = ? AND change = 0", (r["aid"],))
                db.execute("UPDATE responder_units SET took = 0 WHERE aid = ?", (r["aid"],))
        return undo

    def _held(self, iid: int, person: str, uid: int, ties: dict) -> bool:
        """Somebody else's standing answer asks for this unit too: anybody's, not a chief's only. Not one of a person
        who said they aren't in it. Without `rig_follow`: a chief's answer, and only while its own put stands."""
        if not self.follow.following:
            return self._held_by_a_chief(iid, person, uid, ties)
        for other, row in self._standing(iid).items():
            if other == person:
                continue
            if row["body"]["status"] == "arrived":
                row = self._said(other, row)
            if row is None or row["body"].get("auto") or row["body"]["status"] != "responding":
                continue
            body = row["body"]
            named = str((body.get("rig") or {}).get("id") or "") == str(uid)
            car = (ties.get(other) or {}).get("unit")
            if not (named and body.get("to") in ("station", "scene") and not self._crew(other, uid)
                    or self._wants(other, body, car) == uid) \
                    or self.follow.not_in(other, uid, iid):
                continue
            return True                     # (whatever became of their own put: they still say they're coming with it)
        return False

    def _held_by_a_chief(self, iid: int, person: str, uid: int, ties: dict) -> bool:
        for other, row in self._standing(iid).items():
            tie = ties.get(other)
            if other == person or tie is None:
                continue
            if row["body"]["status"] == "arrived":
                row = self._said(other, row)
            if row is None or row["body"].get("auto") or self._wants(other, row["body"], tie["unit"]) != uid:
                continue
            rec = self._record(row, other)
            if rec is None or rec["state"] != "not_put":
                return True
        return False

    def _give_back(self, iid: int, uid: int, operator: str) -> None:
        """The department's placeholder that only the app's Responding released goes back on the call with the unit
        taken off. Not while a unit of that department has signed on or responds there."""
        lists = self.store.lists
        dept = lists.department_of(self.store.unit(uid)["name"])
        gone = [r for r in self.store.q(
            "SELECT p.by_unit_id AS by_uid, u.name FROM placeholder_releases p JOIN units u ON u.id = p.placeholder_id "
            "WHERE p.incident_id = ? AND p.restored_at IS NULL", (iid,)) if dept and lists.department_of(r["name"]) == dept]
        if not gone:
            return
        if any(not self.store.one(f"SELECT 1 AS x FROM assignments a WHERE a.incident_id = ? AND a.unit_id = ? AND "
                                  f"({app_only('a')} OR {assumed('a')})", (iid, r["by_uid"])) for r in gone):
            return                                         # released by more than the app's word
        if self.store.dept_signed_on(iid, gone[0]["name"]):
            return
        for u in self.store.q("SELECT u.name, u.status FROM assignments a JOIN units u ON u.id = a.unit_id WHERE "
                              "a.incident_id = ? AND a.cleared_at IS NULL", (iid,)):
            if (not lists.placeholder(u["name"]) and lists.department_of(u["name"]) == dept
                    and lists.role(u["status"]) in ("enroute", "onscene")):
                return
        self.store.restore_placeholders(iid, uid, operator)

    def put(self, person: str, unit: int, card: int) -> str:
        """`rig_follow`: their phone is in this rig, which their "with the rig" answer on the call names: it goes on
        now. An answer names a rig only for who may be asked about one (Responders._getting). A chief's car and station
        pick (`chief_cars`) are turn()'s. -> "" it is on; "waiting"; else why it was not put on. A move off another
        call is part of the put: refused, nothing changes."""
        with self._lock:
            self.refresh()
            if not self.follow.following or not self.cad.may_write() or not self.responders.mdb.may_write():
                return ""
            tie = self._tie(person, self._ties())
            eff = self._effective(person, self._standing(card).get(person))
            if eff is None or self._wants(person, eff["body"], tie["unit"]) != unit:
                return ""
            self._units = None
            try:
                self._one(person, tie, eff)
                rec = self._record(eff, person)
                if rec and rec["state"] == "not_put":
                    return rec["why"] or "failed"
                return "waiting" if rec and rec["state"] == "waiting" else ""
            except FencedWrite:
                pass                                       # no longer the leader: the next one looks
            except Exception as e:  # noqa: BLE001 - it never costs the place that was being taken
                self.log(f"chief cars: {type(e).__name__}")
            return "failed"

    def _put_on(self) -> None:
        ties = self._ties()
        if not ties and not self.follow.following:
            return
        since, following = self.cad.clock() - LOOK_S, self.follow.following
        # (without `rig_follow` only chiefs; with it, others only for an answer that names a rig)
        pairs = {(p, int(t[5:])) for p, t, named in self.responders._rows(
            "SELECT person, thing, MAX(json_extract(body, '$.rig') IS NOT NULL) FROM responder_changes WHERE "
            f"applied = 1 AND {CALLS} AND received_at > ? GROUP BY person, thing", (since,))
            if p in ties or following and named}
        pairs |= {(p, c) for p, c in self.responders._rows(
            "SELECT person, card FROM responder_units WHERE (state = 'waiting' OR why = 'no_location' OR "
            "(state = 'on' AND rs = 0)) AND received > ?", (self.cad.clock() - 3 * LOOK_S,)) if p in ties or following}
        seen, standing, self._units = set(), {}, None
        for person, card in sorted(pairs):
            if card not in standing:
                standing[card] = self._standing(card)
            eff = self._effective(person, standing[card].get(person))
            if eff is None or (eff["id"], person) in seen:
                continue
            seen.add((eff["id"], person))
            try:
                self._one(person, self._tie(person, ties), eff)
            except FencedWrite:
                raise
            except Exception as e:  # noqa: BLE001 - one person's never holds up another's
                self.log(f"chief cars: {type(e).__name__}")

    def _board(self) -> tuple[dict, set]:
        """(the units by id, those of them that are our rigs): read once a look, and again after a write. (Reading the
        list costs milliseconds: not once a person.)"""
        rev = self.store.rev
        if self._units is None or self._units[0] != rev:
            self._units = (rev, {u["id"]: u for u in self.store.units()},
                           {u["id"] for u in self.responders.rigs.ours()})
        return self._units[1], self._units[2]

    def _one(self, person: str, tie: dict, eff: dict) -> None:
        """One standing answer: put its unit on, or say why not."""
        want = self._wants(person, eff["body"], tie["unit"])
        if want is None:
            return
        car = want == tie["unit"]
        scene = not car and eff["body"].get("to") == "scene"      # "Responding with the rig"
        # their own tap moves the rig only with its radio (#1656); an answer the hub wrote for one already in it: not a tap
        pair = scene and not eff["body"].get("by_hub")
        rec = self._record(eff, person)
        card = int(eff["thing"][5:])
        if rec is not None:
            if rec["state"] == "on":
                if not car and not scene and not rec["rs"]:
                    self._responding(person, eff, card, want, rec)
                return
            if rec["state"] != "waiting" and rec["why"] != "no_location":
                return                                     # final: once an answer
        if rec is not None and rec["state"] == "waiting":
            # stopped between the two databases: the write was made, what became of it was not kept
            aid = self._marked(person, eff, want, self._family(card))
            if aid is not None and not pair:
                return self._keep(eff, person, card, want, "on", aid=aid)

        def not_put(why: str) -> None:
            self._keep(eff, person, card, want, "not_put", why)

        now = self.cad.clock()
        late = eff["received_at"] - eff["acted_at"] > FRESH_S \
            or (car or scene) and now - eff["acted_at"] > FRESH_S \
            and not (pair and (rec is not None and rec["state"] == "waiting"     # (the radio may be minutes later)
                               or self.follow.waiting((person, eff["device"]), want, eff["acted_at"])))
        if late:
            if self._on(want, self._family(card)):         # it is on the call: never said to be too late
                return self._keep(eff, person, card, want, "on", rs=0 if rec else 1)
            if rec is None or rec["why"] != "no_location":
                not_put("too_late")
            return
        # first look: the card answered on; a rig still waiting goes on with the call it has become part of
        iid = card if rec is None else self.responders.calls.family(card)[0]
        call = self.store.one("SELECT status FROM incidents WHERE id = ?", (iid,))
        if call is None or call["status"] not in OPEN:
            return not_put("call_over")
        units, ours = self._board()
        unit = units.get(want)
        if unit is None or not car and want not in ours:
            return not_put("failed")                       # a placeholder, another department's, off the board
        there = self._on(want, self._family(iid)) if scene else None
        if there is not None and pair:
            where = self.follow.in_rig(person, eff["device"], want) if self.cad.rigs.enabled() else "no"
            if where == "no" and not self.store.one(f"SELECT 1 AS x FROM assignments a WHERE a.id = ? AND "
                                                    f"{assumed('a')}", (there["id"],)):
                return self._keep(eff, person, card, want, "on", rs=1)     # (assumed: a yes may still come)
            if self.follow.moved_on(there["incident_id"], want, eff["acted_at"]):
                return self._keep(eff, person, card, want, "on", rs=1)     # (the tap is dead: the rig has moved on)
            heard = None
            if where in ("in", "apart"):
                heard = self.follow.heard(there["incident_id"], unit["name"], eff["acted_at"])
            if heard is None:
                return self._keep(eff, person, card, want, "waiting")
            return self._pair(person, eff, card, there["id"], want, heard, put=False)
        if there is not None:                                    # already there: the board's word stands
            # (one only the full department rule put on: their word, once their phone is in it, makes it firm)
            if self.store.one(f"SELECT 1 AS x FROM assignments a WHERE a.id = ? AND {assumed('a')}", (there["id"],)) \
                    and self.cad.rigs.enabled():
                where = self.follow.in_rig(person, eff["device"], want)
                if where != "in":                    # (not settled: a yes to location may still come)
                    return self._keep(eff, person, card, want, "waiting")
                if self.store.app_firm(there["id"], person, self._seq(eff)):
                    self._forward(there["incident_id"], want, self._name(person))
                    return self._keep(eff, person, card, want, "on", aid=there["id"], rs=1)
            elif self._left_dispatched(there, want):
                # one only the app put on, as Dispatched for a pick to the station: "with the rig" is their word that
                # they are in it and going
                where = self.follow.in_rig(person, eff["device"], want)
                if where == "wait":
                    return self._keep(eff, person, card, want, "waiting")
                if where == "in":
                    self._say_responding(there["incident_id"], want, self._name(person))
            return self._keep(eff, person, card, want, "on", rs=1)
        if not self.cad.rigs.enabled() or not scene and not self.allowed(tie["email"], eff["device"]):
            return not_put("no_location")
        oos = self.store.lists.role(unit["status"]) == "oos"
        heard = None
        if scene:
            if pair and oos:
                return not_put("out_of_service")
            if pair and self.follow.moved_on(iid, want, eff["acted_at"]):
                return not_put("busy")                             # (on another call since the tap: it is dead)
            where = self.follow.in_rig(person, eff["device"], want)
            if where == "no":
                return not_put("no_location")
            if pair and where in ("in", "apart"):
                heard = self.follow.heard(iid, unit["name"], eff["acted_at"])
            if where == "wait" or pair and heard is None:
                return self._keep(eff, person, card, want, "waiting")
        if not car and not scene and not oos:
            st = self.follow._stand(person, eff["device"])
            if st is None or st.unit["id"] != want or st.incident not in self._family(card):
                return not_put("")                         # the pick has ended
            # not at the firehouse yet, or "Not in the rig" said, which always wins
            if not st.share or st.mark is None or "seen" not in st.mark:
                return self._keep(eff, person, card, want, "waiting")
        moving = self._movable(person, want, self._family(iid), self._ties(), eff["received_at"]) if scene else []
        self._write(person, eff, card, iid, unit, car, scene, moving, heard)

    def _seq(self, eff: dict) -> int:
        return self.responders._rows("SELECT seq FROM responder_changes WHERE id = ?", (eff["id"],))[0][0]

    def _write(self, person: str, eff: dict, card: int, iid: int, unit: dict, car: bool, scene: bool,
               moving: list[dict], heard: float | None = None) -> None:
        name = self._name(person)
        lists = self.store.lists
        # (with the radio's moment it is put on Dispatched and then said Responding as heard, _pair)
        status = lists.status_for("enroute" if car or scene and heard is None else "dispatched")
        app = {"person": person, "seq": self._seq(eff), "why": f"app answer, {name}", "ours": self._ours(),
               "moving": [r["aid"] for r in moving]}
        self._keep(eff, person, card, unit["id"], "waiting")
        undo = [self._took(r) for r in moving]          # (written first, as any take-off of ours)
        written = False
        try:
            self.store.assign(iid, [unit["id"]], f"{name} · app answer", status=status, by=APP, app=app,
                              cause=oos_cause(APP, f"app answer from {name}", status, incident_id=iid))
            written = True
        except OosLocked:
            return self._keep(eff, person, card, unit["id"], "not_put", "out_of_service")
        except FencedWrite:
            raise
        except Exception as e:  # noqa: BLE001 - the answer stands; not tried again
            self.log(f"chief cars: {type(e).__name__}")
            return self._keep(eff, person, card, unit["id"], "not_put", "failed")
        finally:
            # (refused or failed: it has moved off nothing; and only what this write cleared is the app's doing)
            for r, back in zip(moving, undo):
                if not written or r["aid"] not in app.get("cleared", ()):
                    back()
        if app.get("aid") is not None:
            for r in moving:
                self._give_back(r["iid"], r["uid"], f"{name} · app answer")
                self.cad.auto.recheck_close([r["iid"]])
                self.cad.radiolog.units_soon(r["iid"])
        said = app.get("said")
        if said == "on" and heard is not None:
            return                                             # (put there meanwhile: the next look pairs it)
        if said == "busy":
            where = f"still on {app['number']}" if app["number"] else "on location, on no call"
            self.store.note(iid, f"{name} answered in the app; {unit['name']} {where}: not moved",
                            f"{name} · app answer", kind="status")
        if said and said != "on":
            return self._keep(eff, person, card, unit["id"], "not_put", said)
        if said == "on" and car:
            self._forward(iid, unit["id"], name)
        aid = app.get("aid") or self._marked(person, eff, unit["id"], self._family(iid))
        if heard is not None and aid is not None:
            return self._pair(person, eff, card, aid, unit["id"], heard, put=True)
        self._keep(eff, person, card, unit["id"], "on", aid=aid, rs=int(scene))

    def _pair(self, person: str, eff: dict, card: int, aid: int, uid: int, heard: float, put: bool) -> None:
        """Their tap and the rig's radio (#1656): the unit is on the call, confirmed, and Responding from the
        transmission, never from before it was put there (put: by this, so from when the call came in). One already
        en route or Responding keeps its time and its status."""
        a = self.store.one("SELECT incident_id AS iid, assigned_at FROM assignments WHERE id = ?", (aid,))
        marked = self.store.one(f"SELECT 1 AS x FROM assignments a WHERE a.id = ? AND ({app_only('a')} OR "
                                f"{assumed('a')})", (aid,))
        mine = put or marked is not None                 # ("Not in the rig" puts it back as it was)
        if not put:
            self.store.app_firm(aid, person, self._seq(eff))
        floor = min(self.store.incident(c)["created_at"] for c in self._family(a["iid"])) if put else a["assigned_at"]
        self._say_heard(a["iid"], uid, person, max(heard, floor))
        self.store.full_firm(a["iid"], uid)
        self.cad.radiolog.units_soon(a["iid"])
        self._keep(eff, person, card, uid, "on", "pair" if mine else "", aid=aid, rs=1)

    def _say_heard(self, iid: int, uid: int, person: str, at: float) -> None:
        """Forward only, as the radio's own word, and kept as #1482's step (`rig`), which one click or "Not in the
        rig" undoes. Never again once a person undid it."""
        auto, lists = self.cad.auto, self.store.lists
        status = lists.status_for("enroute")
        with auto._lock:
            u, a = self.store.unit(uid), self._on(uid, {iid})
            if a is None or a["enroute_at"] is not None or a["onscene_at"] is not None \
                    or not (lists.role(u["status"]) in ("dispatched", "free") or u["status"] in R.WAITING) \
                    or self.store.one("SELECT 1 AS x FROM auto_steps WHERE incident_id = ? AND source = 'rig' AND ref "
                                      "LIKE ? AND undone_at IS NOT NULL AND undone_by NOT LIKE '%· app'",
                                      (iid, f"{a['id']}:%")):
                return
            try:
                self.store.set_unit_status(uid, status, "App and radio · auto", why=f"App and radio {_hm(at)}",
                                           by="rig", cause=oos_cause("rig", f"App and radio {_hm(at)}", "enroute",
                                                                     incident_id=iid))
            except (OosLocked, CadError) as e:
                return self.log(f"chief cars: {type(e).__name__}")
            with self.store.tx() as db:
                db.execute("UPDATE assignments SET enroute_at = ? WHERE id = ?", (at, a["id"]))
                self.store.dispatch_not_after_status(db, a["id"])
            auto._step(iid, "status", "rig", f"{u['name']} {lists.status_phrase(status, u['name'], u['board'])}", at,
                       unit=u, prev=u["status"], status=status, col="enroute_at", ref=f"{a['id']}:{person}",
                       event_kind="status")

    def _left_dispatched(self, a: dict, uid: int) -> bool:
        """Is this assignment the app's own Dispatched, with nothing but the app having given the unit a status since?"""
        if not self.store.one(f"SELECT 1 AS x FROM assignments a WHERE a.id = ? AND {app_only('a')}", (a["id"],)):
            return False
        if self.store.lists.role(self.store.unit(uid)["status"]) != "dispatched":
            return False
        last = self.store.one("SELECT operator FROM unit_history WHERE unit_id = ? ORDER BY id DESC LIMIT 1", (uid,))
        return bool(last) and last["operator"].endswith("· app answer")

    def _forward(self, iid: int, uid: int, name: str) -> None:
        """A car already on the call and behind goes on to Responding; no status is ever set back."""
        lists = self.store.lists
        with self.store.lock:
            u = self.store.unit(uid)
            behind = lists.role(u["status"]) in ("dispatched", "free") or u["status"] in R.WAITING
            if behind and self._on(uid, {iid}):
                self._say_responding(iid, uid, name)

    def _say_responding(self, iid: int, uid: int, name: str) -> None:
        status = self.store.lists.status_for("enroute")
        try:
            self.store.set_unit_status(uid, status, f"{name} · app answer", why=f"App answer, {name}", by=APP,
                                       cause=oos_cause(APP, f"app answer from {name}", status, incident_id=iid))
        except (OosLocked, CadError) as e:
            self.log(f"chief cars: {type(e).__name__}")

    def _responding(self, person: str, eff: dict, card: int, uid: int, rec: dict) -> None:
        """The rig's Responding: on their own word that they are in it and out (follow.py), once."""
        st = self.follow._stand(person, eff["device"])
        if (st is None or st.unit["id"] != uid or st.phase != "in_rig" or not st.mark.get("in_rig")
                or not (st.mark.get("why") == "their_word" or st.mark.get("yes") or st.mark.get("tap"))):
            return
        cards = self._family(self.responders.calls.family(card)[0])
        # (`rig_follow`) a word given for another call never confirms this one (#1584): their newest standing answer with
        # the rig, and the call the phone is in it for, are this call's; else the newer answer moves it, as before
        if self.follow.following:
            pick = self.follow.picks().get(person)
            if st.incident not in cards or pick is None or pick["rig"] != str(uid):
                return
            if pick["incident"] not in cards:          # (unless the hub would not put the rig on for the newer answer)
                newer = self._effective(person, self._standing(pick["incident"]).get(person))
                kept = self._record(newer, person) if newer else None
                if kept is None or kept["state"] != "not_put" or kept["why"] == "no_location":   # (that one is retried)
                    return
        name = self._name(person)
        seq = self._seq(eff)                               # (read before the CAD's lock)
        with self.store.lock:
            a = self._on(uid, cards)
            # (without `rig_follow` their word makes it firm for good, as a person's)
            firmed = a is not None and self.follow.following and self.store.app_firm(a["id"], person, seq)
            if a is not None:
                u = self.store.unit(uid)
                forward = (self.store.lists.role(u["status"]) == "dispatched" and a["enroute_at"] is None
                           and a["onscene_at"] is None)
                if forward and rec["aid"] == a["id"]:      # put on by us: nobody has given it a status since
                    last = self.store.one("SELECT operator FROM unit_history WHERE unit_id = ? ORDER BY id DESC LIMIT 1",
                                          (uid,))
                    forward = bool(last) and last["operator"].endswith("· app answer")
                if forward:
                    self._say_responding(a["incident_id"], uid, name)
                if not firmed:                             # their word: it went
                    with self.store.tx() as db:
                        self.store._firm(db, a["id"], self.cad.clock())
        self._keep(eff, person, card, uid, "on", aid=a["id"] if firmed else rec["aid"], rs=1)

    # -- what the app is told --------------------------------------------------------------------------------------

    def my_unit(self, person: str, iid: int) -> dict | None:
        """The unit this person's answer puts on the call and what became of it. Reads only."""
        ties = self._ties()
        tie = ties.get(person)
        row = self._standing(iid).get(person)
        eff = self._effective(person, row)
        car = tie["unit"] if tie else None
        want = self._wants(person, eff["body"], car) if eff is not None else None
        cards = self._family(iid)
        if eff is None and row is not None and row["body"]["status"] == "arrived":
            # arrived with another destination: what was put on for them is still on, and still said
            said = self._said(person, row)
            was = self._wants(person, said["body"], car) if said is not None else None
            if was is not None and self._on(was, cards):
                eff, want = said, was

        def out(uid: int, state: str, why: str = "") -> dict | None:
            u = self.store.one("SELECT name FROM units WHERE id = ?", (uid,))
            return None if u is None else {"id": str(uid), "name": u["name"], "state": state,
                                           **({"why": why} if why else {})}

        if want is None:
            marks = ",".join("?" * len(cards))
            took = self.responders._rows(f"SELECT unit FROM responder_units WHERE person = ? AND took = 1 AND card IN "
                                         f"({marks}) ORDER BY at DESC", (person, *cards)) if row else []
            return out(took[0][0], "off") if took else None
        rec = self._record(eff, person)
        call = self.store.one("SELECT status FROM incidents WHERE id = ?", (self.responders.calls.family(iid)[0],))
        closed = call is None or call["status"] not in OPEN
        # a card nobody has accepted yet takes no unit, but its call isn't over: that is never said of a live one
        over = "call_over" if call is None or call["status"] not in (*OPEN, "queued") else ""
        if rec is not None:
            if rec["state"] == "waiting" and self._on(want, cards):     # on the call already, the radio not yet heard
                return out(want, "on")
            if rec["state"] == "not_put":
                return out(want, "not_put", over if rec["why"] == "call_over" else rec["why"])
            if rec["state"] == "on" and not self._on(want, cards):
                return out(want, "not_put", over if closed else "removed")
            return out(want, rec["state"])
        if closed:
            return out(want, "not_put", over)
        scene = want != car and eff["body"].get("to") == "scene"
        if scene and self._on(want, cards):
            return out(want, "on")
        if eff["received_at"] - eff["acted_at"] > FRESH_S \
                or (scene or want == car) and self.cad.clock() - eff["acted_at"] > FRESH_S:
            return out(want, "not_put", "too_late")
        if not self.cad.rigs.enabled() \
                or (self.follow.in_rig(person, eff["device"], want) == "no" if scene
                    else not self.allowed(tie["email"], eff["device"])):
            return out(want, "not_put", "no_location")
        return out(want, "waiting")
