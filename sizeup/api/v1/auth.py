"""The app's sign-in (#558, docs/mobile-api.md section 3.3, option B): Cloudflare Access hands off to hub-issued
per-device tokens. OAuth 2.0 authorization code + PKCE (RFC 6749, 7636, 7009; the native-app rules of RFC 8252), so
AppAuth works unchanged.

    GET, POST /auth/v1/authorize   the ONE place a person meets Access: the hub verifies Access's own JWT (the console's
                              AccessVerifier), resolves the person (Settings > Users: unknown or deactivated = a page,
                              never a redirect), checks client_id and redirect_uri against the config (exact match;
                              an https app link, unless built for a loopback hub), and shows a page naming the app,
                              the phone and the person. No code is made without the person's action: the page's POST
                              (same origin, bound to their Access session and to what the page showed) does the same
                              checks again, stores a 60 s single-use code bound to the PKCE challenge (the real binding: only the app
                              that made the verifier can trade it; the Access session id rides along for the activity
                              log only), at most 5 outstanding per person, and
                              answers 302 <redirect_uri>?code=&state=
    POST /auth/v1/token       authorization_code + code_verifier (a device is made, at most 3 active per person), and
                              refresh_token (ROTATED on every use; DeviceDb.rotate has when one may be sent again and
                              when presenting one revokes the device)
    POST /auth/v1/revoke      RFC 7009: the device of the refresh or access token presented is revoked, always 200
    GET  /.well-known/apple-app-site-association, /.well-known/assetlinks.json   from config (public values), else 404

token and revoke are the later Cloudflare Bypass's (an Access change a person makes after these tests are proven: they
carry no Access identity, only the code or token itself). Their errors are RFC 6749's ({"error": "invalid_grant",
"error_description"}) because AppAuth parses that shape; every /api/v1 error is the v1 envelope. Access's JWT is read
once at authorize and never given to the app. The service is built only with a token key (tokens.ENV), a hub database
and the `[mobile] enabled` switch; the `auth` flag then gates every route (routes.py), per request.

Nothing here reads a database at import or construction: the first write creates the tables (devices.py)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import parse_qs, urlencode, urlsplit

from .devices import (LIMIT, MAX_DEVICES, NAME_MAX, OK, PRUNE_EVERY_S, REPLAY, REUSE, REVOKED, VERSION_MAX, DeviceDb,
                      DeviceLimit)
from .people import People
from .principal import Principal, Refusal
from .routes import MIN_APP, Ctx, Raw, Route
from .tokens import ACCESS_TTL_S, Keys, TokenError, bearer, opaque, well_formed

CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")  # base64url(sha256), unpadded
VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}")  # RFC 7636 4.1
STATE_MAX = 512
VERSION = re.compile(r"[0-9A-Za-z._+-]{1,%d}" % VERSION_MAX)
DEVICE_ID = re.compile(r"dv[0-9a-f]{16}")
BODY_MAX = 4096
WELL_KNOWN_MAX_AGE = 300
REFRESH_LOG_EVERY_S = 86400  # the activity log says "refresh" once a day per device, not each time
REFUSED_LOG_EVERY_S = 3600  # ... and a revoked device's refused calls once an hour
CONFIRM_TTL_S = 300  # the confirm page's button works this long
CHILD_LIMIT_RETRY_S = 60
AUTHORIZE = "/auth/v1/authorize"
NOTES_MAX = 4096  # throttle keys remembered
INVALID_CODE = "the code is not valid"
INVALID_REFRESH = "the refresh token is not valid"
SIGNED_OUT = "this device was signed out: sign in again"
INACTIVE = "this account is not active"

PAGE_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
PAGE = (
    "<!doctype html><meta charset=utf-8><meta name=viewport content=\"width=device-width,initial-scale=1\">"
    "<title>sizeup</title><style>body{font:16px/1.4 system-ui,sans-serif;max-width:30em;margin:3em auto;padding:0 16px;"
    "color:#1c1c1e;background:#fff}@media(prefers-color-scheme:dark){body{color:#f2f2f7;background:#1c1c1e}}"
    "h1{font-size:1.2em}p{margin:.6em 0}</style><h1>%s</h1><p>%s</p>"
)
FORM = (
    '<form method=post action="%s">%s<p><button style="font:inherit;padding:.6em 1.2em">Sign in this phone</button></p>'
    "</form><p>Only if you just started this from the sizeup app on your own phone. Otherwise close this window.</p>"
)
# what the confirm page carries back, and its tag covers
ASKED = ("response_type", "client_id", "redirect_uri", "code_challenge", "code_challenge_method", "state",
         "device_name", "device_id")


@dataclass(frozen=True)
class Client:
    id: str
    platform: str  # ios | android
    redirect_uris: tuple[str, ...]


@dataclass(frozen=True)
class AuthConfig:
    """The allow-lists and the link-association values (config, public, never secret: [mobile] in the hub's config)."""

    clients: tuple[Client, ...] = ()
    apple_team_id: str = ""
    apple_bundle_ids: tuple[str, ...] = ()
    android_package: str = ""
    android_sha256: tuple[str, ...] = ()

    def client(self, cid: str) -> Client | None:
        return next((c for c in self.clients if hmac.compare_digest(c.id.encode(), cid.encode())), None)


def page(status: int, title: str, text: str) -> tuple[int, Raw]:
    """An HTML page for the person in the sign-in sheet. Fixed text only: nothing a request said is ever put in it."""
    return status, Raw((PAGE % (title, text)).encode(), "text/html; charset=utf-8", dict(PAGE_HEADERS))


def oauth_error(status: int, code: str, text: str = "", retry_after: int | None = None) -> tuple[int, Raw]:
    """RFC 6749 5.2: {"error": <code>, "error_description": <text>}; never cached."""
    h = {"Pragma": "no-cache"}
    if retry_after:
        h["Retry-After"] = str(retry_after)
    body = {"error": code, **({"error_description": text} if text else {})}
    return status, Raw(json.dumps(body, separators=(",", ":")).encode(), headers=h)


def _version(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:4])


