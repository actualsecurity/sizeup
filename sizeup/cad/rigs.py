"""Where a rig's signed-in device says it is (GitHub #1285, temporary): the provider behind Cad.positions.

An admin ties one signed-in person to one unit (Settings > Users; the master switch there is off by default). That
person picks ONE of their devices to stand in for the rig, by a tap on it; only its fixes count, and nothing moves the
choice by being quiet. It stands for the rig only once it has ridden out from the firehouse with it (#1384): seen
there (FOLLOW_FIXES fixes in a row within FOLLOW_AT_M of the unit's station, any of ours for a unit with none, taken in
this share), then away (as many beyond FOLLOW_AWAY_M), having left within FOLLOW_WENT_OUT_S either side of the rig
going en route. One that got there after the rig left, or stays, never counts by itself; the person's
own tap, made after being seen and once the rig is out, counts once the phone is away. Until then its fixes are
answered and kept nowhere. That device sends fixes; this module takes one only while the unit is on a call or on its way back, keeps the latest
per unit and source IN MEMORY (no track; no coordinates in the database, logs, audit or exports), and drops it the
moment any of that stops being true: every read checks the switch, the tie and sharing() again. A restart or a
handover forgets every fix, and the rigs are placed by status again (mapview.locate).

    unit_of(email)         the unit this sign-in is tied to, or None
    phone_of(unit)         the chosen device's id, or None
    choose_phone(email, device)   this device stands in for the rig (on another one it takes over; undoes not_in_rig)
    free_phone(email, device)     that device signed out or was revoked: if it was the chosen one, none is, fix dropped
    remove_phone(email)           the person's own "stop using this phone" (#1392): free_phone of whichever is chosen
    not_in_rig(email, device)     the chosen device says it isn't in the rig: off until the unit is on ANOTHER call
    sharing(unit, now)     Sharing(on, reason, until): a pure read; from being put on a call until back in quarters
    take(fix, by, device)  one fix from that device signed in as `by` -> the position kept, or FixRefused(code, message)
    put(unit, position)    another source's fix (a vendor feed; tests and dev: Cad._feed_position)
    positions()            {unit: position}: what Cad.positions returns
    forget(email)          drop this sign-in's fix now (deactivated, or the tie changed)

The database keeps only: the device's id and the assignment "not in the rig" was said at (operators.rig_phone /
rig_out), which trips home a device ended (meta: unit id -> the clear's time) and when each person last tapped
and the switch was last turned on (TAP_KEY), and that a device was seen at its firehouse and whether it now counts
(AT_KEY: who, device, unit, call, since when, when it left, the tap, whether it counts; kept across a handover,
dropped with the share). Never where anything is.
A fix never moves a unit's status.
"""

from __future__ import annotations

import functools
import json
import threading
from typing import NamedTuple

from sizeup.cad import eta, mapview
from sizeup.cad.store import assumed

SECTION = "rig_location"          # Settings: {"on": true} (the master switch; absent: off)
SOURCE = mapview.RIG_LOGIN        # "rig-login"
PUT_REFUSED = ("removed", "failed", "call_over", "out_of_service")     # the rig didn't go on: no phone is it
RANK = {SOURCE: 0}                # the source order: any other source (a vendor's feed) is above the sign-in's
FEED_RANK = 1

ON_CALL_MAX_S = 6 * 3600.0        # an on-call share ends this long after the unit was put on the call, closed or not
TAKEN_BACK_S = 5 * 60.0           # put on a call and off it this soon, never responding: it had not left, no way back
RETURN_MAX_S = 3600.0             # ... a returning one this long after clearing at most (else the drive home + margin);
                                  # Settings > Dispatch's back_min (settings.py sets it): then at quarters (offcall.py)
MIN_ARRIVAL_S = 2.0               # a unit's fixes are taken at most this often (by when they arrive here)
GOOD_M = 50.0                     # one fix this good at the firehouse is enough (`rig_signs`)
MAX_ACCURACY_M = 100.0            # a fix said to be less accurate than this is refused
JUMP_MS = 60.0                    # farther than this speed allows (plus JUMP_SLACK_M) since the last fix: a jump
JUMP_SLACK_M = 150.0
HOME_FIXES = 2                    # returning: this many fixes in a row at its own station (AT_HOME_KM) and it is in quarters
MAX_DEVICE_ID = 128
EARLY_SLACK_S = 5.0               # a fix counts only from this long after the share started or the last tap: its time is
                                  # worked out from an age, so time on the way here makes it look later than it was
TAP_KEY = "rigs.tap"              # the CAD's meta: operator id -> when their last tap was, and SWITCHED -> when the
SWITCHED = "switch"               # switch was last turned on (times, never a place), so that a hub taking over refuses
                                  # what was taken before them too
HOME_KEY = "rigs.home"            # the CAD's meta: the trips home devices have ended, kept across a restart
AT_KEY = "rigs.at"                # the CAD's meta: unit id -> {who, device, unit, call, at, counts, seen, left, tap},
                                  # never a place
# The firehouse rule (#1384, and #1380's): first guesses, to be set after real calls.
FOLLOW_AT_M = 150.0               # at the firehouse
FOLLOW_AWAY_M = 250.0             # away from it
FOLLOW_FIXES = 2                  # fixes in a row that settle either
FOLLOW_BETWEEN_S = 5.0            # ... their times at least this far apart
FOLLOW_WENT_OUT_S = 180.0         # it left this long before or after the rig went out, at most
FOLLOW_GAP_S = 120.0              # ... and was last seen near at most this long before the first fix away: else when
                                  # it left can't be told
FOLLOW_ON_WAY_S = 2700.0          # (the rest: the rig choice's, follow.py) on the way, from the pick
FOLLOW_PICK_S = 3600.0            # a pick that never reached "in the rig"
FOLLOW_ASK_S = 900.0              # an unanswered question after leaving
FOLLOW_APART_M = 300.0            # two phones in one rig too far apart
FOLLOW_SCENE_M = 500.0            # from the call with the rig on scene
FOLLOW_YES_M = 1000.0             # a yes given before the rig was out: from both its station and the call
FOLLOW_NEAR_M = 15_000.0           # "Responding with the rig" (#1401) and a chief's car (chiefcars.py): a place only
                                   # this near the call, the district or a firehouse of ours
FOLLOW_ANSWER_S = 120.0            # "with the rig": the phone's first place reaches the hub this soon after the tap
FOLLOW_BEFORE_S = 300.0            # "with the rig": seen at its firehouse at most this long before the call came in
FOLLOW_STAYED_S = 180.0            # sent to another call, en route this long and the phone hasn't moved
FOLLOW_MOVED_M = 100.0             # ... this far
MAX_HELD = 500                    # (units x sources: far more than a department has)


class Sharing(NamedTuple):
    on: bool
    reason: str                   # on_call | returning | in_quarters | not_on_call | not_tied | off | not_in_rig
    until: float | None           # epoch s: when it ends by itself (None when off)


