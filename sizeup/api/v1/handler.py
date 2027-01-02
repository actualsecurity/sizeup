"""Serves /api/v1 from the route table (routes.py). server.py calls respond() for every path under PREFIX, before
/api/cad/. Nothing here writes to a database.

Order, so that a v1 problem never reaches the console (docs/mobile-api.md "Sharing the production hub"):
 1. a path too long: 414;
 2. the master switch ([mobile] enabled) off: 404, as if the path did not exist. Meta is the one path served with
    mobile off;
 3. no such route 404, a wrong method 405;
 4. the matched route's feature flag off: the same 404. Nothing up to here runs a resolver, a handler or any
    database or key work;
 5. who: a route that isn't public gets the principal resolver's answer (principal.py). A request with no principal
    is rate limited per address, one with a principal per device (limits.py): 429 + Retry-After. Then no principal
    on a route that isn't public: 401;
 6. v1's share of concurrent requests: 503 + Retry-After when it is used up;
    (a sign-in POST instead has its body read first, then its own limit and its own slots: _signin_post)
    (an upload, route bucket "upload": after step 7 the handler reads the body itself, to a file, holding no slot)
    (a PUT's body is read just before this, under a cap of its own on the bodies being read: a slow one holds no slot;
     who is asking is then looked up again, as it is now)
 7. the person's standing, on every route that isn't public: deactivated, or below the route's role: 403. The same
    rules as the CAD API's (rbac.allows), never writing a row (Settings.standing_readonly). No standing to ask about
    (no CAD): 403 too;
 8. the handler, inside one try/except (respond): whatever it raises is a 500 in v1's envelope, logged by class only."""
from __future__ import annotations

import json
import re
import sys
import threading
from typing import Callable
from urllib.parse import parse_qs

from sizeup import rbac
from sizeup.fence import FencedWrite

from . import reads
from .changelog import ChangeLogClosed
from .errors import JSON, error
from .limits import STREAMS_PER_DEVICE, Limits
from .principal import Refusal, Resolver, none_yet, person
from .routes import ROUTES, Ctx, Raw, Route
from .stream import Body, StreamPlan
from .switches import Switches

PREFIX = "/api/v1/"
BODY_MAX = 4096               # a sign-in POST's body
PUT_MAX = 8192                # a phone's PUT, read before its handler, which has its own limit, at most this
# the sign-in's paths (#558), when it is built: served by the same switch / flag / catch-all / limit code as /api/v1 but not under it:
# the whole /auth/v1/ namespace (nothing else is there) and exactly the two association files of /.well-known/
OTHER_PREFIXES = ("/auth/v1/",)
WELL_KNOWN = ("/.well-known/apple-app-site-association", "/.well-known/assetlinks.json")
MAX_PATH = 512


def _pattern(template: str) -> re.Pattern:
    return re.compile("^" + re.sub(r"\\\{(\w+)\\\}", r"(?P<\1>[^/]+)", re.escape(template)) + "$")


