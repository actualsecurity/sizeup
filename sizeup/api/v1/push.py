"""The app's push routes (#563, docs/mobile-api.md section 4.3): /api/v1/me/push, /me/push-choices,
/me/push-tests/{key} and /me/alert-times (#1431). The phone is the bearer token's device and the person is the token's: no id is sent, so nobody
can act for another. This module imports no database: the service is sizeup/push/service.py."""
from __future__ import annotations

import json
import math

from sizeup.push import service as svc

MAX_BODY = 4096
MAX_TIMES = 8192                   # (20 alert times of the longest push_id are 4.4 KB)
ITEM_KEYS = {"push_id", "rev", "sent_at", "received_at", "delivered_at"}       # (and maybe received_by, whatever it says)
MAX_ITEMS = 20


def _err(status: int, code: str, message: str, retry_after: int | None = None) -> tuple[int, dict]:
    wait = {} if retry_after is None else {"retry_after_s": retry_after}
    return status, {"error": {"code": code, "message": message, **wait}}


def _body(ctx, keys: set, most: int = MAX_BODY) -> dict:
    """The request body, a JSON object with exactly these keys. PushError otherwise."""
    raw = ctx.read(most) if ctx.read is not None else b""
    if raw is None:
        raise svc.PushError(413, "body_too_large", f"the body is over {most} bytes")
    try:
        d = json.loads(raw or b"")
    except ValueError:
        d = None
    if not isinstance(d, dict) or set(d) != keys:
        raise svc.PushError(400, "bad_request", "body: an object with " + ", ".join(sorted(keys)))
    return d


def _answer(ctx, act):
    """act(service, device, email), with push's errors in v1's envelope."""
    service = svc.installed()
    if service is None:
        return _err(503, "push_unavailable", "push is not set up on this hub")
    try:
        return act(service, ctx.principal.device, ctx.principal.email)
    except svc.PushError as e:
        return _err(e.status, e.code, e.message, e.retry_after)


def get_push(ctx):
    return _answer(ctx, lambda s, device, email: (200, s.state(device, email)))


def put_push(ctx):
    def act(s, device, email):
        d = _body(ctx, {"token", "environment", "notifications", "critical"})
        if not isinstance(d["token"], str) or not svc.TOKEN.fullmatch(d["token"]):
            raise svc.PushError(400, "bad_request", "token: the APNs device token, hexadecimal")
        for key, allowed in (("environment", svc.ENVIRONMENTS), ("notifications", svc.NOTIFICATIONS),
                             ("critical", svc.CRITICAL_STATES)):
            if d[key] not in allowed:
                raise svc.PushError(400, "bad_request", f"{key}: one of {', '.join(allowed)}")
        s.register(device, email, d["environment"], d["token"], d["notifications"], d["critical"])
        return 200, s.state(device, email)
    return _answer(ctx, act)


def delete_push(ctx):
    def act(s, device, email):
        s.unregister(device)
        return 200, s.state(device, email)
    return _answer(ctx, act)


def put_choices(ctx):
    def act(s, device, email):
        s.set_choices(email, _body(ctx, set(svc.KINDS)))
        return 200, s.state(device, email)
    return _answer(ctx, act)


def put_test(ctx):               # (app admins: the route's role, enforced by handler.py)
    def act(s, device, email):
        key = ctx.params.get("key", "")
        level = _body(ctx, {"level"})["level"]
        if not svc.KEY.fullmatch(key) or level not in ("critical", "ordinary"):
            raise svc.PushError(400, "bad_request", "key: 8 to 36 letters, digits, -; level: critical or ordinary")
        return 200, s.send_test(key, device, email, level)
    return _answer(ctx, act)


def _number(v) -> bool:
    """A JSON number we can reckon with: not true or false, not NaN or Infinity, nor past any time there is."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) <= 1e15 and math.isfinite(v)


def _text(v, most: int) -> bool:
    try:
        return isinstance(v, str) and len(v) <= most and v.encode() is not None
    except UnicodeEncodeError:                 # a lone surrogate
        return False


def _item(it) -> bool:
    """AlertTimesWrite's item."""
    return (isinstance(it, dict) and set(it) - {"received_by"} == ITEM_KEYS and _text(it["push_id"], 64)
            and isinstance(it["rev"], int) and not isinstance(it["rev"], bool) and 1 <= it["rev"] <= 1e15
            and _number(it["sent_at"]) and all(it[k] is None or _number(it[k]) for k in ("received_at", "delivered_at")))


def put_alert_times(ctx):
    def act(s, device, email):
        d = _body(ctx, {"clock_offset", "items"}, MAX_TIMES)
        items = d["items"]
        if not (_number(d["clock_offset"]) and isinstance(items, list) and 1 <= len(items) <= MAX_ITEMS
                and all(map(_item, items))):
            raise svc.PushError(400, "bad_request", f"clock_offset: a number; items: 1 to {MAX_ITEMS}, each with "
                                + ", ".join(sorted(ITEM_KEYS)))
        s.take_times(device, d["clock_offset"], items)
        return 204, None
    return _answer(ctx, act)
