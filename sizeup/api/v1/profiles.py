"""GET and PUT /api/v1/me/profile (#1273, docs/mobile-api.md section 10.5), behind the `profiles` feature. The person is
the signed-in device's, never a body's, and their company is all they write; the rest is the admins' (Settings > Users).
This module imports no database: the reads and the write are sizeup/cad/settings.py's app_* methods."""
from __future__ import annotations

import json
import math

from .errors import error
from .paging import answer
from .rev import rev_of

MAX_BODY = 1024
ID_MAX = 40


def _view(settings, email: str) -> dict | None:
    out = settings.app_profile(email)
    return None if out is None else {**out, "rev": rev_of(out)}


def _gone() -> tuple:
    return error(403, "user_inactive", "this account is no longer active")


def _handler(fn):
    def handle(ctx):
        settings = ctx.reads.profiles() if ctx.reads is not None else None
        if settings is None:
            return error(404, "not_found", "no such endpoint")
        return fn(ctx, settings)
    handle.__name__, handle.__doc__ = fn.__name__, fn.__doc__
    return handle


@_handler
def get_profile(ctx, settings):
    out = _view(settings, ctx.principal.email)
    return _gone() if out is None else answer(ctx.headers, out, out["rev"])


@_handler
def put_profile(ctx, settings):
    raw = ctx.read(MAX_BODY) if ctx.read is not None else None
    try:
        body = json.loads(raw) if raw is not None else None
    except (ValueError, RecursionError):
        body = None
    company = body.get("company", False) if isinstance(body, dict) else False
    if company is not None and not (isinstance(company, str) and len(company) <= ID_MAX):
        return error(400, "bad_request", "body: {company: an id from companies, or null}")
    done = settings.app_set_company(ctx.principal.email, company or "")
    if done is False:
        return error(422, "unknown_company", "no such company")
    if done is not None and done is not True:
        return error(429, "rate_limited", "too many changes of company today: try again later", math.ceil(done))
    out = _view(settings, ctx.principal.email) if done else None
    return _gone() if out is None else (200, out)
