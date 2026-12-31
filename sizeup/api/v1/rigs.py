"""/api/v1 rig location from a phone (#1285, docs/mobile-api.md section 6.1), behind the `rigs` feature. The rules are
sizeup/cad/rigs.py's: who is tied to which unit, the one chosen phone, when it shares and which fix is taken. This only
translates. The person and the device are the signed-in device's, never a body's, and a body is never logged.

A standby hub (a handover) answers a write with 503 before the rules are asked: they would refuse the fix as "not
sharing", which tells a phone to stop, and it must simply send the next one."""
from __future__ import annotations

import json
import math

from .errors import error

MAX_BODY = 4096
MAX_FIXES = 10
MAX_AGE_S = 3600.0
EVERY_S = 5                       # send no oftener than this while moving
NOT_THIS_PHONE = ("not_tied", "no_phone", "other_phone", "off")
# name: (least, most, whether every fix has it); a negative heading or speed is "unknown" and the module drops it
FIX_FIELDS = {"lat": (-90, 90, True), "lon": (-180, 180, True), "age_s": (0, MAX_AGE_S, True),
              "heading": (-math.inf, 360, False), "speed": (-math.inf, 100, False), "accuracy": (0, math.inf, False)}


class _Bad(Exception):
    pass


def _body(ctx, only: str, also: tuple = ()):
    """The value of `only`; with `also`, a tuple: that and each of those, None where left out."""
    raw = ctx.read(MAX_BODY) if ctx.read is not None else None
    if raw is None:
        raise _Bad(f"a body of at most {MAX_BODY} bytes, with its Content-Length")
    try:
        obj = json.loads(raw)
    except (ValueError, RecursionError):
        obj = None
    if not isinstance(obj, dict) or only not in obj or set(obj) - {only, *also}:
        raise _Bad(f"a JSON object with `{only}` and nothing else")
    return (obj[only], *(obj.get(k) for k in also)) if also else obj[only]


def _number(v, least: float, most: float) -> bool:
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return False
    try:
        return math.isfinite(v) and least <= v <= most
    except OverflowError:                      # a whole number too large to be a float
        return False


def _newest(fixes) -> dict:
    if not isinstance(fixes, list) or not 0 < len(fixes) <= MAX_FIXES:
        raise _Bad(f"fixes: a list of 1 to {MAX_FIXES}")
    for f in fixes:
        if not isinstance(f, dict) or set(f) - set(FIX_FIELDS):
            raise _Bad("a fix: lat, lon, age_s and optionally heading, speed, accuracy")
        for name, (least, most, needed) in FIX_FIELDS.items():
            if (needed or name in f) and not _number(f.get(name), least, most):
                raise _Bad(f"a fix's {name} is missing or out of range")
    return min(fixes, key=lambda f: f["age_s"])


def my_rig(reads, principal) -> dict | None:
    """MyRig: the signed-in person's unit and whether to share; for a person tied to none, the rig they picked while
    that is shared (#1380); else None."""
    rigs = reads.rigs()
    code = rigs.unit_of(principal.email)
    chosen = reads.follow(principal.email)
    if chosen and (not code or chosen[0].over_tie(chosen[1], principal.device)):
        return chosen[0].my_rig(chosen[1], principal.device)
    unit = next((u for _, u in reads.units_all() if u["name"] == code), None) if code else None
    if unit is None:
        return None
    share, phone = rigs.sharing(code), rigs.phone_of(code)
    on, reason = share.on, share.reason
    if on and chosen and chosen[0].car_tie(chosen[1]) and chosen[0].sharing_of(chosen[1], principal.device) != "on":
        on, reason = False, "off"                  # a chief's car: only with their yes on this phone
    more = chosen[0].tied_state(code, principal.email, principal.device) if chosen else {}    # (#1482)
    own = chosen[0].own_car(chosen[1], principal.device) if chosen else None     # (on the way in their own car)
    if own:
        on, reason = True, reason if on else "on_call"
    if chosen and chosen[0].following:             # (#1401: a tie is told its call and asked as a pick is)
        if call := rigs.on_call(code):
            more["incident_id"] = call
        if on and phone == principal.device and chosen[0].tied_asks(code):
            more["ask"] = True
    if chosen and chosen[0].tied_waits(chosen[1], principal.device, code):
        more["waits"] = "radio"
    if own:
        more = {**more, **own, "incident_id": more.get("incident_id", own["incident_id"])}
    if chosen and chosen[0].sharing_is_own_car(chosen[1], principal.device):
        more["sharing_own_car"] = True
    return {"unit_id": unit["id"], "name": code, "share": on,
            "this_phone": None if not phone else phone == principal.device, "reason": reason, **more}


def _result(reads, unit: str | None, share: bool, kept: bool, reason: str) -> tuple:
    unit_id = next((u["id"] for _, u in reads.units_all() if u["name"] == unit), None)
    out = {"share": share, "unit_id": unit_id, "kept": kept, "reason": reason, "server_time": reads.clock()}
    if share:
        out["every_s"] = EVERY_S
    return 200, out


def _on_call(reads, rigs, email: str, unit: str | None) -> dict:
    """{incident_id} with `rig_follow` (#1401): which call the unit is on now; {} otherwise."""
    chosen = reads.follow(email)
    if unit is None or chosen is None or not chosen[0].following:
        return {}
    return {"incident_id": rigs.on_call(unit)}


