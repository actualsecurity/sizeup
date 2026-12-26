"""The app's incoming-page routes (#1229, docs/mobile-api.md section 4.1): /api/v1/incoming-page and
/me/incoming-pages/{key} (its cancellation, its details). The person is the token's: no id is sent, so nobody can act for another. This module imports
no database: the service is sizeup/incoming.py, asked of the Reads facade."""
from __future__ import annotations

import json
import re

from .errors import error
from .paging import answer
from .rev import rev_of

MAX_BODY = 1024
KEY = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _service(ctx):
    return ctx.reads.incoming_pages() if ctx.reads is not None else None


def _unavailable():
    return error(503, "unavailable", "no pre-alerts on this hub", 60)


def _stamp(svc, obj: dict) -> dict:
    return {**obj, "server_time": svc.pa.clock()}


def get_pages(ctx):
    svc = _service(ctx)
    if svc is None:
        return _unavailable()
    obj = svc.listing(ctx.principal.email)
    rev = rev_of(obj)
    return answer(ctx.headers, {**_stamp(svc, obj), "rev": rev}, rev)


def _body(ctx, keys: set[str]) -> dict | None:
    """The JSON object sent, with no key but these, and `type` and `note` text when there; else None."""
    raw = ctx.read(MAX_BODY) if ctx.read is not None else None
    if raw is None:                                  # no length, or over the cap
        return None
    try:
        body = json.loads(raw or b"")
    except ValueError:
        return None
    if not isinstance(body, dict) or set(body) - keys or any(
            not isinstance(body.get(k), (str, type(None))) for k in ("type", "note")):
        return None
    return body


def _said(body: dict) -> tuple[str, str]:
    return body.get("type") or "", body.get("note") or ""


def put_page(ctx):
    svc = _service(ctx)
    if svc is None:
        return _unavailable()
    key = ctx.params.get("key", "")
    body = _body(ctx, {"age_s", "another_call", "type", "note"})
    age = body.get("age_s") if body is not None else None
    if (not KEY.fullmatch(key) or body is None
            or isinstance(age, bool) or not isinstance(age, (int, float)) or not 0 <= age <= 1e9      # (nan, 10**400)
            or not isinstance(body.get("another_call", False), bool)):
        return error(400, "bad_request", f"a UUID key and {{age_s, another_call?, type?, note?}}, at most {MAX_BODY} bytes, "
                     "with its Content-Length")
    try:
        return 200, _stamp(svc, svc.raise_page(ctx.principal.email, key, float(age), body.get("another_call", False),
                                               *_said(body)))
    except Exception as e:  # noqa: BLE001 - only the service's own refusals carry a status
        if not hasattr(e, "status"):
            raise
        return error(e.status, e.code, e.message)


def put_details(ctx):
    svc = _service(ctx)
    if svc is None:
        return _unavailable()
    key, body = ctx.params.get("key", ""), _body(ctx, {"type", "note"})
    if not KEY.fullmatch(key) or body is None:
        return error(400, "bad_request", f"a UUID key and {{type?, note?}}, at most {MAX_BODY} bytes, with its "
                     "Content-Length")
    try:
        return 200, _stamp(svc, svc.describe(ctx.principal.email, key, *_said(body)))
    except Exception as e:  # noqa: BLE001 - only the service's own refusals carry a status
        if not hasattr(e, "status"):
            raise
        return error(e.status, e.code, e.message)


def put_cancellation(ctx):
    svc = _service(ctx)
    if svc is None:
        return _unavailable()
    key = ctx.params.get("key", "")
    if not KEY.fullmatch(key):
        return error(400, "bad_request", "key: a UUID")
    return 200, _stamp(svc, svc.cancel(ctx.principal.email, key))
