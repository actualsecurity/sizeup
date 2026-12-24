"""The app's push routes (#563, docs/mobile-api.md section 4.3): /api/v1/me/push, /me/push-choices and
/me/push-tests/{key}. The phone is the bearer token's device and the person is the token's: no id is sent, so nobody
can act for another. This module imports no database: the service is sizeup/push/service.py."""
from __future__ import annotations

import json

from sizeup import rbac
from sizeup.push import service as svc

MAX_BODY = 4096


def _err(status: int, code: str, message: str) -> tuple[int, dict]:
    return status, {"error": {"code": code, "message": message}}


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
        return _err(e.status, e.code, e.message)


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


def put_test(ctx):
    def act(s, device, email):
        st = s.standing(email)          # (checked here too: not only by the route's role)
        if not (st["active"] and rbac.reaches(st["may"], "app")):
            raise svc.PushError(403, "forbidden", "app admins only")
        key = ctx.params.get("key", "")
        level = _body(ctx, {"level"})["level"]
        if not svc.KEY.fullmatch(key) or level not in ("critical", "ordinary"):
            raise svc.PushError(400, "bad_request", "key: 8 to 36 letters, digits, -; level: critical or ordinary")
        return 200, s.send_test(key, device, email, level)
    return _answer(ctx, act)