def _handover():
    return error(503, "updating", "the hub is handing over: try again", 2)


def _handler(fn):
    def handle(ctx):
        if ctx.reads is None or ctx.reads.rigs() is None:
            return error(503, "unavailable", "rig location is not set up on this hub", 30)
        try:
            return fn(ctx, ctx.reads, ctx.reads.rigs())
        except _Bad as e:
            return error(400, "bad_request", str(e))
    return handle


@_handler
def put_position(ctx, reads, rigs):
    fix = dict(_newest(_body(ctx, "fixes")))
    if not reads.leads():
        return _handover()
    email, device = ctx.principal.email, ctx.principal.device
    unit = rigs.unit_of(email)
    fix["at"] = reads.clock() - fix.pop("age_s")
    chosen = reads.follow(email)
    if unit is None or chosen and chosen[0].over_tie(chosen[1], device):
        if chosen is None:
            return _result(reads, None, False, False, "not_tied")
        got = chosen[0].take(chosen[1], device, fix)
        status, out = _result(reads, got["unit"], got["share"], got["kept"], got["reason"])
        return status, {**out, **_on_call(reads, rigs, email, got["unit"]),
                        **({k: got[k] for k in ("phase", "yes_kept") if k in got}),
                        **({"ask": True} if got.get("ask") else {})}
    try:
        rigs.take(fix, email, device)
        kept = True
    except rigs.Refused as e:
        if e.code in NOT_THIS_PHONE:
            return _result(reads, unit, False, False, e.code)
        if not reads.leads():                  # it was handed over while this one was being looked at
            return _handover()
        kept = False
    share = rigs.sharing(unit)
    own = chosen[0].own_take(chosen[1], device, fix) if chosen else None
    status, out = _result(reads, unit, share.on or own is not None, kept, share.reason if share.on or own is None
                          else "on_call")
    asked = share.on and chosen is not None and chosen[0].following and chosen[0].tied_asks(unit)
    state = chosen[0].tied_state(unit, email, device) if chosen else {}
    return status, {**out, **_on_call(reads, rigs, email, unit), **({"ask": True} if asked else {}), **state,
                    **({"own_car": own["own_car"]} if own and "own_car" in own else {})}


@_handler
def put_phone(ctx, reads, rigs):
    in_rig = _body(ctx, "in_rig")
    if not isinstance(in_rig, bool):
        raise _Bad("in_rig: true or false")
    if not reads.leads():
        return _handover()
    chosen = reads.follow(ctx.principal.email)
    if chosen and (rigs.unit_of(ctx.principal.email) is None or chosen[0].over_tie(chosen[1], ctx.principal.device)):
        chosen[0].say(chosen[1], ctx.principal.device, in_rig)
        return 200, {"my_rig": my_rig(reads, ctx.principal), "server_time": reads.clock()}
    try:
        (rigs.choose_phone if in_rig else rigs.not_in_rig)(ctx.principal.email, ctx.principal.device)
        if (service := reads.responders()) is not None:        # (who of the answers is `crew`, #1678)
            if not in_rig:
                service.responders.tie_not_in(service.person(ctx.principal.email), rigs.unit_of(ctx.principal.email))
            service.responders.moved()
        if not in_rig and chosen:
            chosen[0].tied_out(ctx.principal.email, rigs.unit_of(ctx.principal.email))
    except rigs.Refused:
        pass                                   # not allowed now: nothing changed, and the answer shows how it is
    return 200, {"my_rig": my_rig(reads, ctx.principal), "server_time": reads.clock()}


@_handler
def put_sharing(ctx, reads, rigs):
    """My yes or no to sharing my location while responding (#1380)."""
    on, version = _body(ctx, "on", ("version",))
    if not isinstance(on, bool):
        raise _Bad("on: true or false")
    if version is not None and not (type(version) is int and 1 <= version <= 1000):
        raise _Bad("version: a whole number, 1 or more")
    if not reads.leads():
        return _handover()
    chosen = reads.follow(ctx.principal.email)
    if chosen is None:
        return error(503, "unavailable", "location from the rig choice is not set up on this hub", 30)
    follow, person = chosen
    follow.consent(person, ctx.principal.device, on, version or 1)
    if on and follow.car_tie(person) and rigs.unit_of(ctx.principal.email) and \
            not rigs.phone_of(rigs.unit_of(ctx.principal.email)):
        try:                                   # their yes also makes this the car's phone, when none is chosen
            rigs.choose_phone(ctx.principal.email, ctx.principal.device)
        except rigs.Refused:
            pass
    said = follow.sharing_of(person, ctx.principal.device)
    return 200, {"rig_sharing": said, **({"version": follow.wording(person, ctx.principal.device)} if said == "on" else {}),
                 "my_rig": my_rig(reads, ctx.principal), "server_time": reads.clock()}


@_handler
def delete_phone(ctx, reads, rigs):
    """Stop using a phone for my rig (#1392): whichever of the person's phones is chosen, from any of them."""
    if not reads.leads():
        return _handover()
    rigs.remove_phone(ctx.principal.email)
    return 200, {"my_rig": my_rig(reads, ctx.principal), "server_time": reads.clock()}


@_handler
def get_places(ctx, reads, rigs):
    return reads.rig_places(ctx.headers)
