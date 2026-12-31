"""/api/v1 responder status and duty (#567, docs/mobile-api.md section 10.3), behind the `responders` feature. The
rules are sizeup/responders.py's; this only translates: the person and the device are the signed-in device's (never a
body's), one method is called, `server_time` and `rev` are added.

ResponderService also keeps that module's one requirement: settle() right after calls change, on the leader. It runs on
a thread of its own that looks at the CAD's change counter, so no CAD write waits for it or fails with it."""
from __future__ import annotations

import functools
import json
import re
import threading
import time
from typing import Callable

from sizeup.responders import RESPONDING_S, Inactive, Invalid, NoSuchCall, ResponderError, Responders  # noqa: F401

from .errors import error
from .paging import answer
from .rev import rev_of

SETTLE_EVERY_S = 0.5             # how soon after a CAD change settle() runs
SWEEP_EVERY_S = 3600.0           # history older than a year goes
RECONCILE_EVERY_S = 10.0         # automatic duty: how soon an arrival's 5 minutes are seen
RECONCILE_MIN_S = 3.0            # ... and no oftener than this, however often calls change
MAX_BODY = 1024
CONSOLE_FRESH_S = 5.0            # the console's answer is made again this long after, though nothing changed (expiry)
CONSOLE_CALLS = 200              # open calls looked at, newest first
IID = re.compile(r"[0-9]{1,12}")
CONSOLE_DEVICE = "console"       # the device an acknowledgement made on the web console is stored under