def too_old(platform: str, version: str) -> bool:
    """Below the oldest app this platform may run (routes.MIN_APP: 0.0.0 refuses nothing yet, #566 raises it)."""
    floor = _version(MIN_APP.get(platform, "0.0.0"))
    return any(floor) and (_version(version) or (0,)) < floor


def _same_origin(headers) -> bool:
    """Was this POST sent by a page of this host? It must say so: Sec-Fetch-Site same-origin, or an Origin that is this
    Host. Neither said, or either saying otherwise: no."""
    site = (headers.get("Sec-Fetch-Site") or "").strip().lower()
    origin = (headers.get("Origin") or "").strip().lower()
    if site and site != "same-origin":
        return False
    if origin and origin != "null":
        return urlsplit(origin).netloc == (headers.get("Host") or "").strip().lower() != ""
    return site == "same-origin"


def _clean(v: str, n: int) -> str:
    return "".join(ch for ch in (v or "") if ch.isprintable()).strip()[:n]


def no_alerts(device_id: str) -> bool:
    """Until device push says otherwise, no device has a working alert registration."""
    return False


@dataclass
class AuthService:
    db: DeviceDb
    keys: Keys
    people: People
    access: object  # sizeup.cloud.access.AccessVerifier (identify(headers))
    config: AuthConfig
    switches: object  # Switches: the resolver answers nothing while `auth` is off
    activity: Callable[..., None] | None = None  # (email, kind, summary, ip, ua, ok, route, session)
    log: Callable[[str], None] = print
    clock: Callable[[], float] = time.time
    on_revoke: list = field(default_factory=list)  # fn(device dict): the push endpoint of a device dies with it
    allow_schemes: bool = False  # a custom-scheme redirect: only the local development tool, on its own machine
    _logged: dict = field(default_factory=dict)
    # fn(device_id) -> bool: is this device's alert registration working (#1252)? While it is, tidy() keeps moving
    # the idle limit on.
    has_alerts: Callable[[str], bool] = field(default_factory=lambda: no_alerts)
    _noted: float = float("-inf")

    # -- plumbing -------------------------------------------------------------------------------------------------

    def routes(self) -> list[Route]:
        """The sign-in's routes (their flag is `auth`; the handler's catch-all and limits are v1's)."""
        return [
            Route("GET", AUTHORIZE, self.authorize, "public", "auth", "", "signin"),
            Route("POST", AUTHORIZE, self.confirm, "public", "auth", "", "signin"),
            Route("POST", "/auth/v1/token", self.token, "public", "auth", "", "signin"),
            Route("POST", "/auth/v1/revoke", self.revoke, "public", "auth", "", "signin"),
            Route("GET", "/.well-known/apple-app-site-association", self.apple, "public", "auth", "", "signin"),
            Route("GET", "/.well-known/assetlinks.json", self.android, "public", "auth", "", "signin"),
        ]

    def _throttled(self, key: str, every: float) -> bool:
        """True when `key` was said less than `every` seconds ago; else it is said now."""
        now = self.clock()
        if now - self._logged.get(key, -1e18) < every:
            return True
        if len(self._logged) > NOTES_MAX:
            self._logged.clear()
        self._logged[key] = now
        return False

    def _note(
        self,
        email: str,
        kind: str,
        summary: str,
        headers=None,
        peer: str = "",
        ok: bool = True,
        route: str = "",
        session: str = "",
        throttle: tuple[str, float] | None = None,
    ) -> None:
        """A line in the person's activity (sizeup/cad/activity.py): device id, address and browser. Never in the way of
        the request. throttle: (key, seconds): said at most once in that time."""
        if self.activity is None or not email or (throttle and self._throttled(*throttle)):
            return
        ip = (headers.get("Cf-Connecting-Ip") if headers is not None else "") or peer or ""
        ua = (headers.get("User-Agent") if headers is not None else "") or ""
        try:
            self.activity(email, kind, summary, ip, ua, ok, route, session)
        except Exception as e:  # noqa: BLE001 - a log line never breaks a sign-in
            self.log(f"mobile sign-in: activity not recorded ({type(e).__name__})")

    def _revoked(self, d: dict, how: str, headers=None, peer: str = "") -> None:
        self._note(
            d["email"],
            "revoked",
            f"Device {d['name'] or d['id']} ({d['id']}) revoked: {how}",
            headers,
            peer,
            route="auth",
        )
        for fn in list(self.on_revoke):  # the push endpoint (a later pull request): dies with the device
            try:
                fn(d)
            except Exception as e:  # noqa: BLE001
                self.log(f"mobile sign-in: a revoke hook failed ({type(e).__name__})")

    # -- the resolver (the real one: principal.none_yet stays as the fallback when no sign-in is built) --------------

    def resolve(self, headers):
        """A Principal for a valid bearer of an active device of an active person, a Refusal with the v1 code when the
        token is ours but the device or person is not good (or it has expired), else None (a 401). The device (a few
        seconds' cache that every write clears) and the person (a cache keyed by the settings rev) are read on EVERY
        request, so a revoke or deactivation takes effect on the next call, not at token expiry. Only the Authorization
        header is read: an Access cookie, a station's token or a feed's are not ours and fail the signature."""
        if not self.switches.allows("auth"):
            return None
        token = bearer(headers)
        if not token:
            return None
        try:
            claims = self.keys.verify(token, self.clock())
        except TokenError as e:
            if not e.expired:
                return None
            did = self.keys.verify(token, self.clock(), allow_expired=True)["did"]
            return Refusal("token_expired", "the access token has expired: refresh it", did)
        d = self.db.device(claims["did"])
        if d is None or d["email"] != claims["sub"]:
            return None
        if not d["active"]:
            self._note(
                d["email"],
                "refused",
                f"Revoked device {d['id']} used its token",
                headers,
                route="api/v1",
                ok=False,
                throttle=(f"r:{d['id']}", REFUSED_LOG_EVERY_S),
            )
            return Refusal("device_revoked", SIGNED_OUT)
        if self.clock() > d["ends_at"]:  # an access token outlives no sign-in: the refresh says it is over
            return Refusal("token_expired", "the access token has expired: refresh it", d["id"])
        p = self._person_of(d)
        if p is None:
            self._revoke_stale(d["email"])
            return Refusal("user_inactive", INACTIVE)
        self.db.touch(d["id"])
        return Principal(d["id"], d["email"], p.name)

    def still_good(self, principal) -> bool:
        """The device is still signed in and its person still theirs: asked while an answer stays open (the listen, #564),
        as resolve asks on each request."""
        d = self.db.device(principal.device)
        return bool(d is not None and d["active"] and d["email"] == principal.email and self.clock() <= d["ends_at"]
                    and self._person_of(d) is not None)

    def _person_of(self, d: dict):
        """The person a device belongs to, if their row is still theirs: active, under the email the device was enrolled
        with, and the SAME operators row. Else None: a removed row, a changed email or an email since given to another
        row ends the sign-in."""
        p = self.people.get(d["email"])
        return p if p is not None and p.active and p.id == d["operator_id"] else None

    def _revoke_stale(self, email: str) -> None:
        """This email's devices that no longer have their person are revoked. The caller has refused already: a hub task
        that may not write (a deploy's hand-off) leaves the revoking to the next call on the one that may."""
        from sizeup.fence import FencedWrite

        try:
            for d in self.db.devices(email):
                if d["active"] and self._person_of(d) is None and (gone := self.db.revoke(d["id"], "", "user not active")):
                    self._revoked(gone, "the person is not active")
        except FencedWrite:
            self.log("mobile sign-in: a refused device is revoked on its next call (this task may not write)")

    def people_changed(self) -> None:
        """Settings > Users or an import changed who people are: every device without its person is revoked (#558)."""
        for email in self.db.emails_with_devices():
            self._revoke_stale(email)

    # -- for other features (push) --------------------------------------------------------------------------------

    def device_active(self, device_id: str) -> bool:
        """Is this an active device of an active person, its sign-in not past its end (the push sender asks)? The
        person is read from Settings now, so a deactivation counts even if the revoke hook that follows it failed."""
        d = self.db.device(device_id)
        return bool(d and d["active"] and self.clock() <= d["ends_at"] and self._person_of(d))

    def session_live(self, device_id: str) -> bool:
        """Is it still signed in: can it still refresh (the push sender asks)? No hook fires when a session runs out,
        so it is asked at each send."""
        return self.db.session_until(device_id) > self.clock()

    def session_end(self, device_id: str) -> float:
        """When the sign-in ends if the app is not opened again, for the admin's list: its 180-day end while alerts work,
        else when it goes idle. 0: no token left."""
        end = self.db.session_until(device_id)
        d = self.db.device(device_id)
        return d["ends_at"] if d and end >= self.clock() and self._alerting(device_id) else end

    def valid(self, principal) -> bool:
        """Is this principal's device still signed in, and its person still theirs (a long-lived stream asks, #561)? A
        revoke, a sign-out, the end of the sign-in (idle 30 days or 180 in all) and a deactivation end it. Not the
        access token's expiry: the app refreshes that without reopening its stream."""
        d = self.db.device(principal.device)
        return bool(d and d["email"] == principal.email and self.device_active(principal.device)
                    and self.db.signed_in(principal.device))

    def _alerting(self, device_id: str) -> bool:
        """has_alerts; a check that fails is a no (the grace keeps a session through a passing fault)."""
        try:
            return bool(self.has_alerts(device_id))
        except Exception as e:  # noqa: BLE001 - another feature's check never breaks the sign-in
            if not self._throttled("alerts-check", 300):
                self.log(f"mobile sign-in: the alert registration check failed: {type(e).__name__}")
            return False

    def tidy(self) -> None:
        """The hub's janitor, every few minutes: prune, and hourly move on the idle limit of each signed-in phone with
        working alerts (devices.keep_alive)."""
        self.db.prune()
        now = self.clock()
        if 0 <= now - self._noted < PRUNE_EVERY_S:  # a clock set back runs it
            return
        self._noted = now
        for d in self.db.devices():
            if d["active"] and now <= d["ends_at"] and self._alerting(d["id"]):
                self.db.keep_alive(d["id"])

    def add_revoke_hook(self, fn: Callable[[dict], None]) -> None:
        """fn(device) is called whenever a device is revoked (an admin, the person, a logout, theft detected, a
        deactivation): the push endpoint of the device dies with it. A failing hook is logged and changes nothing."""
        self.on_revoke.append(fn)

    # -- authorize ------------------------------------------------------------------------------------------------

    def authorize(self, ctx: Ctx):
        """The page that asks. It writes nothing: no code exists until the person presses its button (confirm)."""
        if ctx.method != "GET":
            return page(405, "Not allowed", "Open this from the sizeup app.")
        q = {k: (ctx.query.get(k) or [""])[0] for k in ASKED}
        refused, client, who, _ = self._may_enroll(q, ctx, "GET /auth/v1/authorize")
        if refused:
            return refused
        q["device_name"] = _clean(q["device_name"], NAME_MAX)
        expires = str(int(self.clock()) + CONFIRM_TTL_S)
        hidden = {**q, "expires": expires, "confirm": self.keys.tag(self._asked(q, who, expires))}
        fields = "".join(f'<input type=hidden name="{k}" value="{html.escape(v)}">' for k, v in hidden.items())
        text = (f"App: sizeup for {'iPhone' if client.platform == 'ios' else 'Android'} ({html.escape(client.id)})<br>"
                f"Phone: {html.escape(q['device_name']) or '(not named)'}<br>Signing in: {html.escape(who.email)}")
        body = PAGE % ("Sign in this phone?", text) + FORM % (AUTHORIZE, fields)
        redirect = urlsplit(q["redirect_uri"])
        back = f"{redirect.scheme}://{redirect.netloc}" if redirect.netloc else f"{redirect.scheme}:"
        headers = {
            **PAGE_HEADERS,
            # form-action also covers where the POST's redirect goes; the Referrer-Policy lets the POST say its Origin
            "Content-Security-Policy": f"{PAGE_HEADERS['Content-Security-Policy']}; form-action 'self' {back}",
            "Referrer-Policy": "same-origin",
        }
        return 200, Raw(body.encode(), "text/html; charset=utf-8", headers)

    def confirm(self, ctx: Ctx):
        """The person pressed the button: the same checks again, then the code."""
        form = self._form(ctx)
        if form is None or not _same_origin(ctx.headers):
            return page(403, "Cannot sign in", "Start again from the sizeup app.")
        q = {k: form.get(k, "") for k in ASKED}
        refused, client, who, p = self._may_enroll(q, ctx, "POST /auth/v1/authorize")
        if refused:
            return refused
        expires = form.get("expires", "")
        if not (
            expires.isdigit()
            and self.clock() <= int(expires)
            and self.keys.tagged(self._asked(q, who, expires), form.get("confirm", ""))
        ):
            return page(403, "Cannot sign in", "This page has expired: start again from the sizeup app.")
        code = opaque()
        redirect = q["redirect_uri"]
        self.db.put_code(code, who.email, who.session, q["code_challenge"], client.id, redirect,
                         _clean(q["device_name"], NAME_MAX), p.id)
        sep = "&" if "?" in redirect else "?"
        where = f"{redirect}{sep}{urlencode({'code': code, 'state': q['state']})}"  # the allow-list's address, exactly
        return 302, Raw(b"", "text/plain; charset=utf-8", {"Location": where})

    @staticmethod
    def _asked(q: dict, who, expires: str) -> str:
        """What the confirm page's tag covers: the person's Access session, everything the page was asked, its time."""
        return json.dumps([who.email, who.session, *(q[k] for k in ASKED), expires])

    def _may_enroll(self, q: dict, ctx: Ctx, route: str):
        """(a refusal page or None, client, the Access identity, the person)."""
        client, redirect = self.config.client(q["client_id"]), q["redirect_uri"]
        # an app or a return address we do not know is never answered with a redirect (RFC 6749 4.1.2.1)
        if (
            client is None
            or redirect not in client.redirect_uris
            or not (redirect.startswith("https://") or self.allow_schemes)
        ):
            return page(400, "Cannot sign in", "This app is not set up for this hub."), None, None, None
        if (
            q["response_type"] != "code"
            or q["code_challenge_method"] != "S256"
            or not CHALLENGE.fullmatch(q["code_challenge"])
            or not 1 <= len(q["state"]) <= STATE_MAX
        ):
            bad = "The app's sign-in request is not valid: update the app and try again."
            return page(400, "Cannot sign in", bad), None, None, None
        who = self.access.identify(ctx.headers) if self.access is not None else None
        if who is None or not getattr(who, "person", False):
            signin = "Sign in through Cloudflare Access, then try again from the app."
            return page(401, "Sign in required", signin), None, None, None
        email = who.email
        p = self.people.get(email)

        def refuse(summary: str, title: str, text: str):
            self._note(email, "refused", summary, ctx.headers, ctx.peer, False, route, who.session)
            return page(403, title, text), None, None, None

        if p is None or not p.active:
            return refuse(
                "Device sign-in refused: " + ("unknown user" if p is None else "deactivated"),
                "Not allowed",
                "This account is not set up yet. Open the console in a browser once with this email (that adds you), "
                "then try again, or ask an admin." if p is None else "This account is deactivated. Ask an admin.",
            )
        own = q["device_id"]
        known = (DEVICE_ID.fullmatch(own) and (d := self.db.device(own)) and d["active"] and d["email"] == email
                 and d["operator_id"] == p.id)
        if not known and self.db.active_count(email) >= MAX_DEVICES:
            return refuse(
                f"Device sign-in refused: {MAX_DEVICES} devices already",
                "Too many devices",
                f"{MAX_DEVICES} devices are signed in already. Sign one out in Settings > Users on the web, or in the "
                "app on that device, then try again.",
            )
        return None, client, who, p

    # -- token ----------------------------------------------------------------------------------------------------

    def _form(self, ctx: Ctx) -> dict | None:
        """The POST's parameters (form-encoded as RFC 6749 says, or a JSON object), strings only; None: unusable."""
        return self._parse(ctx.headers, ctx.read(BODY_MAX) if ctx.read else None)

    @staticmethod
    def _parse(headers, raw: bytes | None) -> dict | None:
        if raw is None:
            return None
        try:
            if "json" in (headers.get("Content-Type") or "").lower():
                obj = json.loads(raw or b"{}")
                return {k: v for k, v in obj.items() if isinstance(v, str)} if isinstance(obj, dict) else None
            return {
                k: v[0]
                for k, v in parse_qs(
                    raw.decode(), keep_blank_values=True, strict_parsing=bool(raw), max_num_fields=20
                ).items()
            }
        except (ValueError, UnicodeDecodeError, AttributeError, RecursionError):
            return None

    # -- for the handler's limits -----------------------------------------------------------------------------------

    def token_device(self, headers, body: bytes | None) -> str:
        """The device whose token this POST carries: a refresh token the hub issued (used and dead ones too) or a
        genuine access token. "" when it carries neither: the request counts against its address."""
        form = self._parse(headers, body) or {}
        for token in (form.get("refresh_token", ""), form.get("token", "")):
            if well_formed(token):
                if did := self.db.device_of_refresh(token):
                    return did
            elif token.count(".") == 2:
                try:
                    return self.keys.verify(token, self.clock(), allow_expired=True)["did"]
                except TokenError:
                    pass
        return ""

    @staticmethod
    def slow_down(path: str, status: int, wait: int) -> tuple[int, Raw]:
        """429 (too many) or 503 (every slot taken), with Retry-After, in the shape the caller reads."""
        if path == AUTHORIZE:
            status_page = page(status, "Busy", "Wait a moment, then start again from the sizeup app.")
            status_page[1].headers["Retry-After"] = str(wait)
            return status_page
        code = "rate_limited" if status == 429 else "temporarily_unavailable"
        return oauth_error(status, code, "try again shortly", wait)

    def _tokens(self, d: dict, refresh: str) -> tuple[int, Raw]:
        body = {
            "access_token": self.keys.sign(d["email"], d["id"], self.clock()),
            "token_type": "Bearer",
            "expires_in": ACCESS_TTL_S,
            "refresh_token": refresh,
            "device_id": d["id"],
            "session_expires_at": d["ends_at"],
        }
        return 200, Raw(json.dumps(body, separators=(",", ":")).encode(), headers={"Pragma": "no-cache"})

    def token(self, ctx: Ctx):
        form = self._form(ctx)
        if form is None:
            return oauth_error(400, "invalid_request", "the body: form-encoded or JSON, under 4 KB")
        grant = form.get("grant_type", "")
        if grant == "authorization_code":
            return self._code_grant(form, ctx)
        if grant == "refresh_token":
            return self._refresh_grant(form, ctx)
        return oauth_error(400, "unsupported_grant_type", "authorization_code or refresh_token")

    @staticmethod
    def _app_version(f: dict) -> str:
        v = f.get("app_version", "")
        return v if VERSION.fullmatch(v) else ""

    def _code_grant(self, f: dict, ctx: Ctx):
        client, code, verifier = (
            self.config.client(f.get("client_id", "")),
            f.get("code", ""),
            f.get("code_verifier", ""),
        )
        if not (well_formed(code) and VERIFIER.fullmatch(verifier)):
            return oauth_error(400, "invalid_request", "code and code_verifier")
        # The code is spent NOW, whatever else is wrong with the request (a wrong client, redirect or verifier does not
        # leave it to be tried again), so every failure below is the one indistinguishable invalid_grant.
        status, row = self.db.take_code(code)
        if status == REPLAY:
            if row and row["device_id"]:
                self._revoked(
                    {"id": row["device_id"], "email": row["email"], "name": ""},
                    "authorization code replayed",
                    ctx.headers,
                    ctx.peer,
                )
            self._note(
                row["email"] if row else "",
                "refused",
                "Authorization code replayed",
                ctx.headers,
                ctx.peer,
                False,
                "POST /auth/v1/token",
            )
        if client is None:
            return oauth_error(401, "invalid_client", "unknown client")
        if f.get("redirect_uri") not in client.redirect_uris or status != OK or row is None:
            return oauth_error(400, "invalid_grant", INVALID_CODE)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        if (
            not hmac.compare_digest(challenge, row["challenge"])
            or row["client_id"] != client.id
            or row["redirect_uri"] != f["redirect_uri"]
        ):
            self._note(
                row["email"],
                "refused",
                "Device sign-in refused: the code did not match its request",
                ctx.headers,
                ctx.peer,
                False,
                "POST /auth/v1/token",
                row["session"],
            )
            return oauth_error(400, "invalid_grant", INVALID_CODE)
        p = self.people.get(row["email"])
        if p is None or not p.active or p.id != row["operator_id"]:
            return oauth_error(401, "user_inactive", INACTIVE)
        version = self._app_version(f)
        if too_old(client.platform, version):
            return oauth_error(426, "upgrade_required", "update the app")
        own = f.get("device_id", "")
        try:
            d, refresh = self.db.enroll(
                code,
                row["email"],
                row["device_name"] or f"{client.platform} device",
                client.platform,
                version,
                client.id,
                own if DEVICE_ID.fullmatch(own) else "",
                p.id,
            )
        except DeviceLimit:
            self._note(
                row["email"],
                "refused",
                f"Device sign-in refused: {MAX_DEVICES} devices already",
                ctx.headers,
                ctx.peer,
                False,
                "POST /auth/v1/token",
                row["session"],
            )
            return oauth_error(403, "device_limit", f"{MAX_DEVICES} devices are signed in: sign one out first")
        self._note(
            d["email"],
            "device_enrolled",
            f"Device {d['name']} ({d['platform']} {d['app_version'] or '?'}) " f"enrolled as {d['id']}",
            ctx.headers,
            ctx.peer,
            route="POST /auth/v1/token",
            session=row["session"],
        )
        return self._tokens(d, refresh)

    def _refresh_grant(self, f: dict, ctx: Ctx):
        token = f.get("refresh_token", "")
        did = self.db.device_of_refresh(token) if well_formed(token) else ""
        d = self.db.device(did) if did else None
        if d is None or (f.get("client_id") and f["client_id"] != d["client_id"]):
            return oauth_error(400, "invalid_grant", INVALID_REFRESH)
        if not d["active"]:
            return oauth_error(401, "device_revoked", SIGNED_OUT)
        if self._person_of(d) is None:  # checked before the token is spent: nothing is left half done
            self._revoke_stale(d["email"])
            return oauth_error(401, "user_inactive", INACTIVE)
        version = self._app_version(f)
        if too_old(d["platform"], version or d["app_version"]):
            return oauth_error(426, "upgrade_required", "update the app")
        status, d2, new = self.db.rotate(token, version)
        if status == LIMIT:
            self.log(f"mobile sign-in: a refresh token was sent again too often (device {d['id']})")
            return oauth_error(429, "rate_limited", "this token has been sent too often", CHILD_LIMIT_RETRY_S)
        if status == OK and d2 and d2["retried"]:
            self.log(f"mobile sign-in: a refresh was retried (device {d['id']}, retry {d2['retried']})")
        if status == REUSE:
            self._note(
                d["email"],
                "refused",
                f"Refresh token reused: device {d['id']} revoked",
                ctx.headers,
                ctx.peer,
                False,
                "POST /auth/v1/token",
            )
            self._revoked(d2 or d, "refresh token reused", ctx.headers, ctx.peer)
        if status == REVOKED:
            return oauth_error(401, "device_revoked", SIGNED_OUT)
        if status != OK or d2 is None:
            return oauth_error(400, "invalid_grant", INVALID_REFRESH)
        self._note(
            d2["email"],
            "refresh",
            f"Device {d2['name']} ({d2['id']}) refreshed its session",
            ctx.headers,
            ctx.peer,
            route="POST /auth/v1/token",
            throttle=(f"f:{d2['id']}", REFRESH_LOG_EVERY_S),
        )
        return self._tokens(d2, new)

    # -- revoke (RFC 7009) ----------------------------------------------------------------------------------------

    def revoke(self, ctx: Ctx):
        """The device of a refresh or access token the caller holds is signed out. Always 200: whether the token was
        good is not told (RFC 7009 2.2)."""
        f = self._form(ctx)
        if f is None:
            return oauth_error(400, "invalid_request", "the body: form-encoded or JSON, under 4 KB")
        token, did = f.get("token", ""), ""
        if well_formed(token):
            did = self.db.device_of_refresh(token)
        elif token.count(".") == 2:
            try:
                c = self.keys.verify(token, self.clock(), allow_expired=True)
                d = self.db.device(c["did"])
                did = d["id"] if d and d["email"] == c["sub"] else ""
            except TokenError:
                did = ""
        if did and (gone := self.db.revoke(did, "", "signed out")):
            self._revoked(gone, "signed out by the app", ctx.headers, ctx.peer)
        return 200, Raw(b"{}", headers={"Pragma": "no-cache"})

    # -- the link-association files -------------------------------------------------------------------------------

    def _public_json(self, obj) -> tuple[int, Raw]:
        return 200, Raw(
            json.dumps(obj, separators=(",", ":")).encode(),
            headers={"Cache-Control": f"public, max-age={WELL_KNOWN_MAX_AGE}"},
        )

    @staticmethod
    def _absent() -> tuple[int, Raw]:
        from .errors import body

        return 404, Raw(body("not_found", "no such endpoint"))

    def apple(self, ctx: Ctx):
        c = self.config
        if not (c.apple_team_id and c.apple_bundle_ids):
            return self._absent()
        apps = [f"{c.apple_team_id}.{b}" for b in c.apple_bundle_ids]
        paths = sorted(
            {
                urlsplit(u).path
                for cl in c.clients
                if cl.platform == "ios"
                for u in cl.redirect_uris
                if u.startswith("https://") and urlsplit(u).path
            }
        )
        return self._public_json(
            {
                "applinks": {"details": [{"appIDs": apps, "components": [{"/": p} for p in paths]}]},
                "webcredentials": {"apps": apps},
            }
        )

    def android(self, ctx: Ctx):
        c = self.config
        if not (c.android_package and c.android_sha256):
            return self._absent()
        return self._public_json(
            [
                {
                    "relation": ["delegate_permission/common.handle_all_urls"],
                    "target": {
                        "namespace": "android_app",
                        "package_name": c.android_package,
                        "sha256_cert_fingerprints": list(c.android_sha256),
                    },
                }
            ]
        )

    # -- Settings > Users: devices (sizeup/api/v1/devadmin.py) ----------------------------------------------------

    def list_devices(self, email: str = "") -> list[dict]:
        return self.db.devices(email)

    def revoke_device(self, did: str, by: str, why: str = "revoked in Settings") -> dict | None:
        d = self.db.revoke(did, by, why)
        if d is not None:
            self._revoked(d, f"{why} by {by}" if by else why)
        return d