def _stderr(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


# an upload's body read away before an early answer (V1._read_away)
READ_AWAY_MAX = 26 * 1024 * 1024
READ_AWAY_AT_ONCE = 4
READ_AWAY_READ_S, READ_AWAY_GRACE_S, READ_AWAY_PACE = 15.0, 30.0, 8 * 1024
_READING_AWAY = threading.BoundedSemaphore(READ_AWAY_AT_ONCE)
_READING_FOR: set[str] = set()            # ... one a person
_READING_MU = threading.Lock()


class _Sink:
    @staticmethod
    def write(b: bytes) -> int:
        return len(b)


class V1:
    def __init__(self, routes: list[Route] | None = None, switches: Switches | None = None,
                 resolver: Resolver | None = None, limits: Limits | None = None, log=None, cad=None, auth=None,
                 changes=None):
        """auth: the sign-in service (sizeup/api/v1/auth.py), or None (not built: mobile or its `auth` feature off, no
        token key, no hub database): then /auth/v1 and /.well-known are not v1's at all (handles), and the resolver is
        the one given."""
        self.auth = auth
        self.routes = [(r, _pattern(r.path)) for r in (ROUTES if routes is None else routes)]
        if auth is not None and routes is None:
            self.routes += [(r, _pattern(r.path)) for r in auth.routes()]
            resolver = resolver or auth.resolve
        self.switches = switches or Switches()
        self.resolver = resolver or none_yet
        self.limits = limits or Limits(self.switches.max_requests, self.switches.max_streams)
        self.log = log or _stderr
        # the read resources' data (#560): a read-only facade over the hub's Cad; a handler gets this, never the Cad
        self.reads = reads.Reads(cad, log=self.log) if cad is not None else None
        self._streams: dict[str, list] = {}        # device -> its open streams, oldest first (newest wins, #561)
        self._streams_mu = threading.RLock()
        self.changes = changes            # the change log's Feed (#561): /changes and /stream; None: not on this host
        self.layers = None                # the map layers (#565, layers.Layers), None: the hub has none
        self.outlines = None              # the map's outlines (#1709, outlines.Outlines), None: no CAD
        self.map_files = None             # the base map file (#1709, basemap.MapFiles), None: the hub has none

    def handles(self, path: str) -> bool:
        if path.startswith(PREFIX):
            return True
        # without the sign-in these are not v1's: the hub answers them exactly as it did before there was one
        return self.auth is not None and (path.startswith(OTHER_PREFIXES) or path in WELL_KNOWN)

    def respond(self, method: str, path: str, query: str, headers, peer: str = "",
                read: Callable | None = None) -> tuple[int, bytes, str, dict]:
        """(status, body, content type, headers). HEAD is a GET without its body (the server drops it). Never
        raises (but FencedWrite, the console's handover signal, which the server answers as a 503)."""
        try:
            return self._respond(method, path, query, headers, peer, read)
        except FencedWrite:
            raise                             # the handover signal: the server answers it as a 503
        except ChangeLogClosed:               # a drain closed the log under a request still waiting for its slot
            return error(503, "busy", "the hub is busy: try again", 1)
        except Exception as e:                # a v1 failure is v1's: the class only, never a token, header or body
            try:
                self.log(f"api v1: {method} {self._where(path)} failed: {type(e).__name__}")
            except Exception:
                pass
            return error(500, "internal", "something went wrong: try again")

    def _respond(self, method, path, query, headers, peer, read=None) -> tuple[int, bytes, str, dict]:
        if len(path) > MAX_PATH:
            return error(414, "uri_too_long", "path too long")
        if not self.switches.enabled() and not (method in ("GET", "HEAD") and path == "/api/v1/meta"):
            return self._absent()
        allowed = []
        for route, pat in self.routes:
            m = pat.match(path)
            if m is None:
                continue
            if not self.switches.allows(route.flag):
                continue                              # off: as if it were not in the table
            if route.method != ("GET" if method == "HEAD" else method):
                allowed.append(route.method)
                continue
            return self._serve(route, m.groupdict(), query, headers, peer, method, read)
        if allowed:
            return error(405, "method_not_allowed", f"{method} is not allowed here",
                         headers={"Allow": ", ".join(sorted(set(allowed)))})
        return self._absent()

    def _where(self, path: str) -> str:
        """The matched route's template for the log (the path itself could carry a token), else /api/v1/..."""
        return next((r.path for r, pat in self.routes if pat.match(path)), "/api/v1/...")

    @staticmethod
    def _absent() -> tuple[int, bytes, str, dict]:
        return error(404, "not_found", "no such endpoint")

    def _serve(self, route: Route, params: dict, query: str, headers, peer: str, method: str = "GET",
               read: Callable | None = None) -> tuple[int, bytes, str, dict]:
        if self.auth is not None and route.bucket == "signin" and route.method == "POST":
            return self._signin_post(route, params, query, headers, peer, method, read)
        principal, refusal = None, None
        public = route.need == "public"   # anything else needs a person: a need nobody knows is not public
        if not public:
            principal, refusal = self._who(headers)
        # a flood of bad tokens is limited per address too
        wait = self.limits.admit(principal.device if principal else None, write=route.method != "GET", peer=peer,
                                 public=public, shared=route.bucket or "meta",
                                 expired=refusal.device if refusal else "")
        if wait:
            if route.bucket == "upload" and principal:
                self._read_away(headers, read, principal)
            return error(429, "rate_limited", "too many requests: slow down", wait)
        if not public and principal is None:
            return self._unauthorized(refusal)
        if route.bucket == "upload" and principal:
            return self._upload(route, params, query, headers, principal, method, read)
        if read is not None and route.method == "PUT" and principal:    # a body, read before a slot is taken
            device = principal.device
            if busy := self.limits.start_body(device):
                return error(busy, "busy" if busy == 503 else "rate_limited", "the hub is busy: try again", 1)
            try:
                body = read(PUT_MAX)
            finally:
                self.limits.end_body(device)
            read = lambda limit: body if body is None or len(body) <= limit else None  # noqa: E731
            principal, refusal = self._who(headers)     # as it is now that the body is in, not as it was before
            if principal is None:
                return self._unauthorized(refusal)
        if not self.limits.enter(wait=not public):
            return error(503, "busy", "the hub is busy: try again", 1)
        replaced: list[Body] = []                      # a stream this one took the slot of
        try:
            if not public and (refused := self._forbidden(route, principal)):
                return refused
            ctx = Ctx(parse_qs(query), headers, params, principal, features=self.switches.features(), reads=self.reads,
                      limits=self.limits, method=method, peer=peer, read=read,
                      changes=self.changes, layers=self.layers, outlines=self.outlines, map_files=self.map_files,
                      alive=lambda: self._still(route, principal))
            # a handler answers (status, object), (status, object, headers) (object None: no body, a 304, #560) or a
            # finished (status, body, content type, headers), which is what errors.error() makes
            res = route.handler(ctx)
            if len(res) == 2 and isinstance(res[1], Raw):       # the sign-in's redirect, pages and OAuth answers
                return self._raw(res)
            if len(res) == 2 and isinstance(res[1], StreamPlan):   # SSE (#561): its own slot; checked before len(res)
                if method == "HEAD":                            # asks only what a GET would say: no slot taken
                    return 200, b"", "text/event-stream", {"Cache-Control": "no-store, no-transform"}
                return self._stream(res[1], route, principal, replaced)
            if len(res) == 4:
                return res
            status, obj, extra = (*res, {})[:3]
            body = b"" if obj is None else json.dumps(obj, separators=(",", ":")).encode()
            out = {"Cache-Control": "no-store", **extra}
            wait = obj.get("error", {}).get("retry_after_s") if isinstance(obj, dict) and status >= 400 else None
            if wait is not None:                       # a handler's error: the header says what the body says
                out["Retry-After"] = str(wait)
            return status, body, JSON, out
        finally:
            self.limits.leave()
            for old in replaced:
                old.end()                              # its thread is gone before this one goes on; no slot held

    def _upload(self, route: Route, params: dict, query: str, headers, principal, method: str,
                read: Callable | None) -> tuple[int, bytes, str, dict]:
        """A large body (#1327): a slow phone holds no request slot. The person is asked first; the handler reads the
        body to a file itself (read.into), under its own cap on how many are read at once."""
        if refused := self._forbidden(route, principal):
            self._read_away(headers, read, principal)
            return refused
        began = []
        if read is not None and hasattr(read, "into"):
            def reader(limit, _read=read):
                return _read(limit)

            def into(f, n, *how, _into=read.into):
                began.append(n)
                return _into(f, n, *how)
            reader.into = into
        else:
            reader = read
        ctx = Ctx(parse_qs(query), headers, params, principal, features=self.switches.features(), reads=self.reads,
                  limits=self.limits, method=method, read=reader, alive=lambda: self._still(route, principal))
        res = route.handler(ctx)
        if not began:                       # answered without the body: read it away, so that the answer arrives
            self._read_away(headers, read, principal)
        if len(res) == 4:
            return res
        return res[0], json.dumps(res[1], separators=(",", ":")).encode(), JSON, {"Cache-Control": "no-store"}

    def _read_away(self, headers, read, principal) -> None:
        """A signed-in upload that is answered before its body was asked for: the body is read and dropped first (at most
        READ_AWAY_MAX, at most READ_AWAY_AT_ONCE of them and one a person), because an answer sent over an unread body is lost when the
        connection closes."""
        into = getattr(read, "into", None)
        try:
            n = int(headers.get("Content-Length") or 0)
        except ValueError:
            return
        if into is None or not 0 < n <= READ_AWAY_MAX:
            return
        with _READING_MU:
            if principal.email in _READING_FOR or not _READING_AWAY.acquire(blocking=False):
                return
            _READING_FOR.add(principal.email)
        try:
            into(_Sink(), n, READ_AWAY_READ_S, READ_AWAY_GRACE_S + n / READ_AWAY_PACE, READ_AWAY_PACE, READ_AWAY_GRACE_S)
        finally:
            with _READING_MU:
                _READING_FOR.discard(principal.email)
                _READING_AWAY.release()

    def _stream(self, plan: StreamPlan, route: Route, principal, replaced: list) -> tuple[int, Body, str, dict]:
        """2 streams per device and the global cap (limits.open_stream). A device over its two gets the NEWEST: its
        oldest stream is closed (reason `superseded`) and the new one accepted (a phone that changed networks leaves a
        stale stream open until the hub notices it, and would otherwise be refused); at the global cap too, if the
        device has a stream of its own. Only the global cap with none is a 429. The
        body ends itself when mobile or the `stream` flag goes off (read as it runs), and gives its slot back when it
        ends. The person is asked again as it runs, by the rule that let the request in (_forbidden); a demotion ends it
        too (every role may read, so the app just opens it again, as the person they are now)."""
        was = (self.reads.standing(principal) or {}).get("may") if self.reads is not None else None

        def allowed() -> bool:
            if self._forbidden(route, principal) is not None:
                return False
            st = self.reads.standing(principal)
            return st is not None and not any(rbac.reaches(was, n) and not rbac.reaches(st["may"], n) for n in rbac.LEVELS)
        plan.allowed = allowed
        device = principal.device
        with self._streams_mu:
            if not self.limits.open_stream(device):
                mine = self._streams.get(device, [])
                if not mine:                                             # the global cap, and nothing of its own
                    return error(429, "too_many_streams", "too many open streams: try again", 10)
                old = mine.pop(0)
                old.evict()                                              # (gives its slot back, and drops itself)
                replaced.append(old)
                if not self.limits.open_stream(device):
                    return error(429, "too_many_streams", "too many open streams: try again", 10)

            def done() -> None:
                with self._streams_mu:
                    self.limits.close_stream(device)
                    if body in self._streams.get(device, []):
                        self._streams[device].remove(body)
            body = Body(plan, done, lambda: not (self.switches.enabled() and self.switches.allows("stream")))
            self._streams.setdefault(device, []).append(body)
        return 200, body, "text/event-stream", {"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"}

    @staticmethod
    def _raw(res) -> tuple[int, bytes, str, dict]:
        status, raw = res
        return status, raw.body, raw.ctype, {"Cache-Control": "no-store", **(raw.headers or {})}

    def _signin_post(self, route: Route, params: dict, query: str, headers, peer: str, method: str,
                     read: Callable | None) -> tuple[int, bytes, str, dict]:
        """A POST of the sign-in: the body is read first, so one that is slow to arrive holds no slot (how many are
        read at once is capped); then the limit of the device whose token it carries, else the address's; then a slot
        from the sign-in's own pool."""
        if busy := self.limits.start_read(peer):
            return self._raw(self.auth.slow_down(route.path, busy, 1))
        try:
            body = read(BODY_MAX) if read else None
        finally:
            self.limits.end_read(peer)
        wait = self.limits.signin(self.auth.token_device(headers, body), peer)
        if wait:
            return self._raw(self.auth.slow_down(route.path, 429, wait))
        if not self.limits.enter_signin():
            return self._raw(self.auth.slow_down(route.path, 503, 1))
        try:
            ctx = Ctx(parse_qs(query), headers, params, None, features=self.switches.features(), reads=self.reads,
                      limits=self.limits, method=method, peer=peer,
                      read=lambda limit: body if body is None or len(body) <= limit else None)
            return self._raw(route.handler(ctx))
        finally:
            self.limits.leave_signin()

    def _still(self, route: Route, principal) -> bool:
        """Whether a request that stays open may go on: the switches, the sign-in and the person, as they are now."""
        return (self.switches.enabled() and self.switches.allows(route.flag) and principal is not None
                and (self.auth is None or self.auth.valid(principal))
                and self._forbidden(route, principal) is None)

    def _who(self, headers) -> tuple:
        """(principal, None) for a signed-in person's device, else (None, the reasoned Refusal or None)."""
        principal = self.resolver(headers)
        if isinstance(principal, Refusal):     # a reasoned 401 (token_expired, device_revoked, user_inactive)
            return None, principal
        return (principal if person(principal) else None), None     # fail closed: whatever the resolver said

    @staticmethod
    def _unauthorized(refusal) -> tuple[int, bytes, str, dict]:
        return error(401, *((refusal.code, refusal.message) if refusal else ("unauthorized", "sign in")))

    def _forbidden(self, route: Route, principal) -> tuple[int, bytes, str, dict] | None:
        """The 403 for this person on this route, else None. A route with no role is "platform", as an unclassified
        route of the CAD API is."""
        st = self.reads.standing(principal) if self.reads is not None else None
        if st is None:
            return error(403, "forbidden", "your role can't be checked here")
        if not st["active"]:
            return error(403, "user_inactive", "this account is no longer active")
        need = route.role or "platform"
        if not rbac.allows(st, need):
            return error(403, "forbidden", rbac.TITLE.get(need, "Not allowed"))
        return None
