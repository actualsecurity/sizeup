"""The principal-resolver seam of /api/v1 (docs/mobile-api.md sections 1.4 and 3.3, #619).

On /api/v1/ the only identity is a device's bearer token, resolved here. It never consults the console's Cloudflare
Access (a cookie or header there is ignored, so a signed-in browser is not a device), never yields who=None and
lets the request through (the trap in CadApi.permit, which checks nothing without a person), and never hands a handler a
CadApi. A resolver returns a Principal, a Refusal (a reasoned 401) or None (a plain 401). none_yet, which answers
None for everything, is the fallback when no sign-in is built (mobile off, no token key): every route that needs a
device is then a 401. The real resolver is the sign-in's (#558, sizeup/api/v1/auth.py AuthService.resolve).
The same rule from the other side: the console refuses a bearer on /api/cad/ (web/server.py)."""
from __future__ import annotations

from typing import Callable, NamedTuple


class Principal(NamedTuple):
    """A signed-in person's device: `device` its id (the rate limit's and the stream cap's key), `email` the person.
    Both are required: a station, a feed or a service token is never a Principal. `name` is theirs in Settings. It
    carries no role: what the person may do is asked of Settings on every request (handler.py), in one place."""
    device: str
    email: str
    name: str = ""


class Refusal(NamedTuple):
    """A resolver's reasoned no: a 401 with this v1 error code (token_expired, device_revoked, user_inactive) instead of
    the plain `unauthorized`, so the app knows whether to refresh, wipe, or sign in again."""
    code: str
    message: str
    device: str = ""  # token_expired: the genuine token's device, which the request's limit counts


Resolver = Callable[[object], "Principal | Refusal | None"]


def none_yet(headers) -> Principal | None:
    """The fallback when no sign-in is built (mobile off, no token key): nobody resolves."""
    return None


def person(p: object) -> bool:
    """The fail-closed check on whatever a resolver returned: a Principal with a device and a person, nothing else."""
    return isinstance(p, Principal) and bool(p.device) and "@" in (p.email or "")
