"""The app's push routes (#563, docs/mobile-api.md section 4.3): /api/v1/me/push, /me/push-choices,
/me/push-tests/{key}, /me/alert-times (#1431),
/me/card and /me/card-start (the lock screen card's tokens). The phone is the bearer token's device and the person is the token's: no id is sent, so nobody
can act for another. This module imports no database: the service is sizeup/push/service.py."""
from __future__ import annotations

import json
import math

from sizeup.push import service as svc

MAX_BODY = 4096                    # (20 alert times of the longest push_id fit)
ITEM_KEYS = {"push_id", "rev", "sent_at", "received_at", "delivered_at"}
MAX_ITEMS = 20


def _err(status: int, code: str, message: str, retry_after: int | None = None) -> tuple[int, dict]:
    wait = {} if retry_after is None else {"retry_after_s": retry_after}
    return status, {"error": {"code": code, "message": message, **wait}}


def _body(ctx, keys: set) -> dict:
    """The request body, a JSON object with exactly these keys. PushError otherwise."""
    raw = ctx.read(MAX_BODY) if ctx.read is not None else b""
    if raw is None:
        raise svc.PushError(413, "body_too_large", f"the body is over {MAX_BODY} bytes")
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


# The lock screen card's tokens (`live_card`, `live_card_start`). Secrets: taken, never answered and never logged.

def _card_token(d: dict) -> None:
    if not isinstance(d["token"], str) or not svc.CARD_TOKEN.fullmatch(d["token"]):
        raise svc.PushError(400, "bad_request", "token: the ActivityKit push token, hexadecimal")
    if d["environment"] not in svc.ENVIRONMENTS:
        raise svc.PushError(400, "bad_request", f"environment: one of {', '.join(svc.ENVIRONMENTS)}")


MAX_SEQ = 2 ** 53                  # (a phone may count in milliseconds)


def _seq(v) -> int:
    if not (isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= MAX_SEQ):
        raise svc.PushError(400, "bad_request", "seq: this phone's counter, one higher for every change")
    return v


def _activity(v) -> str:
    if not isinstance(v, str) or not svc.ACTIVITY.fullmatch(v):
        raise svc.PushError(400, "bad_request", "activity_id: the Live Activity's id")
    return v


def _asked(ctx, name: str) -> str:
    return (ctx.query.get(name) or [""])[0]


def _asked_seq(ctx) -> int:
    v = _asked(ctx, "seq")
    return _seq(int(v) if v.isascii() and v.isdigit() and len(v) <= 16 else None)


def put_card(ctx):
    def act(s, device, email):
        d = _body(ctx, {"token", "environment", "activity_id", "incident", "seq"})
        _card_token(d)
        if not (isinstance(d["incident"], int) and not isinstance(d["incident"], bool) and 1 <= d["incident"] <= 1e15):
            raise svc.PushError(400, "bad_request", "incident: the id of the call the card was started for")
        s.keep_card(device, "card", d["environment"], d["token"], _seq(d["seq"]), _activity(d["activity_id"]),
                    d["incident"])
        return 204, None
    return _answer(ctx, act)


def put_card_start(ctx):
    def act(s, device, email):
        d = _body(ctx, {"token", "environment", "seq"})
        _card_token(d)
        s.keep_card(device, "start", d["environment"], d["token"], _seq(d["seq"]))
        return 204, None
    return _answer(ctx, act)


def delete_card(ctx):
    def act(s, device, email):
        s.drop_card(device, "card", _asked_seq(ctx), _activity(_asked(ctx, "activity_id")))
        return 204, None
    return _answer(ctx, act)


def delete_card_start(ctx):
    def act(s, device, email):
        s.drop_card(device, "start", _asked_seq(ctx))
        return 204, None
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
    return (isinstance(it, dict) and set(it) == ITEM_KEYS and _text(it["push_id"], 64)
            and isinstance(it["rev"], int) and not isinstance(it["rev"], bool) and 1 <= it["rev"] <= 1e15
            and _number(it["sent_at"]) and all(it[k] is None or _number(it[k]) for k in ("received_at", "delivered_at")))


def put_alert_times(ctx):
    def act(s, device, email):
        d = _body(ctx, {"clock_offset", "items"})
        items = d["items"]
        if not (_number(d["clock_offset"]) and isinstance(items, list) and 1 <= len(items) <= MAX_ITEMS
                and all(map(_item, items))):
            raise svc.PushError(400, "bad_request", f"clock_offset: a number; items: 1 to {MAX_ITEMS}, each with "
                                + ", ".join(sorted(ITEM_KEYS)))
        s.take_times(device, d["clock_offset"], items)
        return 204, None
    return _answer(ctx, act)
