"""The routes of site information from the app (#1327): /api/v1/site and the writes under /api/v1/me/. Who may, what is
checked and what is stored is the CAD's (sizeup/cad/siteinfo.py, asked of the Reads facade); this module imports no
database. An upload's body is read here, to a file as it arrives, after everything that can be refused has been."""
from __future__ import annotations

import json
import re
import tempfile

from . import paging
from .errors import error
from .rev import rev_of

MAX_BODY = 4096
VERSION = re.compile(r"[0-9]{1,9}")


def _refused(e: Exception) -> tuple:
    """The answer for the service's refusal; anything else is raised on (the handler's 500)."""
    if not hasattr(e, "status"):
        raise e
    return error(e.status, e.code, e.message, e.retry, extra=e.extra)


def _run(ctx, fn) -> tuple:
    svc = ctx.reads.site() if ctx.reads is not None else None
    if svc is None:
        return error(503, "unavailable", "no CAD on this hub", 60)
    try:
        out = fn(svc)
    except Exception as e:  # noqa: BLE001 - only the service's own refusals carry a status
        return _refused(e)
    return 200, {**out, "server_time": svc.cad.clock()}


def _json(ctx):
    raw = ctx.read(MAX_BODY) if ctx.read is not None else None
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def get_site(ctx):
    place, lat, lon = (paging.one(ctx.query, k) for k in ("place", "lat", "lon"))
    res = _run(ctx, lambda s: s.get(ctx.principal, place, lat, lon))
    if len(res) != 2:
        return res
    obj = res[1]
    rev = rev_of({k: v for k, v in obj.items() if k != "server_time"})
    return paging.answer(ctx.headers, {**obj, "rev": rev}, rev)


def put_point(ctx):
    return _run(ctx, lambda s: s.add_point(ctx.principal, ctx.params["key"], _json(ctx)))


def put_point_change(ctx):
    return _run(ctx, lambda s: s.change_point(ctx.principal, ctx.params["id"], _json(ctx)))


def put_note(ctx):
    return _run(ctx, lambda s: s.add_note(ctx.principal, ctx.params["key"], _json(ctx)))


def put_note_change(ctx):
    return _run(ctx, lambda s: s.change_note(ctx.principal, ctx.params["id"], _json(ctx)))


def put_document_change(ctx):
    return _run(ctx, lambda s: s.change_document(ctx.principal, ctx.params["id"], _json(ctx)))


def _version(ctx) -> int | None:
    v = paging.one(ctx.query, "version")
    return int(v) if VERSION.fullmatch(v) and int(v) >= 1 else None


def delete_point(ctx):
    return _run(ctx, lambda s: s.remove_point(ctx.principal, ctx.params["id"], _version(ctx)))


def delete_note(ctx):
    return _run(ctx, lambda s: s.remove_note(ctx.principal, ctx.params["id"], _version(ctx)))


def delete_document(ctx):
    return _run(ctx, lambda s: s.remove_document(ctx.principal, ctx.params["id"], _version(ctx)))


def put_document(ctx):
    """The upload (handler.py gives it no request slot, and no body read yet): everything that can be refused is, then
    a place among those arriving, the body to a file as it arrives, and only then, one at a time, into memory to be checked
    and stored."""
    key = ctx.params["key"]

    def go(s) -> dict:
        who, meta, done = s.before_upload(ctx.principal, key, ctx.headers.get("X-Sizeup-Doc") or "")
        if done is not None:
            return done
        try:
            n = int(ctx.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        s.check_length(n)
        with s.receiving(who["email"]), tempfile.TemporaryFile() as f:
            into = getattr(ctx.read, "into", None)
            if into is None or not into(f, n, s.upload_read_s, s.upload_grace_s + n / s.upload_pace, s.upload_pace,
                                        s.upload_grace_s):
                raise s.stalled()
            with s.processing():
                # signed out, switched off or no longer allowed while it was arriving or waiting
                who = s.writer(ctx.principal, still=ctx.alive())
                f.seek(0)
                return s.upload(who, key, meta, f.read())
    return _run(ctx, go)