class FixRefused(Exception):
    """A fix (or a device's say) not taken. code: not_tied | no_phone | other_phone | wrong_unit | not_sharing |
    bad_fix | too_old | from_the_future | inaccurate | too_often | not_at_station. The message never carries a
    coordinate."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def _jumped(a: dict, b: dict) -> bool:
    """b is farther from a than a rig could have gone between their times (with both fixes' accuracy as slack)."""
    metres = eta.haversine_km([a["lon"], a["lat"]], [b["lon"], b["lat"]]) * 1000.0
    slack = JUMP_SLACK_M + (a.get("accuracy") or 0.0) + (b.get("accuracy") or 0.0)
    return metres > slack + JUMP_MS * max(0.0, b["at"] - a["at"])


def _alone(method):
    """One at a time with the others that hold _home: a tap or a revoke waits for a fix being looked at, so the fix
    can't write back what they drop."""
    @functools.wraps(method)
    def held(self, *a):
        with self._home:
            return method(self, *a)
    return held


def _metres(pos: dict, houses: list) -> float:
    """From the nearest of these [lon, lat]."""
    return min(eta.haversine_km([pos["lon"], pos["lat"]], ll) for ll in houses) * 1000.0


class Departures:
    """A phone at a firehouse, and leaving it (#1384; the rig choice's too, follow.py). The runs of fixes are in memory
    only: a departure this hub didn't see is none. key: whose run this is; who: the (person, device) it must stay."""

    def __init__(self):
        self.first: dict = {}          # key -> (*who, time): the first of a run of fixes at the firehouse
        self.last_near: dict = {}      # ... the latest one near it
        self.away: dict = {}           # ... the first of a run away from it
        self.first_metres: dict = {}   # (time, metres) of that first one away

    def forget(self, key) -> None:
        for runs in (self.first, self.last_near, self.away, self.first_metres):
            runs.pop(key, None)

    def drop(self, whose) -> None:
        for runs in (self.first, self.last_near, self.away):
            for key in [k for k, v in runs.items() if whose(v[:2])]:
                del runs[key]
        for key in [k for k in self.first_metres if k not in self.away]:
            del self.first_metres[key]

    @staticmethod
    def run(runs: dict, key, who: tuple, at: float, not_before: float) -> float | None:
        """One more fix of a run: the run's first time once there are FOLLOW_FIXES (2) of them, else None."""
        first = runs.get(key)
        if (first is None or first[:2] != who or first[2] < not_before
                or at - first[2] > mapview.POSITION_MAX_AGE_S):
            runs[key] = (*who, at)
            return None
        # (the same fix sent again, its age worked out anew, is not a second one)
        return first[2] if at - first[2] >= FOLLOW_BETWEEN_S else None

    def seen(self, key, who: tuple, pos: dict, not_before: float, houses: list) -> float | None:
        """Not seen at the firehouse yet: the time of the first of the fixes there, once that settles it."""
        if _metres(pos, houses) > FOLLOW_AT_M:
            self.first.pop(key, None)
            return None
        first = self.run(self.first, key, who, pos["at"], not_before)
        if first is not None:
            self.first.pop(key, None)
            self.last_near[key] = (*who, pos["at"])
        return first

    def step(self, key, who: tuple, pos: dict, not_before: float, houses: list, mark: dict) -> tuple[dict, bool]:
        """A phone already seen there: (its mark with `seen` and `left` as they now are, is it away)."""
        at, metres = pos["at"], _metres(pos, houses)
        if metres <= FOLLOW_AWAY_M:
            gone = "left" in mark or key in self.away
            self.last_near[key] = (*who, at)
            self.away.pop(key, None)
            if metres <= FOLLOW_AT_M and gone:                  # back: it has not left
                mark = {**{k: v for k, v in mark.items() if k not in ("left", "near")}, "seen": at}
            return mark, False
        left = self.run(self.away, key, who, at, not_before)
        if (begun := self.away.get(key)) and begun[2] == at:
            self.first_metres[key] = (at, metres)                # (where an untimed departure was first seen)
        if left is None:
            return mark, False
        near = self.last_near.get(key)
        if "left" not in mark and near and near[:2] == who and 0 <= left - near[2] <= FOLLOW_GAP_S:
            mark = {**mark, "left": left, "near": near[2]}
        return mark, True

    def seen_now(self, key, who: tuple, at: float) -> None:
        """Seen at the firehouse on one good fix (`rig_signs`): the latest one near it."""
        self.first.pop(key, None)
        self.away.pop(key, None)
        self.last_near[key] = (*who, at)

    @staticmethod
    def counts(mark: dict, went: float | None, radio: float | None = None) -> str | None:
        """THE rule for whether a phone that is away from the firehouse counts as the rig's, and why; None: it doesn't.
        went: when the rig went en route (None: not yet, or not the call to go by). Both ways here start with a phone
        seen at the firehouse (`mark`); another way in belongs here.

        "left_with_it"   the hub's own finding. Only an en route time says (on scene alone doesn't say when it left),
                         read afresh each time: one entered later, and earlier than the phone got there, is late
        "their_word"     their "I'm in the rig" (`tap`)
        "rig_radio"      seen there, gone, and the rig's radio at that moment (`radio`: rigradio.py, #1482)"""
        if (went is not None and "left" in mark and mark.get("seen", went + 1) <= went
                and abs(mark["left"] - went) <= FOLLOW_WENT_OUT_S):
            return "left_with_it"
        if radio is not None and "seen" in mark:
            return "rig_radio"
        return "their_word" if mark.get("tap") else None


class Rigs:
    Refused = FixRefused          # for sizeup/api/v1, which imports nothing of the CAD

    def __init__(self, cad):
        self.cad = cad
        self._home = threading.RLock()                      # the trips ended at home: read, changed, written as one
        self._lock = threading.Lock()                       # the three dicts below; never held over a database read
        # (unit, source) -> (position, the sign-in's email, its device)
        self._held: dict[tuple[str, str], tuple[dict, str, str]] = {}
        self._arrived: dict[str, float] = {}                # unit -> when its last fix arrived (our clock)
        self._jump: dict[str, dict] = {}                    # unit -> a refused jump, waiting for a second to agree
        self._forgot: dict[str, int] = {}                   # email -> how often dropped (a take() under way sees it)
        self._near: dict[tuple, tuple] = {}                 # (unit, email) -> (the clear's time, fixes in a row at its station)
        self._runs = Departures()                           # by unit, who: (email, device)
        self._early: dict[str, tuple] = {}                  # unit -> (email, device, when): at home before the call
        self.choice = None                                  # follow.Follow, with `response_location`
        self.car = None                                     # chiefcars.ChiefCars, with `chief_cars`
        self._done: tuple | None = None                     # (state_rev, {unit id: the clear's time}) as read from meta
        self._epoch = 0                                     # moves with every Settings change (prune): see keep()
        self._rows: tuple | None = None                     # (key, units by name, open incidents, clears, quarters)

    # -- who and when -------------------------------------------------------------------------------------------

    def enabled(self) -> bool:
        return self.cad.settings.section(SECTION).get("on") is True

    def ties(self) -> dict[str, str]:
        """unit -> the sign-in email tied to it: active people with a sign-in only."""
        return {r["rig_unit"]: r["email"] for r in self.cad.store.q(
            "SELECT rig_unit, email FROM operators WHERE rig_unit != '' AND active = 1 AND email != ''")}

    def unit_of(self, email: str) -> str | None:
        email = (email or "").strip().lower()
        if not email:
            return None
        r = self.cad.store.one("SELECT rig_unit FROM operators WHERE email = ? AND active = 1 AND rig_unit != ''", (email,))
        return r["rig_unit"] if r else None

    def _tied(self) -> dict[str, tuple[str, str, str]]:
        """unit -> (email, the chosen device or '', the call "not in the rig" was said on or '')."""
        return {r["rig_unit"]: (r["email"], r["rig_phone"], r["rig_out"]) for r in self.cad.store.q(
            "SELECT rig_unit, email, rig_phone, rig_out FROM operators WHERE rig_unit != '' AND active = 1 AND email != ''")}

    def phone_of(self, unit: str) -> str | None:
        t = self._tied().get(unit)
        return (t[1] or None) if t else None

    def keep(self, unit: str, at: float | None = None) -> str | None:
        """For what is worked out from a fix (routes.py): whose it is while it may be kept, else None. The answer
        changes with another device, a drop, a Settings change and a new assignment, so nothing outlives any of them.
        at: only if the fix of that time is still the one held (a choice changed since it was read: None)."""
        epoch, dropped = self._epoch, dict(self._forgot)          # read first: a change after this shows next time
        t = self._tied().get(unit)
        if (t is None or not t[1] or not self.cad.may_write() or not self.sharing(unit).on
                or not self._counting(unit, t[0], t[1])):
            return None
        if at is not None:
            with self._lock:
                held = self._held.get((unit, SOURCE))
            if held is None or held[0]["at"] != at or held[1:] != t[:2]:
                return None
        r = self.cad.store.one("SELECT MAX(a.id) AS id FROM assignments a JOIN units u ON u.id = a.unit_id "
                               "WHERE u.name = ?", (unit,))
        return f"{epoch} {dropped.get(t[0], 0)} {r['id']} {t[0]} {t[1]}"

    # -- the chosen device --------------------------------------------------------------------------------------

    def _row(self, email: str) -> dict | None:
        email = (email or "").strip().lower()
        return self.cad.store.one("SELECT id, name, email, rig_unit, rig_phone, rig_out FROM operators WHERE email = ? "
                                  "AND active = 1 AND rig_unit != ''", (email,)) if email else None

    def _write(self, row: dict, column: str, value: str, what: str, old: str, new: str, was: str | None = None) -> None:
        """One choice saved and audited (never the device's id). A standby hub: FencedWrite, nothing written."""
        settings, now = self.cad.settings, self.cad.store.clock()
        with self.cad.store.tx() as db:
            done = db.execute(f"UPDATE operators SET {column} = ?, updated_at = ? WHERE id = ?"
                              + (f" AND {column} = ?" if was is not None else ""),
                              (value, now, row["id"], *(() if was is None else (was,)))).rowcount
            if not done:
                return
            settings._audit(db, now, settings.recorded(row["name"], row["email"]), "users",
                            f"{row['name']} ({what})", old, new)

    def _chosen(self, email: str, device: str) -> dict:
        """The tie, when `device` is its chosen one; else FixRefused."""
        row = self._row(email)
        if row is None:
            raise FixRefused("not_tied", "this sign-in is not tied to a unit")
        if not row["rig_phone"]:
            raise FixRefused("no_phone", f"no phone chosen for {row['rig_unit']}")
        if device != row["rig_phone"]:
            raise FixRefused("other_phone", f"another phone stands in for {row['rig_unit']}")
        return row

    @_alone
    def choose_phone(self, email: str, device: str) -> None:
        if not isinstance(device, str) or not 0 < len(device) <= MAX_DEVICE_ID:
            raise ValueError("device: the device's id")
        row = self._row(email)
        if row is None:
            raise FixRefused("not_tied", "this sign-in is not tied to a unit")
        self._tapped(row["id"])                                 # first: no fix gets in between the tap and its time
        if row["rig_phone"] != device:
            self._drop(row["email"])                            # the other phone's place goes first
            self._unmark(row["id"])                             # ... and it must be seen at the firehouse itself
            self._write(row, "rig_phone", device, "rig phone", "chosen" if row["rig_phone"] else "",
                        "another phone" if row["rig_phone"] else "chosen")
        if row["rig_out"]:
            self._write(row, "rig_out", "", "rig sharing", "not in the rig", "on")
        self._said({**row, "rig_phone": device})
        if kept := getattr(self.cad, "manning", None): kept.in_rig(row["id"], row["rig_unit"])  # noqa: E701

    @_alone
    def free_phone(self, email: str, device: str) -> None:
        row = self._row(email)
        if row is None or not device or row["rig_phone"] != device:
            return                                              # another of their devices: the rig's stays
        self._drop(row["email"])
        self._unmark(row["id"])
        self._write(row, "rig_phone", "", "rig phone", "chosen", "", was=device)

    @_alone
    def remove_phone(self, email: str) -> None:
        row = self._row(email)
        if row and row["rig_phone"]:
            self.free_phone(row["email"], row["rig_phone"])

    @_alone
    def not_in_rig(self, email: str, device: str) -> None:
        row = self._chosen(email, device)
        self._drop(row["email"])
        self._unmark(row["id"])
        self._early.pop(row["rig_unit"], None)
        r = self.cad.store.one("SELECT MAX(a.id) AS id FROM assignments a JOIN units u ON u.id = a.unit_id "
                               f"WHERE u.name = ? AND NOT {assumed('a')}", (row["rig_unit"],))
        mark = str(r["id"] or 0)
        if row["rig_out"] != mark:
            self._write(row, "rig_out", mark, "rig sharing", "on", "not in the rig")
        self._tapped(row["id"])
        if kept := getattr(self.cad, "manning", None): kept.not_in(row["id"], row["rig_unit"])  # noqa: E701

    def _taps(self) -> dict[str, float]:
        try:
            return {str(k): float(v) for k, v in json.loads(self.cad.store.meta_get(TAP_KEY) or "{}").items()}
        except (ValueError, TypeError, AttributeError):
            return {}

    def switched_on(self) -> None:
        """Settings is about to turn the switch on: a share of a call already open starts now."""
        self._tapped(SWITCHED)

    def _tapped(self, operator_id: int | str) -> None:
        with self._home:                                    # two taps at once: neither's time is lost
            self.cad.store.meta_put(TAP_KEY, json.dumps({**self._taps(), str(operator_id): self.cad.clock()}))

    def _not_before(self, operator_id: int, unit: str, reason: str, now: float) -> float:
        """The earliest a fix may have been taken: when this share started (the unit was put on the call, or on the one
        it is returning from), the person's last tap or the switch going on, whichever is latest, plus EARLY_SLACK_S."""
        units, _, clears, _ = self._board(now)
        u = units[unit]
        if reason == "on_call":
            # (one the full department rule added: from when something first said it was really on it)
            start = max(u.get("assigned_at") or u.get("status_at") or 0.0, u.get("firm_at") or 0.0)
        else:
            start = clears[u["id"]].get("assigned_at") or clears[u["id"]]["cleared_at"]
        taps = self._taps()
        return max(start or 0.0, taps.get(str(operator_id), 0.0), taps.get(SWITCHED, 0.0)) + EARLY_SLACK_S

    def _moved_on(self, unit_id: int, mark: int) -> bool:
        """Put on another call since that assignment: a newer one, on an incident none of the older ones are on."""
        return self.cad.store.one(
            "SELECT 1 AS x FROM assignments n WHERE n.unit_id = ? AND n.id > ? AND n.incident_id NOT IN "
            f"(SELECT incident_id FROM assignments o WHERE o.unit_id = ? AND o.id <= ?) AND NOT {assumed('n')} LIMIT 1",
            (unit_id, mark, unit_id, mark)) is not None

    def _board(self, now: float) -> tuple[dict, set, dict, dict]:
        """(units by name, the open incidents' ids, each unit's latest clear, when each last reported in quarters):
        read again only when the CAD changed."""
        store = self.cad.store
        q = self.cad.eta.quarters_status
        key = (store.state_rev, int(now // 60), q)
        got = self._rows
        if got is None or got[0] != key:
            since = self.cad.clock() - mapview.RECENT_S
            back = {r["unit_id"]: r["at"] for r in store.q(
                "SELECT unit_id, MAX(at) AS at FROM unit_history h WHERE new_status = ? AND at >= ? AND NOT EXISTS "
                # (not the full department rule taking an unmoved rig off: nobody reported it in quarters)
                "(SELECT 1 FROM full_rigs f JOIN assignments a ON a.id = f.assignment_id WHERE f.taken_at = h.at AND "
                "a.unit_id = h.unit_id) GROUP BY unit_id",
                (q, since))} if q else {}
            got = (key, {u["name"]: u for u in store.units()},
                   {r["id"] for r in store.q("SELECT id FROM incidents WHERE status IN ('queued', 'pending', 'active')")},
                   store.last_clears(since), back)
            self._rows = got
        return got[1:]

    def sharing(self, unit: str, now: float | None = None) -> Sharing:
        """May this unit's device location be used now? On while it is on an open call (ON_CALL_MAX_S at most) and on
        its way back from one, reached or not, until it is in quarters (the status, or its device at its station), the
        drive home plus the return margin, or RETURN_MAX_S after clearing (_way_home_s)."""
        now = self.cad.clock() if now is None else now
        got = self._sharing(unit, now, self.enabled(), self._tied())
        if not got.on and got.reason in ("not_on_call", "in_quarters") and self.choice is not None:
            if refused := self.choice.tied_refused(unit):
                return Sharing(False, refused, None)
            if (pick := self.choice.tied_station(unit)) and not self.choice.done_with(unit, pick["incident"]):
                return Sharing(True, "on_call", pick["acted_at"] + FOLLOW_PICK_S)
            tap = self.choice.tied_tap(unit)           # "Responding with the rig" (#1401): its first place decides
            if tap is not None:
                return Sharing(True, "on_call", tap["acted_at"] + FOLLOW_ANSWER_S)
            if tap := self.choice.tied_waiting(unit):  # ... near, and then the rig's radio (#1656)
                return Sharing(True, "on_call", tap["acted_at"] + FOLLOW_PICK_S)
        return got

    def arrived(self, unit_id: int, cleared_at: float) -> bool:
        """Its device brought it back to its station from that clear: no trip home is left to estimate (Cad.clears)."""
        return self._trips_ended().get(unit_id) == cleared_at

    def _trips_ended(self) -> dict[int, float]:
        store = self.cad.store
        with self._home:
            got, rev = self._done, store.state_rev
            if got is None or got[0] != rev:
                try:
                    doc = {int(k): float(v) for k, v in json.loads(store.meta_get(HOME_KEY) or "{}").items()}
                except (ValueError, TypeError, AttributeError):
                    doc = {}
                got = self._done = (rev, doc)
            return got[1]

    def _sharing(self, unit: str, now: float, on: bool, ties: dict) -> Sharing:
        if not on:
            return Sharing(False, "off", None)
        units, open_ids, clears, back = self._board(now)
        u = units.get(unit)
        if unit not in ties or u is None or mapview.is_placeholder(u, self.cad.lists):
            return Sharing(False, "not_tied", None)
        if self.choice is not None and self.choice.elsewhere(ties[unit][0], u["id"]):
            return Sharing(False, "getting_other", None)
        role = self.cad.lists.role(u["status"])
        out = ties[unit][2]                                 # "not in the rig": off until another call
        if out and not self._moved_on(u["id"], int(out)):
            return Sharing(False, "not_in_rig", None)
        if role == "oos":
            return Sharing(False, "not_on_call", None)
        if u.get("incident_id") in open_ids and role != "free" and not u.get("assumed"):
            since = u.get("assigned_at") or u.get("status_at")
            if since and now < since + ON_CALL_MAX_S:
                return Sharing(True, "on_call", since + ON_CALL_MAX_S)
            return Sharing(False, "not_on_call", None)
        q = self.cad.eta.quarters_status
        in_quarters = role == "free" and bool(q) and u["status"] == q
        if self._is_car(unit):                              # it is with its owner: no way back to show
            return Sharing(False, "in_quarters" if in_quarters else "not_on_call", None)
        clear = clears.get(u["id"])
        if clear is None or role == "onscene":
            return Sharing(False, "in_quarters" if in_quarters else "not_on_call", None)
        # back in quarters: its device said so, or the status has been since it cleared (not the release itself, #453),
        # whatever it says later
        if self.arrived(u["id"], clear["cleared_at"]) or (in_quarters and (not mapview._released_with(u, clear)
                                                                           or self._never_left(u["id"], clear))):
            return Sharing(False, "in_quarters", None)
        if back.get(u["id"], 0) > clear["cleared_at"] + mapview.QUARTERS_GRACE_S:
            return Sharing(False, "in_quarters" if in_quarters else "not_on_call", None)
        on_it = clear["cleared_at"] - (clear.get("assigned_at") or clear["cleared_at"])
        if on_it >= ON_CALL_MAX_S or (clear.get("enroute_at") is None and clear.get("onscene_at") is None
                                      and on_it <= TAKEN_BACK_S):
            # a call nobody closed until long after (its share ended then), or a unit put on it by mistake
            return Sharing(False, "in_quarters" if in_quarters else "not_on_call", None)
        until = clear["cleared_at"] + self._way_home_s(u, clear)
        if now < until:
            return Sharing(True, "returning", until)
        return Sharing(False, "in_quarters" if in_quarters else "not_on_call", None)

    def _away_from(self, u: dict, pos: dict) -> bool:
        """Is this position anywhere but its firehouse (no firehouse set: anywhere)?"""
        home = next((f["ll"] for f in self.cad.firehouses if f["name"] == u.get("station")), None)
        return home is None or eta.haversine_km([pos["lon"], pos["lat"]], home) > mapview.AT_HOME_KM

    def away(self, units: list[dict]) -> set[int]:
        """The units a fresh position has away from their firehouse: no timer puts them in quarters (offcall.py)."""
        pos = self.cad._positions(self.cad.clock())
        return {u["id"] for u in units if u["name"] in pos and self._away_from(u, pos[u["name"]])}

    def _never_left(self, unit_id: int, clear: dict) -> bool:
        """At quarters from a release itself, not a person's word: a release says so for a rig that never went (#1655)."""
        return (clear.get("enroute_at") is None and clear.get("onscene_at") is None
                and not self.cad.store.status_by_hand(unit_id))

    def _is_car(self, unit: str) -> bool:
        return self.car is not None and self.car.is_car(unit)

    def _close_by(self, unit_id: int, pos: dict) -> bool:
        """A chief's car: is this place within FOLLOW_NEAR_M of the call it is on, or of a firehouse of ours."""
        r = self.cad.store.one("SELECT i.lat, i.lon FROM assignments a JOIN incidents i ON i.id = a.incident_id WHERE "
                               "a.unit_id = ? AND a.cleared_at IS NULL ORDER BY a.id DESC LIMIT 1", (unit_id,))
        near = [f["ll"] for f in self.cad.firehouses]
        if r and r["lat"] is not None and r["lon"] is not None:
            near.append([r["lon"], r["lat"]])
        return bool(near) and _metres(pos, near) <= FOLLOW_NEAR_M

    def _way_home_s(self, unit: dict, clear: dict) -> float:
        """How long after clearing it may still be on its way back: the drive home plus the return margin (mapview's),
        RETURN_MAX_S at most; RETURN_MAX_S where there is no drive to estimate (it never reached the call, the call has
        no map point, or it has no home station)."""
        home = next((f["ll"] for f in self.cad.firehouses if f["name"] == unit.get("station")), None)
        if clear.get("onscene_at") is None or clear.get("lat") is None or clear.get("lon") is None or home is None:
            return RETURN_MAX_S
        return min(eta.return_window_s([clear["lon"], clear["lat"]], home, self.cad.eta), RETURN_MAX_S)

    # -- seen at the firehouse (#1384) --------------------------------------------------------------------------

    def _marks(self) -> dict:
        try:
            doc = json.loads(self.cad.store.meta_get(AT_KEY) or "{}")
            return doc if isinstance(doc, dict) else {}
        except (ValueError, TypeError):
            return {}

    def _mark_put(self, unit_id: int, mark: dict | None) -> None:
        if not self.cad.may_write():
            return
        with self._home:
            doc = self._marks()
            if mark is None and str(unit_id) not in doc:
                return
            doc.pop(str(unit_id), None)
            if mark is not None:
                doc[str(unit_id)] = mark
            self.cad.store.meta_put(AT_KEY, json.dumps(doc))

    def _unmark(self, operator_id: int) -> None:
        for unit_id, mark in self._marks().items():
            if isinstance(mark, dict) and mark.get("who") == operator_id:
                self._mark_put(int(unit_id), None)

    def _mark(self, unit: str, operator_id: int, device: str) -> dict | None:
        """This device's mark for the unit, while the share it was made in goes on; else None (anything that can't be
        told: None)."""
        u = self._board(self.cad.clock())[0].get(unit)
        mark = self._marks().get(str(u["id"])) if u else None
        try:
            if (mark["who"], mark["device"], mark["unit"]) != (operator_id, device, unit):
                return None
            if mark["at"] < self._taps().get(SWITCHED, 0.0) or not self._unbroken(u, float(mark["at"])):
                return None
        except (KeyError, TypeError, ValueError):
            return None
        return mark

    def _unbroken(self, u: dict, since: float) -> bool:
        """Has the unit's share gone on without a break since then? Read from the CAD, so that an end nobody was
        looking at (no fix in between, a handover) is still one. Whether it is on now is sharing()'s."""
        rows = self.cad.store.q(
            "SELECT a.assigned_at, a.enroute_at, a.onscene_at, a.cleared_at, i.lat, i.lon FROM assignments a "
            "JOIN incidents i ON i.id = a.incident_id WHERE a.unit_id = ? AND (a.cleared_at IS NULL OR a.cleared_at >= ?) "
            f"AND NOT {assumed('a')} ORDER BY a.assigned_at, a.id", (u["id"], since - RETURN_MAX_S))
        if not rows or rows[0]["assigned_at"] > since:
            return False
        clears = [r["cleared_at"] for r in rows if r["cleared_at"] is not None]
        for a, b in zip(rows, rows[1:] + [None]):
            end = a["cleared_at"]
            if (end if end is not None else self.cad.clock()) - a["assigned_at"] >= ON_CALL_MAX_S:
                return False
            if b is None or b["assigned_at"] <= since or end is None or b["assigned_at"] <= end:
                continue
            unmoved = (a["enroute_at"] is None and a["onscene_at"] is None and end - a["assigned_at"] <= TAKEN_BACK_S)
            if unmoved or b["assigned_at"] - end >= self._way_home_s(u, a):
                return False                                    # it was home (or never left) before the next call
        q = self.cad.eta.quarters_status
        for r in self.cad.store.q(
                "SELECT new_status, at FROM unit_history h WHERE unit_id = ? AND at > ? AND NOT EXISTS (SELECT 1 FROM "
                "full_rigs f JOIN assignments a ON a.id = f.assignment_id WHERE f.taken_at = h.at AND "
                "a.unit_id = h.unit_id)", (u["id"], since)):
            if self.cad.lists.role(r["new_status"]) == "oos":
                return False
            if q and r["new_status"] == q and not any(abs(r["at"] - c) <= mapview.QUARTERS_GRACE_S for c in clears):
                return False                                    # reported back in quarters
        return True

    def _counting(self, unit: str, email: str, device: str) -> bool:
        if self._is_car(unit):                              # no firehouse rule (#1384): their yes is what counts
            return self.car.allowed(email, device)
        row = self._row(email)
        mark = self._mark(unit, row["id"], device) if row else None
        return bool(mark and mark.get("counts") is True)

    def on_call(self, unit: str) -> str | None:
        """The call a unit is on now, for its phone's position answer (#1401); one only assumed doesn't count."""
        r = self.cad.store.one(
            "SELECT a.incident_id FROM assignments a JOIN units u ON u.id = a.unit_id WHERE u.name = ? AND "
            f"a.cleared_at IS NULL AND NOT {assumed('a')} ORDER BY a.assigned_at DESC, a.id DESC LIMIT 1", (unit,))
        return None if r is None else str(r["incident_id"])

    def _assignment(self, unit_id: int) -> dict | None:
        """The one it is on, else the one it is coming back from; `out`: when it went en route, else on scene."""
        r = self.cad.store.one(
            "SELECT a.incident_id, a.assigned_at, a.enroute_at, a.onscene_at FROM assignments a WHERE a.unit_id = ? "
            f"AND NOT {assumed('a')} ORDER BY a.cleared_at IS NULL DESC, a.assigned_at DESC, a.id DESC LIMIT 1",
            (unit_id,))
        if r is None:
            return None
        return {**r, "out": r["enroute_at"] if r["enroute_at"] is not None else r["onscene_at"]}

    def _arrive(self, unit: str, row: dict, pos: dict, not_before: float, now: float, signs: list) -> bool:
        """Does the chosen device stand for the unit with this fix? Follows it from the firehouse until it does."""
        u = self._board(now)[0][unit]
        mark = self._mark(unit, row["id"], row["rig_phone"])
        if mark and mark.get("counts") is True:
            return True
        a = self._assignment(u["id"])
        who = (row["email"], row["rig_phone"])
        houses = [f["ll"] for f in self.cad.firehouses if not u.get("station") or f["name"] == u["station"]]
        pick = self.choice.tied_station(unit) if self.choice is not None else None
        good = bool(pick and houses) and _metres(pos, houses) <= FOLLOW_AT_M and pos.get("accuracy", 0.0) <= GOOD_M
        gone = bool(houses) and _metres(pos, houses) > FOLLOW_AWAY_M
        if a is None or (pick and a["incident_id"] not in self.choice._family(pick["incident"])):
            if good:                                            # not on the call yet: only that it was there
                self._early[unit] = (*who, pos["at"], pick["acted_at"])
            if gone:                                            # left before it was on the call
                self._early.pop(unit, None)
            return False
        if mark and mark.get("disputed"):                  # out until they say yes; unanswered, until another call
            if a["assigned_at"] == (mark.get("on") or mark.get("call")) or now - mark["asked"] <= FOLLOW_ASK_S:
                return False
            mark = None
        if mark and mark.get("call") != a["assigned_at"]:       # another call before it ever counted
            mark = None
        if not houses:
            return False
        if mark and mark.get("unseen") and good and not mark.get("tap"):      # seen there after all
            mark = None
        if mark is None and pick:                               # `rig_signs`: one good fix, or what stands for it
            early = self._early.get(unit)
            if not (early and early[:2] == who and early[3] == pick["acted_at"]
                    and 0 <= pos["at"] - early[2] <= FOLLOW_PICK_S):
                early = None
            if gone:                                            # used now or never
                self._early.pop(unit, None)
            seen = pos["at"] if good else early[2] if early else None
            if seen is not None:
                self._runs.seen_now(unit, who, seen)
            elif self.choice.duty_at(pick["person"], houses, pos):     # no fix near it: the departure is untimed
                seen = pos["at"]
                self._runs.forget(unit)
            if seen is not None:
                mark = {"who": row["id"], "device": row["rig_phone"], "unit": unit, "call": a["assigned_at"],
                        "at": now, "counts": False, "seen": seen}
                self._mark_put(u["id"], mark)
                if good:
                    return False
            elif self.choice.unseen(unit, a, who, pos, houses):
                self._mark_put(u["id"], {"who": row["id"], "device": row["rig_phone"], "unit": unit,
                                         "call": a["assigned_at"], "at": now, "counts": False, "gone": True,
                                         "unseen": True})
                return False
        if mark is None:
            self._mark_put(u["id"], None)                       # (an ended share's, or an earlier call's)
            self._runs.last_near.pop(unit, None)
            self._runs.away.pop(unit, None)
            first = self._runs.seen(unit, who, pos, not_before, houses)
            if first is not None:
                self._mark_put(u["id"], {"who": row["id"], "device": row["rig_phone"], "unit": unit,
                                         "call": a["assigned_at"], "at": now, "counts": False, "seen": first})
            return False
        now_mark, away = self._runs.step(unit, who, pos, not_before, houses, mark)
        if self.choice is not None and self.choice.signs:       # said to the app as `left`, as for a picked rig
            if away:
                now_mark = {**now_mark, "gone": True}
            elif _metres(pos, houses) <= FOLLOW_AT_M:
                now_mark = {k: v for k, v in now_mark.items() if k != "gone"}
        if now_mark != mark:
            self._mark_put(u["id"], now_mark)
        radio = None
        if pick and away:
            now_mark, radio = self.choice.signs_of(unit, now_mark, who, self._runs, pos, houses, unit, a,
                                                   (str(row["id"]), u["id"]))
        elif pick and "away_at" in now_mark and _metres(pos, houses) <= FOLLOW_AT_M:
            now_mark = {k: v for k, v in now_mark.items() if k != "away_at"}
        why = self._runs.counts(now_mark, a["enroute_at"] if a["out"] is not None else None, radio) if away else None
        if why == "their_word" and a["out"] is None:
            why = None                                          # a yes is kept until the rig is responding
        elif why == "their_word" and pick and now_mark.get("kept") and a["out"] - now_mark["went"] > FOLLOW_ASK_S:
            why = None                                          # ... if that is soon after leaving: ask again
            now_mark = {**{k: v for k, v in now_mark.items() if k not in ("tap", "kept", "went")}, "reask": now}
        if now_mark != mark:
            self._mark_put(u["id"], now_mark)
        if why is None:
            return False
        if why == "rig_radio":
            signs.append((a["incident_id"], u["id"], now_mark["left" if "left" in now_mark else "away_at"], str(row["id"])))
        self._mark_put(u["id"], {**now_mark, "counts": True, "why": why})
        return True

    def _apart(self, unit: str, row: dict, pos: dict, not_before: float, now: float) -> None:
        """A tied phone that counts, found apart from its rig: its place stops feeding the rig, and it is asked."""
        u = self._board(now)[0][unit]
        mark = self._mark(unit, row["id"], row["rig_phone"])
        if not mark or mark.get("counts") is not True:
            return
        new = self.choice.tied_apart(row, u, mark, pos, not_before)
        if new == mark:
            return
        self._mark_put(u["id"], new)
        if not new["counts"]:
            with self._lock:
                self._held.pop((unit, SOURCE), None)

    def _said(self, row: dict) -> None:
        """The person's tap on their chosen phone: their word, when the phone was seen at the firehouse and the rig is
        out. (At any other time it says nothing.)"""
        unit = row["rig_unit"]
        u = self._board(self.cad.clock())[0].get(unit)
        mark = self._mark(unit, row["id"], row["rig_phone"]) if u else None
        a = self._assignment(u["id"]) if mark else None
        if mark and mark.get("disputed"):                  # "Still in <rig>?": yes. Not asked for this again
            kept = {k: v for k, v in mark.items() if k not in ("disputed", "asked", "unanswered")}
            self._mark_put(u["id"], {**kept, "counts": True, "tap": True, "ok": [*mark.get("ok", []), mark["disputed"]]})
        elif a and mark.get("call") == a["assigned_at"] and (a["out"] is not None or self.choice is not None
                                                             and self.choice.tied_station(unit)):
            kept = {} if a["out"] is not None else {"kept": True, "went": mark.get("left", mark.get("away_at",
                                                                                    self.cad.clock()))}
            self._mark_put(u["id"], {**mark, "tap": True, **kept})

    # -- fixes in -----------------------------------------------------------------------------------------------

    def take(self, fix: dict, by: str, device: str) -> dict:
        """One fix {unit?, lat, lon, at (epoch s), heading?, speed?, accuracy? (metres)} from the device signed in as
        `by` (a verified email), `device` its id (the chosen one) -> the position kept {lat, lon, at, source, heading?, speed?, accuracy?}."""
        now = self.cad.clock()
        email = (by or "").strip().lower()
        forgot = self._forgot.get(email, 0)
        row = self._chosen(email, device)
        unit = row["rig_unit"]
        if not isinstance(fix, dict):
            raise FixRefused("bad_fix", "a fix is an object")
        if fix.get("unit") not in (None, unit):
            raise FixRefused("wrong_unit", f"this sign-in is tied to {unit}")
        share = self.sharing(unit, now)
        if not share.on or not self.cad.may_write():        # a fenced (standby) task takes nothing
            raise FixRefused("not_sharing", f"{unit} is not sharing its location ({share.reason})")
        pos = self._clean(fix, unit, now)
        car = self._is_car(unit)
        if not car and self.choice is not None:
            u = self._board(now)[0].get(unit)
            if u is not None:
                self.choice.sighted((str(row["id"]), device), u, pos)
        with_rig = None if car or self.choice is None else self.choice.tied_tap(unit)
        if with_rig is not None and not self._counting(unit, email, device):
            not_before = self._with_rig(row, device, with_rig, pos)
            share = self.sharing(unit, now)
        else:
            not_before = self._not_before(row["id"], unit, share.reason, now)
        if car:
            if not self.car.allowed(email, device):
                raise FixRefused("off", f"{unit}: this phone has not been allowed to share its location")
            not_before = max(not_before, self.car.allowed_since(email, device) + EARLY_SLACK_S)
        if pos["at"] < not_before:
            self._proof(unit, row, pos)
            raise FixRefused("too_old", "taken before this sharing began")
        signs: list = []
        if not car and self.choice is not None:                 # (written here: nothing is under _home)
            self.choice.tied_came(unit, pos)
        with self._home:                                        # (_alone: from the look to the mark's write)
            if self._forgot.get(email, 0) != forgot:
                raise FixRefused("not_sharing", f"{unit} is not sharing its location")
            row = self._chosen(email, device)                   # as they are now: a tap may have just gone by
            if not self.sharing(unit, now).on:
                raise FixRefused("not_sharing", f"{unit} is not sharing its location")
            if car:
                counts = self._close_by(self._board(now)[0][unit]["id"], pos)
                if not counts:                              # not shown, the place before it neither
                    with self._lock:
                        self._held.pop((unit, SOURCE), None)
                    raise FixRefused("not_at_station", f"{unit}: too far from the call and the district to show")
            else:
                if self.choice is not None and self.choice.following:
                    self._apart(unit, row, pos, not_before, now)
                counts = self._arrive(unit, row, pos, not_before, now, signs)
        for found in signs:                                     # (no lock of ours held: the CAD's are taken)
            self.choice.step_status(*found)
        if not counts:                                          # nothing but the mark changes: it ends no trip either
            raise FixRefused("not_at_station", f"{unit}: this phone has not been at the firehouse on this call yet")
        with self._lock:
            if self._forgot.get(email, 0) != forgot:        # its device was revoked while this was being checked
                raise FixRefused("not_sharing", f"{unit} is not sharing its location")
            last = self._arrived.get(unit)
            if last is not None and 0 <= now - last < MIN_ARRIVAL_S:
                raise FixRefused("too_often", f"at most one fix every {MIN_ARRIVAL_S:g} s")
            held = self._held.get((unit, SOURCE))
            prior = held[0] if held and held[1:] == (email, device) and now - held[0]["at"] <= mapview.POSITION_MAX_AGE_S else None
            if prior and pos["at"] <= prior["at"]:
                raise FixRefused("too_old", "older than the fix already here")
            self._arrived[unit] = now
            if prior and _jumped(prior, pos):
                # one wild fix is refused; a second that agrees with it means the one kept was the wrong one
                seen = self._jump.get(unit)
                if seen is None or pos["at"] <= seen["at"] or _jumped(seen, pos):
                    self._jump[unit] = pos
                    raise FixRefused("bad_fix", "too far from the last fix for the time between them")
            self._jump.pop(unit, None)
            self._held[(unit, SOURCE)] = (pos, email, device)
        if share.reason == "returning":
            self._at_home(unit, email, pos, now)
        else:
            self._left_station(unit)
        return dict(pos)

    def _with_rig(self, row: dict, device: str, tap: dict, pos: dict) -> float:
        """The first place after a tied person's "Responding with the rig": near, and the phone waits for the rig's
        radio (rig_in). -> the earliest this fix may have been taken."""
        taps = self._taps()
        not_before = max(tap["acted_at"], taps.get(str(row["id"]), 0.0), taps.get(SWITCHED, 0.0)) + EARLY_SLACK_S
        if pos["at"] < not_before:
            return not_before
        unit, uid = row["rig_unit"], tap["unit_id"]
        key = (tap["person"], device)
        if not self.choice.waiting(key, uid, tap["acted_at"]):
            if not self.choice.near(pos, tap["incident"]):
                self._mark_put(uid, {"who": row["id"], "device": device, "unit": unit, "counts": False,
                                     "refused": "too_far", "tap": tap["acted_at"], "at": self.cad.clock()})
                return not_before
            self.choice.wait(key, uid, tap["acted_at"])
        self.rig_in(row, device, tap)
        return not_before

    def rig_in(self, row: dict, device: str, tap: dict) -> None:
        """Once the rig's radio has been heard (#1656): the waiting tied phone is the rig, which goes on the call if
        nobody has put it there."""
        unit, uid = row["rig_unit"], tap["unit_id"]
        key = (tap["person"], device)
        if self.choice.apart(key, uid, tap["acted_at"]) or self.choice.radio_for(tap["incident"], uid, unit, tap["acted_at"]) is None:
            return
        if not self.choice.was_there(key, uid, tap["incident"]):     # their word and the radio: the rig, not the phone
            self.choice.set_apart(key, tap["acted_at"])
            if self.choice.put_on is not None:
                self.choice.put_on(tap["person"], uid, tap["incident"])
            self.choice.paired(key, tap["acted_at"])
            return

        def mark() -> None:
            a = self._assignment(uid)
            self._mark_put(uid, {"who": row["id"], "device": device, "unit": unit, "counts": True, "why": "their_word",
                                 "call": a["assigned_at"] if a else None, "at": self.cad.clock()})
        mark()
        if self.choice.put_on is not None:
            why = self.choice.put_on(tap["person"], uid, tap["incident"])
            if why == "busy":                           # out on another call: not served, and they are asked
                a = self._assignment(uid)
                at = a["assigned_at"] if a else None
                self._mark_put(uid, {"who": row["id"], "device": device, "unit": unit, "counts": False, "call": at,
                                     "disputed": f"busy:{at}", "asked": self.cad.clock(), "tap": tap["acted_at"],
                                     "at": self.cad.clock()})
            elif why in PUT_REFUSED:
                # not on the call: this phone is not the rig, and its place is never served as the rig's
                self._mark_put(uid, {"who": row["id"], "device": device, "unit": unit, "counts": False,
                                     "refused": "not_on_call", "tap": tap["acted_at"], "at": self.cad.clock()})
            else:
                mark()                                  # (as the board has it now)
        self.choice.paired((tap["person"], device), tap["acted_at"])

    def _proof(self, unit: str, row: dict, pos: dict) -> None:
        """The phone's last known place, taken before this sharing began (`rig_signs`): that it was at the rig's
        firehouse, and nothing else."""
        u = self._board(self.cad.clock())[0].get(unit)
        pick = self.choice.tied_station(unit) if u is not None and self.choice is not None else None
        if pick is None or pos.get("accuracy", 0.0) > GOOD_M:
            return
        houses = [f["ll"] for f in self.cad.firehouses if not u.get("station") or f["name"] == u["station"]]
        if houses and _metres(pos, houses) <= FOLLOW_AT_M:
            self._early[unit] = (row["email"], row["rig_phone"], pos["at"], pick["acted_at"])

    def _left_station(self, unit: str) -> None:
        for key in [k for k in self._near if k[0] == unit]:
            del self._near[key]

    def _at_home(self, unit: str, email: str, pos: dict, now: float) -> None:
        """A device at its own station is in quarters, whatever the status says: on the way back, HOME_FIXES in a row
        there end that trip (one wild fix doesn't). Never on an open call. No home station: the time cap stands."""
        units, _, clears, _ = self._board(now)
        u = units[unit]
        clear = clears.get(u["id"])
        home = next((f["ll"] for f in self.cad.firehouses if f["name"] == u.get("station")), None)
        if not clear or home is None or eta.haversine_km([pos["lon"], pos["lat"]], home) > mapview.AT_HOME_KM:
            self._near.pop((unit, email), None)
            return
        was = self._near.get((unit, email))                 # per phone: two in one rig may take turns
        n = was[1] + 1 if was and was[0] == clear["cleared_at"] else 1
        self._near[unit, email] = (clear["cleared_at"], n)
        if n < HOME_FIXES:
            return
        with self._home:                                    # two rigs home at once: neither's mark is lost
            self._done = None
            ended = dict(self._trips_ended())
            ended[u["id"]] = clear["cleared_at"]
            self.cad.store.meta_put(HOME_KEY, json.dumps(ended))
            self._done = None
        with self._lock:
            self._held.pop((unit, SOURCE), None)
            self._left_station(unit)
        self._mark_put(u["id"], None)
        raise FixRefused("not_sharing", f"{unit} is not sharing its location (in_quarters)")

    def _clean(self, fix: dict, unit: str, now: float) -> dict:
        raw = {k: fix.get(k) for k in ("lat", "lon", "at")}
        try:
            _, pos = mapview.ingest(dict(raw, unit=unit, source=SOURCE))
        except ValueError as e:
            raise FixRefused("bad_fix", str(e)) from None
        if pos["at"] - now > mapview.POSITION_FUTURE_S:
            raise FixRefused("from_the_future", "the fix's time is ahead of the hub's: check the device's clock")
        if now - pos["at"] > mapview.POSITION_MAX_AGE_S:
            raise FixRefused("too_old", "the fix is too old (or the device's clock is behind)")
        acc = fix.get("accuracy")
        if acc is not None:
            if not mapview._num(acc) or acc < 0:            # iOS: a negative accuracy is no location at all
                raise FixRefused("bad_fix", "accuracy: metres, 0 or more")
            if acc > MAX_ACCURACY_M:
                raise FixRefused("inaccurate", f"accuracy worse than {MAX_ACCURACY_M:g} m")
            pos["accuracy"] = float(acc)
        pos["at"] = min(pos["at"], now)                     # a clock a little ahead: never fresher than now
        # an iPhone says -1 for an unknown course or speed: dropped, not the fix
        for k, hi in (("heading", 360), ("speed", mapview.MAX_SPEED_MS)):
            v = fix.get(k)
            if mapview._num(v) and 0 <= v <= hi:
                pos[k] = float(v)
        return pos

    def put(self, unit: str, position: dict) -> None:
        """Another source's latest fix for a unit (mapview.ingest's position). The sign-in's own go through take()."""
        source = position.get("source") or ""
        if source == SOURCE:
            raise ValueError("rig-login fixes come through take()")
        with self._lock:
            if (unit, source) in self._held or len(self._held) < MAX_HELD:
                self._held[(unit, source)] = (dict(position), "", "")

    # -- fixes out ----------------------------------------------------------------------------------------------

    def positions(self) -> dict[str, dict]:
        """unit -> its position: a fresh fix over a stale one, then the source order, then the newest. A fix that has
        aged out, or a sign-in's whose switch, tie or sharing is gone, is forgotten here."""
        chosen = self.choice.positions() if self.choice is not None else {}
        if not self._held:
            return chosen
        now = self.cad.clock()
        with self._lock:
            held = list(self._held.items())
        if any(source == SOURCE for (_, source), _ in held):
            on, ties, leader = self.enabled(), self._tied(), self.cad.may_write()
        best: dict[str, tuple] = {}
        gone = []
        for key, value in held:
            (unit, source), (pos, email, device) = key, value
            if now - pos["at"] > mapview.POSITION_MAX_AGE_S or (source == SOURCE and not (
                    leader and ties.get(unit, ("", ""))[:2] == (email, device) and self._sharing(unit, now, on, ties).on
                    and self._counting(unit, email, device))):
                gone.append((key, value))
                continue
            order = (not mapview.stale_position(pos, now), RANK.get(source, FEED_RANK), pos["at"])
            if unit not in best or order > best[unit][0]:
                best[unit] = (order, {k: v for k, v in pos.items() if k != "accuracy"})
        if gone:
            with self._lock:
                for key, value in gone:
                    if self._held.get(key) is value:        # (not one taken since)
                        del self._held[key]
                        self.cad.livespots.forget(key[0])       # where it was drawn goes with the fix (#1661)
                        if key[1] == SOURCE:
                            self._jump.pop(key[0], None)
        return {**chosen, **{unit: pos for unit, (_, pos) in best.items()}}

    def prune(self) -> None:
        """A Settings change (the switch, a tie, a person): what may no longer be shared goes now."""
        self._rows, self._done = None, None
        self._epoch += 1
        self.positions()

    @_alone
    def forget(self, email: str) -> None:
        email = (email or "").strip().lower()
        self._drop(email)
        r = self.cad.store.one("SELECT id FROM operators WHERE email = ?", (email,)) if email else None
        if r:
            self._unmark(r["id"])

    def _drop(self, email: str) -> None:
        if not email:
            return
        with self._lock:
            self._forgot[email] = self._forgot.get(email, 0) + 1
            for key in [k for k, v in self._held.items() if v[1] == email]:
                del self._held[key]
                self.cad.livespots.forget(key[0])
                self._jump.pop(key[0], None)
                self._near.pop((key[0], email), None)
            self._runs.drop(lambda who: who[0] == email)
            for unit in [u for u, v in list(self._early.items()) if v[0] == email]:
                self._early.pop(unit, None)