class ResponderService:
    def __init__(self, responders: Responders, cad, leader: Callable[[], bool], log: Callable[[str], None] = print,
                 clock: Callable[[], float] = time.monotonic):
        self.responders, self.cad, self.leader, self.log, self.clock = responders, cad, leader, log, clock
        self._settled = None             # the CAD rev settle() last saw
        self._swept = None
        self._reconciled = None          # (when, the CAD rev)
        self.consoled = True             # False: a hub with `area` alone, whose console shows nothing of this
        self.cars = None                 # chiefcars.ChiefCars, with `chief_cars`
        self.manning = None              # manning.Manning, with `manning`
        self.shows_area: Callable[[], bool] = lambda: False      # the `area` flag, with its store
        self._failed = ""                # said once, until it works again
        self._console: tuple[tuple, dict] | None = None      # (what it was made from, the console's answer)
        self._acks: tuple[list, int, dict] | None = None     # (the incidents and ack_rev it was made from, notice_acks)

    def person(self, email: str) -> str:
        """The signed-in person as the module knows them (operators.id)."""
        row = self.cad.settings.known_person(email)
        if row is None:
            raise Inactive("this account is not active")
        return str(row["id"])

    def named_rigs(self, iid: int, before: float) -> set[int]:
        """The units a person's own answer on this call named, tapped before `before` (a page's split: those stay)."""
        out = set()
        for r in self.responders._rows("SELECT body FROM responder_changes WHERE applied = 1 AND thing = ? AND "
                                       "acted_at < ?", (f"call:{iid}", before)):
            body = json.loads(r[0])
            unit = str((body.get("rig") or {}).get("id") or "")
            if body.get("status") == "responding" and not body.get("by_hub") and unit.isdigit():
                out.add(int(unit))
        return out

    def rigs_moved(self, was: int, to: int, units: list[int]) -> bool:
        """Rigs that left one call for another with a page (#1665): the answers with them go along. Taken in the order
        of each person's first pick of that rig on the old call, written as the moved answer's `rig_at` (the first
        driver to name a rig is its driver). Somebody at the firehouse for it goes too (on the way to the scene once
        it is out); somebody who arrived at the scene, or said "Not in the rig", stays. A call they answered by hand
        keeps that answer. Safe to run again. -> False: not this task's to do (not the leader)."""
        if not self.leader():
            return False
        follow = getattr(self.cad, "follow", None)
        if follow is not None:
            follow.follow_rigs()                      # first: a phone in the rig moves with its share, as ever
        r, ids = self.responders, {str(u) for u in units}
        cards = sorted({was, *r.calls.family(was)[1]})
        marks = ",".join("?" * len(cards))
        tables = {x[0] for x in r._rows("SELECT name FROM sqlite_master WHERE type = 'table'")}
        out = {(x[0], str(x[1])) for t in ("responder_follow_no", "responder_tie_out") if t in tables
               for x in r._rows(f"SELECT person, unit FROM {t} WHERE incident IN ({marks})", cards)}
        picks: dict[str, tuple[float, str]] = {}
        for person, at, text in r._rows(
                f"SELECT person, acted_at, body FROM responder_changes WHERE thing IN ({marks}) ORDER BY acted_at, id",
                [f"call:{c}" for c in cards]):
            unit = str((json.loads(text).get("rig") or {}).get("id"))
            if unit in ids:
                picks.setdefault(person, (at, unit))
        old, new = r.standing(was), r.standing(to)
        rigs_out = {str(x["unit_id"]) for x in self.cad.store.q(
            "SELECT unit_id FROM assignments WHERE incident_id = ? AND cleared_at IS NULL AND (enroute_at IS NOT NULL "
            "OR onscene_at IS NOT NULL)", (to,))}

        def of(answer, unit):
            body = answer["body"] if answer else {}
            return body if str((body.get("rig") or {}).get("id")) == unit else None

        for person, (at, unit) in picks.items():
            if (person, unit) in out:
                continue
            body, got = of(old.get(person), unit), of(new.get(person), unit)
            followed = got is not None and got.get("by_hub") and not got.get("rig_at")
            if followed:                               # moved by the phone in the rig: its time of pick with it
                r.hub_answer(person, to, got["rig"], rig_at=at, as_was=got)
            if body is None:
                continue
            station = body.get("status") == "arrived" and body.get("to") == "station"
            if body.get("status") != "responding" and not station:
                continue
            if not followed:
                goes = {**body, "eta_at": None}
                if station and unit in rigs_out:
                    goes = {"status": "responding", "to": "scene", "eta_at": None, "rig": body["rig"]}
                r.hub_answer(person, to, body["rig"], rig_at=at, as_was=goes)
            r.hub_leave(person, was, unit, arrived=False, station=True)     # after: never on neither call
        return True

    def console(self, asked: int | None = None) -> dict:
        """GET /api/cad/responders (sizeup/cad/api.py): the answers to the open calls (and `asked`, a closed one being
        looked at) and who is on duty, names (with profiles on, their company, rank and quals: #1342) and no person or
        device id, no email. With `area` on, who is in the area and not on duty, by the same names and nothing else
        (#1602). Made once for every console until an answer, duty or the area changes, the CAD's rev moves or
        CONSOLE_FRESH_S passes."""
        r = self.responders
        area = self.shows_area()
        key = (self.cad.store.rev, r.version(), int(r.clock() // CONSOLE_FRESH_S),
               None if self.manning is None else self.manning.version, r.area_stamp() if area else None)
        kept = self._console
        if kept is None or kept[0] != key:
            ids = [x["id"] for x in self.cad.store.q(
                "SELECT id FROM incidents WHERE status NOT IN ('closed', 'dismissed') ORDER BY id DESC LIMIT ?",
                (CONSOLE_CALLS,))]
            duty = [{**_name(x["person"]), "place": x["place"]["name"] if x["place"] else None,
                     "since": x["since"], "until": x["until"]} for x in r.on_duty()[0]]
            manned = {} if self.manning is None else {"manning": self.manning.console()}
            near = {"area": [_name(p) for p in r.in_area_off_duty()]} if area else {}
            kept = self._console = (key, {"duty": duty, "calls": _shown(r.glance(ids)), **manned, **near})
        out = kept[1]
        if asked is not None and str(asked) not in out["calls"]:
            out = {**out, "calls": {**out["calls"], **_shown(r.glance([asked]))}}
        return out

    def console_acknowledge(self, email: str, iid: int) -> dict:
        """POST /api/cad/notice/<id>/acknowledge (sizeup/cad/api.py): the signed-in person's own, stored as the app's is,
        so it holds on their phones too. The seq is the time: the console keeps none to retry with."""
        return self.responders.acknowledge(self.person(email), CONSOLE_DEVICE, iid,
                                           {"seq": time.time_ns() // 1000, "age_s": 0}, self.cad.store.notice(iid))

    def notice_acks(self, incidents: list[dict]) -> dict:
        """The console state's `notice_acks` (#1349): {incident id: [{person, name, callsign, at}], earliest first} of the
        notices among `incidents`. The same object until the incidents or an acknowledgement change."""
        rev = self.responders.ack_rev
        kept = self._acks
        if kept is None or kept[0] is not incidents or kept[1] != rev:
            got = self.responders.acknowledged([i["id"] for i in incidents if i.get("notice")])
            out = {str(iid): [{"person": x["person"]["id"], **_name(x["person"]), "at": x["at"]} for x in rows]
                   for iid, rows in got.items()}
            kept = self._acks = (incidents, rev, out)
        return kept[2]

    def turn(self) -> None:
        """One look: settle() if the CAD changed since the last, now and then the sweep, then the area's. Never raises,
        and one that fails holds up none before it: the area's store is last."""
        try:
            if not self.leader():
                self._settled = None     # a task that takes over settles at once
                return
        except Exception:  # noqa: BLE001
            return
        failed = ""
        for step in (self._settle, self._sweep, self._follow, self._splits, self._cars, self.responders.work_out_circles,
                     self._reconcile, self._manning):
            try:
                step()
            except Exception as e:  # noqa: BLE001 - the class only: tried again at the next turn
                failed = type(e).__name__
                if failed != self._failed:
                    self.log(f"responders: {failed}")
        self._failed = failed

    def _settle(self) -> None:
        rev = self.cad.store.rev
        if rev != self._settled:
            self.responders.settle()
            self._settled = rev

    def _follow(self) -> None:
        follow = getattr(self.cad, "follow", None)
        if follow is not None:
            follow.turn()

    def _cars(self) -> None:
        if self.cars is not None:
            self.cars.turn()

    def _manning(self) -> None:
        if self.manning is not None:
            self.manning.turn()

    def my_unit(self, person: str, iid: int) -> dict:
        """{my_unit} where there is one (#1422); {} otherwise, and on any fault: it never costs the answer."""
        if self.cars is None:
            return {}
        try:
            mine = self.cars.my_unit(person, iid)
        except Exception as e:  # noqa: BLE001
            self.log(f"responders: my unit: {type(e).__name__}")
            return {}
        return {} if mine is None else {"my_unit": mine}

    def _splits(self) -> None:
        self.cad.finish_splits()                  # (a page split's answers still owed)

    def _sweep(self) -> None:
        now = self.clock()
        if self._swept is None or now - self._swept >= SWEEP_EVERY_S:
            self._swept = now
            self.responders.sweep()

    def _reconcile(self) -> None:
        now, rev = self.clock(), self.cad.store.rev
        since = None if self._reconciled is None else now - self._reconciled[0]
        if since is None or since >= RECONCILE_EVERY_S or (rev != self._reconciled[1] and since >= RECONCILE_MIN_S):
            self._reconciled = (now, rev)
            self.responders.reconcile()

    def run(self, stop: threading.Event) -> None:
        while not stop.wait(SETTLE_EVERY_S):
            self.turn()


def _name(person: dict) -> dict:
    """Who, for the console: the titles as CadPeople put them on /api/v1's Person (only with profiles on)."""
    return {"name": person["name"], "callsign": person["callsign"] or "",
            **{k: person[k] for k in ("company", "rank", "quals", "primary_unit") if k in person}}


def _shown(calls: dict) -> dict:
    """Responders.glance() as the console gets it."""
    return {str(iid): {"counts": c["counts"], "items": [
        {**_name(x["person"]), "status": x["status"], "to": x["to"], "eta_at": x["eta_at"], "at": x["updated_at"],
         "station": (x.get("place") or {}).get("name"), "rig": (x.get("rig") or {}).get("name")}
        for x in c["items"]]} for iid, c in calls.items()}


def _handler(fn):
    """fn(ctx, service, person, device) with the module's refusals as v1's errors."""
    @functools.wraps(fn)
    def handle(ctx):
        service = ctx.reads.responders() if ctx.reads is not None else None
        if service is None:
            return error(503, "unavailable", "responder status is not set up on this hub", 30)
        try:
            return fn(ctx, service, service.person(ctx.principal.email), ctx.principal.device)
        except ResponderError as e:
            return error(e.status, e.code, str(e), getattr(e, "retry_after_s", 30) if e.status == 503 else None)
    return handle


def _incident(ctx) -> int:
    if not IID.fullmatch(ctx.params["id"]):
        raise NoSuchCall("no such incident")
    return int(ctx.params["id"])


def _body(ctx):
    raw = ctx.read(MAX_BODY) if ctx.read is not None else None
    if raw is None:                                  # no length, or over the cap
        raise Invalid(f"a body of at most {MAX_BODY} bytes, with its Content-Length")
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        raise Invalid("a JSON object") from None


def _list(ctx, obj: dict) -> tuple:
    rev = rev_of(obj)                                # (all but the time of asking)
    return answer(ctx.headers, {**obj, "server_time": time.time(), "rev": rev}, rev)


def _auto_answers(ctx) -> bool:
    return ctx.features.get("auto_answers") is True


@_handler
def get_responders(ctx, service, person, device):
    iid = _incident(ctx)
    out = service.responders.responders(iid, person, device, _auto_answers(ctx))
    return _list(ctx, {**out, **service.my_unit(person, iid)})


@_handler
def put_response(ctx, service, person, device):
    iid = _incident(ctx)
    out = service.responders.set_response(person, device, iid, _body(ctx), _auto_answers(ctx))
    follow = getattr(service.cad, "follow", None)
    if follow is not None:
        try:
            mine = follow.my_rig(person, device) or follow.my_tied_rig(person, device)
            if mine and mine["share"] and mine["incident_id"] == str(iid):
                out = {**out, "my_rig": mine}            # so the app starts while it is still open (#1380)
        except Exception as e:  # noqa: BLE001 - the rig's part never costs the answer
            service.log(f"responders: my rig: {type(e).__name__}")
    return 200, {**out, **service.my_unit(person, iid), "server_time": time.time()}


@_handler
def put_acknowledgement(ctx, service, person, device):
    iid = _incident(ctx)
    out = service.responders.acknowledge(person, device, iid, _body(ctx), service.cad.store.notice(iid))
    return 200, {**out, "server_time": time.time()}


@_handler
def get_duty(ctx, service, person, device):
    return _list(ctx, service.responders.duty(person, device))


@_handler
def put_duty(ctx, service, person, device):
    out = service.responders.set_duty(person, device, _body(ctx))
    return 200, {**out, "server_time": time.time()}


@_handler
def get_area(ctx, service, person, device):
    return _list(ctx, service.responders.area(person, device))


@_handler
def put_area_sharing(ctx, service, person, device):
    out = service.responders.set_sharing(person, device, _body(ctx))
    return 200, {**out, "server_time": time.time()}


@_handler
def put_area(ctx, service, person, device):
    out = service.responders.report_area(person, device, _body(ctx))
    return 200, {**out, "server_time": time.time()}
