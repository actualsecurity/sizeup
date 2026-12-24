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
 7. the person's standing, on every route that isn't public: deactivated, or below the route's role: 403. The same
    rules as the CAD API's (rbac.allows), never writing a row (Settings.standing_readonly). No standing to ask about
    (no CAD): 403 too; A route with a body reads it through ctx.read, with its
     own cap (411, 408, 400, 413 otherwise);
 8. the handler, inside one try/except (respond): whatever it raises is a 500 in v1's envelope, logged by class only."""
from __future__ import annotations

import json
import re
import sys
from urllib.parse import parse_qs

from sizeup import rbac
from sizeup.fence import FencedWrite

from . import reads
from .errors import JSON, error
from .limits import Limits
from .principal import Resolver, none_yet, person
from .routes import ROUTES, Ctx, Route
from .switches import Switches

PREFIX = "/api/v1/"
MAX_PATH = 512
# The request-body hook, shared by every v1 route with a body (push now; writes, if they return, reuse it verbatim):
# the server hands respond() a reader `read(limit) -> bytes | None` (None: over the limit, a 413; it raises BodyRefused
# for a missing, repeated or malformed length or a body that stalls). The handler calls it as Ctx.read.
BODY_METHODS = ("POST", "PUT", "PATCH", "DELETE")      # the verbs the hook reads a body for


class BodyRefused(Exception):
    """The server's body reader refusing a request: 411 length_required (no Content-Length, or chunked), 408
    request_timeout (the client stalled), 400 bad_body (it stopped short). The connection is closed."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _pattern(template: str) -> re.Pattern:
    return re.compile("^" + re.sub(r"\\\{(\w+)\\\}", r"(?P<\1>[^/]+)", re.escape(template)) + "$")


def _stderr(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


class V1:
    def __init__(self, routes: list[Route] | None = None, switches: Switches | None = None,
                 resolver: Resolver | None = None, limits: Limits | None = None, log=None, cad=None):
        self.routes = [(r, _pattern(r.path)) for r in (ROUTES if routes is None else routes)]
        self.switches = switches or Switches()
        self.resolver = resolver or none_yet
        self.limits = limits or Limits(self.switches.max_requests, self.switches.max_streams)
        self.log = log or _stderr
        # the read resources' data (#560): a read-only facade over the hub's Cad; a handler gets this, never the Cad
        self.reads = reads.Reads(cad, log=self.log) if cad is not None else None

    def handles(self, path: str) -> bool:
        return path.startswith(PREFIX)

    def respond(self, method: str, path: str, query: str, headers, peer: str = "",
                read=None) -> tuple[int, bytes, str, dict]:
        """(status, body, content type, headers). HEAD is a GET without its body (the server drops it). Never
        raises (but FencedWrite, the console's handover signal, which the server answers as a 503). read: reads the
        request body up to a limit (None: over it); a handler calls it, after the token, the limits and the busy check."""
        try:
            return self._respond(method, path, query, headers, peer, read)
        except FencedWrite:
            raise                             # the handover signal: the server answers it as a 503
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
            return self._serve(route, m.groupdict(), query, headers, peer, read)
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

    def _serve(self, route: Route, params: dict, query: str, headers, peer: str,
               read=None) -> tuple[int, bytes, str, dict]:
        principal = None
        public = route.need == "public"   # anything else needs a person: a need nobody knows is not public
        if not public:
            principal = self.resolver(headers)
            if not person(principal):             # fail closed: not a device of a person, whatever the resolver said
                principal = None
        # a flood of bad tokens is limited per address too
        wait = self.limits.admit(principal.device if principal else None, write=route.method != "GET", peer=peer,
                                 public=public)
        if wait:
            return error(429, "rate_limited", "too many requests: slow down", wait)
        if not public and principal is None:
            return error(401, "unauthorized", "sign in")
        if not self.limits.enter():
            return error(503, "busy", "the hub is busy: try again", 1)
        try:
            if not public and (refused := self._forbidden(route, principal)):
                return refused
            ctx = Ctx(parse_qs(query), headers, params, principal, self.switches.features(), self.reads, read)
            # a handler answers (status, object), (status, object, headers) (object None: no body, a 304, #560) or a
            # finished (status, body, content type, headers), which is what errors.error() makes
            try:
                res = route.handler(ctx)
            except BodyRefused as e:                     # (from ctx.read)
                return error(e.status, e.code, e.message)
            if len(res) == 4:
                return res
            status, obj, extra = (*res, {})[:3]
            body = b"" if obj is None else json.dumps(obj, separators=(",", ":")).encode()
            return status, body, JSON, {"Cache-Control": "no-store", **extra}
        finally:
            self.limits.leave()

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
