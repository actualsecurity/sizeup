"""The app's device sign-in (#558, docs/mobile-api.md section 3.3): Access hands off to hub-issued per-device tokens.

The values are invented (example.org, made-up ids and secrets). The service runs against a real hub.sqlite (MonitorDb)
and, for the console's half, a real hub app with real operators. Cloudflare Access is a fake that names the person in
X-Test-User (its verifier is tested in test_cloud_access.py)."""

from __future__ import annotations

import base64
import hashlib
import html
import hmac
import http.client
import json
import re
import secrets
import socket
import sqlite3
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from types import SimpleNamespace

import pytest

from sizeup.api.v1 import auth as auth_mod
from sizeup.api.v1 import devadmin
from sizeup.api.v1.auth import AuthConfig, AuthService, Client
from sizeup.api.v1.devices import ABSOLUTE_S, IDLE_S, MAX_DEVICES, DeviceDb
from sizeup.api.v1.handler import V1
from sizeup.api.v1 import limits as limits_mod
from sizeup.api.v1.devices import MAX_CHILDREN
from sizeup.api.v1.limits import Limits
from sizeup.web import server as server_mod
from sizeup.api.v1.people import People
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.routes import ROUTES, Route
from sizeup.api.v1.switches import Switches
from sizeup.api.v1.tokens import ACCESS_TTL_S, ENV, Keys, TokenError
from sizeup.api.v1.wire import make_auth
from sizeup.cloud.access import Identity
from sizeup.cloud.hubstore import MonitorDb
from sizeup.web.server import WebServer

SECRET = "k1-0123456789abcdefghijklmnopqrstuvwxyz-example"  # invented: 32+ characters
SECRET2 = "k2-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-example"
CLIENT = "sizeup-ios"
LINK = "https://hub.example.org/app/callback"
SCHEME = "org.example.sizeup:/callback"
CASEY, RIVA, OTIS, EVE = ("casey@example.org", "riva@example.org", "otis@example.org", "eve@example.org")
UA = "sizeup/1.2.0 (iPhone; iOS 18.1) CFNetwork"


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class FakeAccess:
    """Cloudflare Access as far as authorize goes: the person X-Test-User names, with an Access session id."""

    def identify(self, headers):
        e = headers.get("X-Test-User")
        return Identity(email=e, session=headers.get("X-Test-Session") or "sess-1") if e else None


class Directory:
    """Settings > Users as the service reads it: {email: {name, role, active}} and the settings rev."""

    def __init__(self):
        self.rows = {
            CASEY: {"id": 1, "name": "Casey Rivera", "role": "dispatcher", "active": 1},
            RIVA: {"id": 2, "name": "Riva Stone", "role": "app_admin", "active": 1},
            OTIS: {"id": 3, "name": "Otis Lane", "role": "viewer", "active": 1},
        }
        self.rev = 1

    def set(self, email, **kw):
        new = {"id": 100 + self.rev, "name": email, "role": "dispatcher", "active": 1}
        self.rows[email] = {**self.rows.get(email, new), **kw}
        self.rev += 1


class SettingsOf:
    """The CAD as far as the handler's role check goes: Settings.standing_readonly over the directory."""

    def __init__(self, directory):
        self.dir, self.clock = directory, time.time
        self.settings = self

    def state(self, *a):
        return {}

    def standing_readonly(self, email):
        r = self.dir.rows.get(email) or {"role": "viewer", "active": 1}
        may = r["role"] if r["active"] else "viewer"
        return {"email": email, "role": r["role"], "active": bool(r["active"]), "may": may, "bootstrap": False}


SAME_ORIGIN = {"Sec-Fetch-Site": "same-origin"}


def fields(raw: bytes) -> dict:
    """The confirm page's hidden fields, as a browser would post them."""
    return {k: html.unescape(v) for k, v in re.findall(r'<input type=hidden name="(\w+)" value="([^"]*)">', raw.decode())}


def confirmed(v1, query: str, headers: dict):
    """authorize, and the person pressing the page's button: the POST's answer (the page's, when it is a refusal)."""
    s, raw, ctype, out = v1.respond("GET", "/auth/v1/authorize", query, headers, "198.51.100.7")
    if s != 200:
        return s, raw, ctype, out
    body = urllib.parse.urlencode(fields(raw)).encode()
    return v1.respond("POST", "/auth/v1/authorize", "", {**headers, **SAME_ORIGIN}, "198.51.100.7", lambda n: body)


class Rig:
    """A service over a real in-memory hub.sqlite, a clock, a directory and an activity list."""

    def __init__(self, auth_on=True, clients=None):
        self.clock, self.dir, self.activity, self.logs = Clock(), Directory(), [], []
        self.pace = Clock(0.0)  # the rate limits' clock: each call moves it on (see `walk`), unless a test holds it
        self.walk = 10.0
        self.flags = {"auth": auth_on}
        self.switches = Switches(lambda: True, lambda: self.flags)
        self.mdb = MonitorDb(":memory:")
        self.db = DeviceDb(self.mdb, self.clock)
        self.keys = Keys({"k1": SECRET})
        self.config = AuthConfig(
            clients
            or (
                Client(CLIENT, "ios", (LINK, SCHEME)),
                Client("sizeup-android", "android", ("https://hub.example.org/app/android",)),
            ),
            "ABCDE12345",
            ("org.example.sizeup",),
            "org.example.sizeup",
            ("AA:" * 31 + "AA",),
        )
        self.svc = AuthService(
            self.db,
            self.keys,
            People(lambda e: self.dir.rows.get(e), lambda: self.dir.rev),
            FakeAccess(),
            self.config,
            self.switches,
            lambda *a: self.activity.append(a),
            self.logs.append,
            self.clock,
            allow_schemes=True,  # (the loopback tool's: the deployed rule has its own test)
        )
        self.v1 = V1(switches=self.switches, auth=self.svc, log=self.logs.append, limits=Limits(8, 16, self.pace),
                     cad=SettingsOf(self.dir))

    # -- one request through the real handler ---------------------------------------------------------------------

    def call(self, method, path, query="", headers=None, body=None, peer="198.51.100.7"):
        h = {"User-Agent": UA, "Cf-Connecting-Ip": peer, **(headers or {})}
        data = body if isinstance(body, bytes) else urllib.parse.urlencode(body or {}).encode()
        self.pace.t += self.walk
        status, raw, ctype, out = self.v1.respond(
            method, path, query, h, peer, lambda limit: data if len(data) <= limit else None
        )
        return status, raw, ctype, out

    def authorize(self, who=CASEY, verifier=None, state="st-1", redirect=LINK, client=CLIENT, press=True, **extra):
        verifier = verifier or secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        q = {
            "response_type": "code",
            "client_id": client,
            "redirect_uri": redirect,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": state,
            "device_name": "Casey's phone",
            **extra,
        }
        headers = {"X-Test-User": who} if who else {}
        s, raw, ctype, out = self.call("GET", "/auth/v1/authorize", urllib.parse.urlencode(q), headers)
        if s == 200 and press:  # the person presses the confirm page's button
            s, raw, ctype, out = self.call("POST", "/auth/v1/authorize", "", {**headers, **SAME_ORIGIN}, fields(raw))
        return s, raw, out, verifier

    def code_of(self, out) -> tuple[str, str]:
        loc = urllib.parse.urlsplit(out["Location"])
        qs = urllib.parse.parse_qs(loc.query)
        return qs["code"][0], qs["state"][0]

    def exchange(self, code, verifier, redirect=LINK, client=CLIENT, **extra):
        s, raw, ctype, out = self.call(
            "POST",
            "/auth/v1/token",
            body={
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
                "client_id": client,
                "redirect_uri": redirect,
                "app_version": "1.2.0",
                **extra,
            },
        )
        return s, json.loads(raw), out

    def refresh(self, token, **extra):
        s, raw, ctype, out = self.call(
            "POST", "/auth/v1/token", body={"grant_type": "refresh_token", "refresh_token": token, **extra}
        )
        return s, json.loads(raw), out

    def sign_in(self, who=CASEY, **kw) -> dict:
        s, raw, out, verifier = self.authorize(who, **kw)
        assert s == 302, raw
        code, _ = self.code_of(out)
        status, tok, _ = self.exchange(code, verifier)
        assert status == 200, tok
        return tok

    def api(self, path="/api/v1/me", token=None, headers=None, method="GET"):
        h = {**({"Authorization": f"Bearer {token}"} if token else {}), **(headers or {})}
        s, raw, ctype, out = self.call(method, path, headers=h)
        return s, json.loads(raw)


@pytest.fixture
def rig():
    return Rig()


def code(r):
    return r[1]["error"]["code"] if "error" in r[1] and isinstance(r[1]["error"], dict) else r[1].get("error")


# -- the tokens ------------------------------------------------------------------------------------------------------


def forge(header: dict, payload: dict, secret=SECRET) -> str:
    """A token as an attacker with the algorithm wrong but a MAC that would be right for HS256 builds it."""
    e = lambda o: base64.urlsafe_b64encode(json.dumps(o, separators=(",", ":")).encode()).rstrip(b"=").decode()
    h, p = e(header), e(payload)
    sig = base64.urlsafe_b64encode(hmac.new(secret.encode(), f"{h}.{p}".encode(), hashlib.sha256).digest()).rstrip(b"=")
    return f"{h}.{p}.{sig.decode()}"


def test_a_token_has_kid_sub_did_iat_exp_and_verifies_within_its_lifetime():
    keys, now = Keys({"k1": SECRET}), 1_800_000_000.0
    t = keys.sign(CASEY, "dv0123456789abcdef", now)
    h, p, s = t.split(".")
    pad = lambda x: x + "=" * (-len(x) % 4)
    assert json.loads(base64.urlsafe_b64decode(pad(h))) == {"alg": "HS256", "kid": "k1", "typ": "at+jwt"}
    assert json.loads(base64.urlsafe_b64decode(pad(p))) == {
        "sub": CASEY,
        "did": "dv0123456789abcdef",
        "iat": int(now),
        "exp": int(now) + ACCESS_TTL_S,
    }
    assert ACCESS_TTL_S == 900
    assert keys.verify(t, now + 899)["sub"] == CASEY
    with pytest.raises(TokenError) as e:
        keys.verify(t, now + 900 + 31)
    assert e.value.expired
    assert keys.verify(t, now + 900 + 29)["did"] == "dv0123456789abcdef"  # the leeway is under a minute
    assert keys.verify(t, now + 5000, allow_expired=True)["sub"] == CASEY  # a logout still proves the device


def test_the_algorithm_is_fixed_whatever_the_header_says():
    now = 1_800_000_000.0
    payload = {"sub": CASEY, "did": "dv0123456789abcdef", "iat": int(now), "exp": int(now) + 900}
    keys = Keys({"k1": SECRET})
    good = forge({"alg": "HS256", "kid": "k1", "typ": "at+jwt"}, payload)
    assert keys.verify(good, now)["sub"] == CASEY  # (the forge helper makes the real thing)
    for alg in ("none", "HS512", "RS256", "hs256", "HS384", ""):
        with pytest.raises(TokenError):
            keys.verify(forge({"alg": alg, "kid": "k1", "typ": "at+jwt"}, payload), now)
    with pytest.raises(TokenError):  # alg none with no signature at all
        keys.verify(
            good.rsplit(".", 1)[0].replace(
                good.split(".")[0],
                base64.urlsafe_b64encode(b'{"alg":"none","kid":"k1","typ":"at+jwt"}').rstrip(b"=").decode(),
            )
            + ".",
            now,
        )
    with pytest.raises(TokenError):  # no alg, extra header fields
        keys.verify(forge({"kid": "k1", "typ": "at+jwt"}, payload), now)
    with pytest.raises(TokenError):
        keys.verify(forge({"alg": "HS256", "kid": "k1", "typ": "at+jwt", "jku": "https://example.org/k"}, payload), now)


def test_tampered_wrong_kid_wrong_key_and_malformed_tokens_are_refused():
    now = 1_800_000_000.0
    keys = Keys({"k1": SECRET, "k2": SECRET2})
    t = keys.sign(CASEY, "dv0123456789abcdef", now)
    h, p, s = t.split(".")
    other = (
        base64.urlsafe_b64encode(
            json.dumps({"sub": OTIS, "did": "dv0123456789abcdef", "iat": int(now), "exp": int(now) + 900}).encode()
        )
        .rstrip(b"=")
        .decode()
    )
    for bad in (
        f"{h}.{other}.{s}",
        f"{h}.{p}.{s[:-2]}AA",
        f"{h}.{p}",
        "",
        "a.b.c",
        "x" * 2000,
        f"{h}.{p}.{s}.x",
        f"{h}.{p}.",
        f"{h}.!!!.{s}",
        None,
        12,
    ):
        with pytest.raises(TokenError):
            keys.verify(bad, now)
    assert Keys({"k2": SECRET}).verify(
        forge(
            {"alg": "HS256", "kid": "k2", "typ": "at+jwt"},
            {"sub": CASEY, "did": "d", "iat": int(now), "exp": int(now) + 9},
        ),
        now,
    )["sub"]
    with pytest.raises(TokenError):  # the right MAC under another key id
        Keys({"k1": SECRET}).verify(
            forge(
                {"alg": "HS256", "kid": "k9", "typ": "at+jwt"},
                {"sub": CASEY, "did": "d", "iat": int(now), "exp": int(now) + 9},
            ),
            now,
        )
    with pytest.raises(TokenError):  # signed with another secret
        Keys({"k1": SECRET}).verify(
            forge(
                {"alg": "HS256", "kid": "k1", "typ": "at+jwt"},
                {"sub": CASEY, "did": "d", "iat": int(now), "exp": int(now) + 9},
                SECRET2,
            ),
            now,
        )
    with pytest.raises(TokenError):  # issued in the future
        keys.verify(keys.sign(CASEY, "d", now + 3600), now)
    for claims in (
        {"sub": "not-an-email", "did": "d"},
        {"sub": CASEY, "did": ""},
        {"sub": CASEY, "did": "d", "exp": True},
    ):
        with pytest.raises(TokenError):
            keys.verify(
                forge({"alg": "HS256", "kid": "k1", "typ": "at+jwt"}, {"iat": int(now), "exp": int(now) + 9, **claims}),
                now,
            )


def test_two_keys_are_valid_during_a_rotation_and_the_first_signs():
    env = {ENV: f"k2:{SECRET2}, k1:{SECRET}"}
    new = Keys.load(env)
    assert new.current == "k2" and new.kids() == ["k2", "k1"]
    old_token = Keys({"k1": SECRET}).sign(CASEY, "dv0123456789abcdef", 1_800_000_000.0)
    assert new.verify(old_token, 1_800_000_001.0)["sub"] == CASEY
    assert new.sign(CASEY, "d", 1.0).startswith(
        base64.urlsafe_b64encode(b'{"alg":"HS256","kid":"k2","typ":"at+jwt"}').rstrip(b"=").decode()
    )


def test_the_key_must_be_set_and_good_or_the_sign_in_stays_off():
    logs = []
    for env in (
        {},
        {ENV: ""},
        {ENV: "k1:short"},
        {ENV: "no-colon"},
        {ENV: f"k1:{SECRET},k1:{SECRET2}"},
        {ENV: f"bad kid!:{SECRET}"},
        {ENV: f":{SECRET}"},
    ):
        assert Keys.load(env, logs.append) is None, env
    assert logs and SECRET not in " ".join(logs)  # said, never the value


# -- /api/v1: the door ------------------------------------------------------------------------------------------------


def bad_credentials(rig: Rig, device_token: str) -> dict:
    """Everything that is not a good device token, as a (headers) dict, with the code each must answer."""
    now = rig.clock()
    payload = {"sub": CASEY, "did": "dv0123456789abcdef", "iat": int(now), "exp": int(now) + 900}
    head = {"alg": "HS256", "kid": "k1", "typ": "at+jwt"}
    h, p, s = device_token.split(".")
    expired = Keys({"k1": SECRET}).sign(
        CASEY, device_token and rig.svc.keys.verify(device_token, now)["did"], now - 3600
    )
    return {
        "no token": ({}, "unauthorized"),
        "expired": ({"Authorization": f"Bearer {expired}"}, "token_expired"),
        "tampered": ({"Authorization": f"Bearer {h}.{p}.{s[:-3]}AAA"}, "unauthorized"),
        "wrong kid": ({"Authorization": "Bearer " + forge({**head, "kid": "k9"}, payload)}, "unauthorized"),
        "alg none": ({"Authorization": "Bearer " + forge({**head, "alg": "none"}, payload)}, "unauthorized"),
        "alg HS512": ({"Authorization": "Bearer " + forge({**head, "alg": "HS512"}, payload)}, "unauthorized"),
        "alg RS256": ({"Authorization": "Bearer " + forge({**head, "alg": "RS256"}, payload)}, "unauthorized"),
        "signed with another key": ({"Authorization": "Bearer " + forge(head, payload, SECRET2)}, "unauthorized"),
        "a station bearer": ({"Authorization": "Bearer sz1.pcfd-hq." + "A" * 43}, "unauthorized"),
        "a feed-style bearer": ({"Authorization": "Bearer " + secrets.token_urlsafe(32)}, "unauthorized"),
        "basic auth": ({"Authorization": "Basic " + base64.b64encode(b"casey:pw").decode()}, "unauthorized"),
        "an Access cookie": (
            {"Cookie": "CF_Authorization=eyJhbGciOiJSUzI1NiJ9.e30.c2ln", "X-Test-User": CASEY},
            "unauthorized",
        ),
        "an Access header": (
            {"Cf-Access-Jwt-Assertion": "eyJhbGciOiJSUzI1NiJ9.e30.c2ln", "X-Test-User": CASEY},
            "unauthorized",
        ),
        "the token in a cookie": ({"Cookie": f"token={device_token}"}, "unauthorized"),
        "an empty bearer": ({"Authorization": "Bearer "}, "unauthorized"),
    }


def device_routes(rig=None):
    """Every route that needs a person, from the table. With a rig: serve them all (their flags on, handlers that only
    answer), so what is tested is who gets in."""
    routes = [r for r in ROUTES if r.need != "public"]
    if rig is not None:
        rig.flags.update({r.flag: True for r in routes})
        rig.v1 = V1([r._replace(handler=lambda ctx: (200, {})) for r in routes] + rig.svc.routes(),
                    switches=rig.switches, resolver=rig.svc.resolve, limits=Limits(8, 16, rig.pace),
                    cad=SettingsOf(rig.dir))
    return routes


def test_a_good_token_reaches_me_with_the_role_the_settings_have_now(rig):
    tok = rig.sign_in(CASEY)
    s, body = rig.api(token=tok["access_token"])
    assert s == 200 and body == {
        "email": CASEY,
        "name": "Casey Rivera",
        "role": "dispatcher",
        "tier": "dispatch",
        "device_id": tok["device_id"],
    }
    rig.dir.set(CASEY, role="viewer", name="Casey R.")
    assert rig.api(token=tok["access_token"])[1]["role"] == "viewer"  # the very next request


def test_every_device_route_is_a_401_for_every_bad_credential(rig):
    tok = rig.sign_in(CASEY)
    cases = bad_credentials(rig, tok["access_token"])
    for route in device_routes(rig):
        path = route.path.replace("{id}", "x").replace("{key}", "x").replace("{page}", "1")
        for name, (headers, want) in cases.items():
            s, body = rig.api(path, headers=headers, method=route.method)
            assert (s, body["error"]["code"]) == (401, want), (route.path, name)
        s, body = rig.api(path, tok["access_token"], method=route.method)
        assert s == (403 if route.role == "app" else 200), route.path  # and the good one still works (CASEY: no admin)


def test_a_revoked_device_and_a_deactivated_user_are_a_401_on_every_device_route(rig):
    revoked, gone = rig.sign_in(CASEY), rig.sign_in(OTIS)
    rig.svc.revoke_device(revoked["device_id"], RIVA)
    rig.dir.set(OTIS, active=0)
    first = True
    for route in device_routes(rig):
        path = route.path.replace("{id}", "x").replace("{key}", "x").replace("{page}", "1")
        was = rig.api(path, revoked["access_token"], method=route.method)
        assert was[1]["error"]["code"] == "device_revoked"
        # the first call after the deactivation says why, and revokes the device; from then on it is a revoked one
        got = rig.api(path, gone["access_token"], method=route.method)
        assert got[1]["error"]["code"] == ("user_inactive" if first else "device_revoked")
        assert was[0] == got[0] == 401
        first = False


def test_a_revoke_or_a_deactivation_takes_effect_on_the_next_request(rig):
    a, b = rig.sign_in(CASEY), rig.sign_in(CASEY, device_name="tablet")
    assert rig.api(token=a["access_token"])[0] == rig.api(token=b["access_token"])[0] == 200
    rig.svc.revoke_device(a["device_id"], CASEY, "signed out")
    assert rig.api(token=a["access_token"])[1]["error"]["code"] == "device_revoked"  # same instant, same token
    assert rig.api(token=b["access_token"])[0] == 200  # the other device is not
    rig.dir.set(CASEY, active=0)
    assert rig.api(token=b["access_token"])[1]["error"]["code"] == "user_inactive"
    assert [d["active"] for d in rig.db.devices(CASEY)] == [False, False]  # and the net revoked it
    rig.dir.set(CASEY, active=1)
    assert rig.api(token=b["access_token"])[1]["error"]["code"] == "device_revoked"  # coming back does not revive it


def test_a_token_for_an_email_that_left_the_list_or_a_changed_email_is_refused(rig):
    t = rig.sign_in(CASEY)
    del rig.dir.rows[CASEY]
    rig.dir.rev += 1
    assert rig.api(token=t["access_token"])[1]["error"]["code"] == "user_inactive"  # never re-added, never a role


def test_a_device_whose_token_names_another_person_is_refused(rig):
    t = rig.sign_in(CASEY)
    did = rig.svc.keys.verify(t["access_token"], rig.clock())["did"]
    other = rig.keys.sign(OTIS, did, rig.clock())  # the right MAC, the wrong owner
    assert rig.api(token=other)[1]["error"]["code"] == "unauthorized"


def test_a_role_below_the_routes_is_refused_and_never_runs_the_handler(rig):
    ran = []

    def handler(ctx):
        ran.append(ctx.principal.email)
        return 200, {"ok": True}

    routes = [
        Route("GET", "/api/v1/disp", handler, "device", "auth", "dispatch"),
        Route("GET", "/api/v1/adm", handler, "device", "auth", "app"),
        Route("GET", "/api/v1/rd", handler, "device", "auth", "read"),
    ]
    v1 = V1(routes, switches=rig.switches, resolver=rig.svc.resolve, cad=SettingsOf(rig.dir))
    tok = {e: rig.sign_in(e)["access_token"] for e in (OTIS, CASEY, RIVA)}
    want = {OTIS: (403, 403, 200), CASEY: (200, 403, 200), RIVA: (200, 200, 200)}
    for email, expect in want.items():
        got = tuple(
            v1.respond("GET", p, "", {"Authorization": f"Bearer {tok[email]}"})[0]
            for p in ("/api/v1/disp", "/api/v1/adm", "/api/v1/rd")
        )
        assert got == expect, email
    assert (
        ran.count(OTIS) == 1
        and "forbidden" in v1.respond("GET", "/api/v1/adm", "", {"Authorization": f"Bearer {tok[OTIS]}"})[1].decode()
    )
    # nobody to ask the role of (no CAD): refused, whoever the resolver says it is
    v1 = V1(routes, switches=rig.switches, resolver=lambda h: Principal("dv0123456789abcdef", CASEY))
    assert [v1.respond("GET", p, "", {})[0] for p in ("/api/v1/disp", "/api/v1/rd")] == [403, 403]


# -- authorize and token ---------------------------------------------------------------------------------------------


def test_authorize_redirects_to_the_app_with_a_code_and_the_state(rig):
    s, raw, out, verifier = rig.authorize(CASEY, state="abc 123&x=1")
    assert s == 302 and raw == b"" and out["Cache-Control"] == "no-store"
    code, state = rig.code_of(out)
    assert (
        out["Location"].startswith(LINK + "?") and state == "abc 123&x=1" and re.fullmatch(r"[A-Za-z0-9_-]{43}", code)
    )
    s, raw, out, _ = rig.authorize(CASEY, redirect=SCHEME)
    assert s == 302 and out["Location"].startswith(SCHEME + "?code=")
    with rig.mdb._lock:  # stored hashed
        stored = rig.mdb.db.execute("SELECT hash FROM mobile_codes").fetchall()
    assert len(stored) == 2 and code not in json.dumps(stored)


def test_authorize_refuses_with_a_page_never_a_redirect(rig):
    good, _, _, _ = rig.authorize(CASEY)
    assert good == 302
    cases = {
        "no Access person": rig.authorize(None)[:2],
        "unknown user": rig.authorize(EVE)[:2],
        "an unknown client": rig.authorize(CASEY, client="evil-app")[:2],
        "a redirect not on the list": rig.authorize(CASEY, redirect="https://evil.example.com/cb")[:2],
        "a prefix of a good redirect": rig.authorize(CASEY, redirect=LINK + "/../x")[:2],
        "a redirect with a suffix": rig.authorize(CASEY, redirect=LINK + "?next=https://evil.example.com")[:2],
        "http": rig.authorize(CASEY, redirect=LINK.replace("https", "http"))[:2],
        "a no-S256 challenge": rig.authorize(CASEY, code_challenge_method="plain")[:2],
        "a short challenge": rig.authorize(CASEY, code_challenge="abc")[:2],
        "no state": rig.authorize(CASEY, state="")[:2],
        "a huge state": rig.authorize(CASEY, state="s" * 600)[:2],
        "token flow": rig.authorize(CASEY, response_type="token")[:2],
    }
    for name, (s, raw) in cases.items():
        assert s in (400, 401, 403) and raw.startswith(b"<!doctype html>"), name
    out = rig.call("GET", "/auth/v1/authorize", "")  # nothing at all
    assert out[0] == 400 and "Location" not in out[3]
    rig.dir.set(OTIS, active=0)
    s, raw, out, _ = rig.authorize(OTIS)
    assert s == 403 and b"deactivated" in raw and "Location" not in out
    assert b"evil" not in b"".join(r for _, r in cases.values())  # nothing the request said is echoed
    assert out["Content-Security-Policy"].startswith("default-src 'none'") and out["X-Frame-Options"] == "DENY"
    assert rig.call("PUT", "/auth/v1/authorize")[0] == 405 and rig.call("POST", "/auth/v1/authorize")[0] == 403
    refused = [a for a in rig.activity if a[1] == "refused"]
    assert [a[0] for a in refused] == [EVE, OTIS] and all(
        a[3] == "198.51.100.7" and a[4] == UA and not a[5] for a in refused
    )


def test_the_whole_flow_gives_a_device_and_tokens(rig):
    s, raw, out, verifier = rig.authorize(CASEY)
    c, _ = rig.code_of(out)
    status, tok, h = rig.exchange(c, verifier)
    assert status == 200 and h["Cache-Control"] == "no-store" and h["Pragma"] == "no-cache"
    assert (
        tok["token_type"] == "Bearer" and tok["expires_in"] == 900 and re.fullmatch(r"dv[0-9a-f]{16}", tok["device_id"])
    )
    claims = rig.keys.verify(tok["access_token"], rig.clock())
    assert (claims["sub"], claims["did"]) == (CASEY, tok["device_id"])
    d = rig.db.device(tok["device_id"])
    assert (d["email"], d["name"], d["platform"], d["app_version"], d["client_id"]) == (
        CASEY,
        "Casey's phone",
        "ios",
        "1.2.0",
        CLIENT,
    )
    enrolled = [a for a in rig.activity if a[1] == "device_enrolled"]
    assert len(enrolled) == 1 and tok["device_id"] in enrolled[0][2] and enrolled[0][3:5] == ("198.51.100.7", UA)
    assert enrolled[0][7] == "sess-1"  # the Access session
    with rig.mdb._lock:
        rows = rig.mdb.db.execute("SELECT hash FROM mobile_refresh").fetchall()
    assert tok["refresh_token"] not in json.dumps(rows) and len(rows[0][0]) == 64  # sha256 only


def test_a_json_body_works_too_and_junk_does_not(rig):
    s, raw, out, verifier = rig.authorize(CASEY)
    c, _ = rig.code_of(out)
    body = json.dumps(
        {
            "grant_type": "authorization_code",
            "code": c,
            "code_verifier": verifier,
            "client_id": CLIENT,
            "redirect_uri": LINK,
        }
    ).encode()
    s, raw, _, _ = rig.call("POST", "/auth/v1/token", headers={"Content-Type": "application/json"}, body=body)
    assert s == 200
    for junk in (b"\xff\xfe", b"[1,2]", b"grant_type", b"a=1&a=2&" + b"x=1&" * 40):
        s, raw, _, _ = rig.call("POST", "/auth/v1/token", body=junk)
        assert s == 400 and json.loads(raw)["error"] == "invalid_request", junk
    assert rig.call("POST", "/auth/v1/token", body=b"x" * 5000)[0] == 400  # over 4 KB
    s, raw, _, _ = rig.call("POST", "/auth/v1/token", body={"grant_type": "password"})
    assert (s, json.loads(raw)["error"]) == (400, "unsupported_grant_type")


def test_a_code_replay_is_refused_and_revokes_the_device_it_made(rig):
    s, raw, out, verifier = rig.authorize(CASEY)
    c, _ = rig.code_of(out)
    status, tok, _ = rig.exchange(c, verifier)
    assert status == 200 and rig.api(token=tok["access_token"])[0] == 200
    status, err, _ = rig.exchange(c, verifier)
    assert (status, err["error"]) == (400, "invalid_grant")
    assert rig.api(token=tok["access_token"])[1]["error"]["code"] == "device_revoked"  # the first one's tokens are dead
    assert rig.refresh(tok["refresh_token"])[1]["error"] in ("device_revoked", "invalid_grant")
    assert any(a[1] == "revoked" for a in rig.activity) and any(a[1] == "refused" for a in rig.activity)


def test_a_wrong_pkce_verifier_a_wrong_redirect_and_a_wrong_client_are_refused(rig):
    for tweak in (
        {"verifier": secrets.token_urlsafe(48)},
        {"redirect": SCHEME},
        {"redirect": "https://evil.example.com/cb"},
        {"client": "sizeup-android"},
        {"client": "nope"},
    ):
        s, raw, out, verifier = rig.authorize(CASEY)
        c, _ = rig.code_of(out)
        status, err, _ = rig.exchange(
            c, tweak.get("verifier", verifier), tweak.get("redirect", LINK), tweak.get("client", CLIENT)
        )
        assert status in (400, 401) and err["error"] in ("invalid_grant", "invalid_request", "invalid_client"), tweak
        assert "access_token" not in err
        status, err, _ = rig.exchange(c, verifier)  # the code is spent, even for the owner
        assert (status, err["error"]) == (400, "invalid_grant"), tweak
    assert rig.db.devices(CASEY) == []  # no device was ever made
    s, raw, out, verifier = rig.authorize(CASEY)  # a PKCE verifier too short or odd
    c, _ = rig.code_of(out)
    for v in ("short", "x" * 200, "a b" * 20):
        assert rig.exchange(c, v)[1]["error"] == "invalid_request"


def test_an_expired_code_is_refused(rig):
    s, raw, out, verifier = rig.authorize(CASEY)
    c, _ = rig.code_of(out)
    rig.clock.t += 61
    status, err, _ = rig.exchange(c, verifier)
    assert (status, err["error"]) == (400, "invalid_grant") and rig.db.devices(CASEY) == []
    s, raw, out, verifier = rig.authorize(CASEY)  # 59 s is fine
    c, _ = rig.code_of(out)
    rig.clock.t += 59
    assert rig.exchange(c, verifier)[0] == 200


def test_a_made_up_code_is_refused(rig):
    status, err, _ = rig.exchange(secrets.token_urlsafe(32), secrets.token_urlsafe(48))
    assert (status, err["error"]) == (400, "invalid_grant")
    assert rig.exchange("short", secrets.token_urlsafe(48))[1]["error"] == "invalid_request"


def test_the_fourth_device_is_refused_with_a_clear_code_and_a_revoke_frees_a_slot(rig):
    toks = [rig.sign_in(CASEY, device_name=f"phone {i}") for i in range(MAX_DEVICES)]
    s, raw, out, verifier = rig.authorize(CASEY)
    assert s == 403 and b"3 devices" in raw and "Location" not in out  # refused at the door ...
    rig.db.put_code(
        c := secrets.token_urlsafe(32),
        CASEY,
        "s",
        base64.urlsafe_b64encode(hashlib.sha256(b"v" * 50).digest()).rstrip(b"=").decode(),
        CLIENT,
        LINK,
        "fourth",
        rig.dir.rows[CASEY]["id"],
    )  # ... and again at the token
    status, err, _ = rig.exchange(c, "v" * 50)
    assert (status, err["error"]) == (403, "device_limit") and len(rig.db.devices(CASEY)) == 3
    assert rig.sign_in(RIVA)  # another person has their own 3
    rig.svc.revoke_device(toks[0]["device_id"], RIVA)  # an admin's revoke frees one
    assert rig.sign_in(CASEY, device_name="the new one")["device_id"] not in {t["device_id"] for t in toks}
    s, raw, out, verifier = rig.authorize(CASEY)
    assert s == 403


def test_signing_in_again_with_the_same_device_keeps_its_slot(rig):
    toks = [rig.sign_in(CASEY, device_name=f"phone {i}") for i in range(MAX_DEVICES)]
    s, raw, out, verifier = rig.authorize(CASEY, device_id=toks[1]["device_id"])  # at its 180-day limit, say
    assert s == 302
    c, _ = rig.code_of(out)
    status, tok, _ = rig.exchange(c, verifier, device_id=toks[1]["device_id"])
    assert status == 200 and tok["device_id"] == toks[1]["device_id"] and len(rig.db.devices(CASEY)) == 3
    assert rig.refresh(toks[1]["refresh_token"])[1]["error"] == "invalid_grant"  # the old tokens are gone
    s, raw, out, verifier = rig.authorize(CASEY, device_id=toks[1]["device_id"])
    c, _ = rig.code_of(out)
    assert (
        rig.exchange(c, verifier, device_id=rig.sign_in(RIVA)["device_id"])[1]["error"] == "device_limit"
    )  # not another's


# -- refresh ---------------------------------------------------------------------------------------------------------


def test_a_refresh_rotates_the_token_and_the_new_pair_works(rig):
    t0 = rig.sign_in(CASEY)
    rig.clock.t += 800
    status, t1, h = rig.refresh(t0["refresh_token"], app_version="1.3.0")
    assert status == 200 and t1["refresh_token"] != t0["refresh_token"] and t1["device_id"] == t0["device_id"]
    assert rig.api(token=t1["access_token"])[0] == 200 and rig.db.device(t0["device_id"])["app_version"] == "1.3.0"
    status, t2, _ = rig.refresh(t1["refresh_token"])
    assert status == 200 and len({t0["refresh_token"], t1["refresh_token"], t2["refresh_token"]}) == 3
    rig.clock.t += 200  # 1000 s after t0 was issued
    assert rig.api(token=t0["access_token"])[1]["error"]["code"] == "token_expired"  # the 15 minutes are real
    assert rig.api(token=t2["access_token"])[0] == 200


def test_a_refresh_token_used_twice_revokes_the_device(rig):
    t0 = rig.sign_in(CASEY)
    t1 = rig.refresh(t0["refresh_token"])[1]
    t2 = rig.refresh(t1["refresh_token"])[1]  # the child is presented: t0 is dead
    status, err, _ = rig.refresh(t0["refresh_token"])
    assert (status, err["error"]) == (400, "invalid_grant")
    assert rig.refresh(t2["refresh_token"])[1]["error"] == "invalid_grant"  # the app's own is dead too
    assert rig.api(token=t2["access_token"])[1]["error"]["code"] == "device_revoked"
    d = rig.db.device(t0["device_id"])
    assert not d["active"] and d["revoked_why"] == "refresh token reused"
    kinds = [(a[1], a[5]) for a in rig.activity]
    assert ("refused", False) in kinds and ("revoked", True) in kinds


def test_a_refresh_token_idles_out_after_30_days_and_ends_after_180(rig):
    t0 = rig.sign_in(CASEY)
    rig.clock.t += IDLE_S + 1
    assert rig.refresh(t0["refresh_token"])[1]["error"] == "invalid_grant"  # idle: sign in again
    t0 = rig.sign_in(CASEY, device_name="other")
    t, last = 0, t0
    while t < ABSOLUTE_S - IDLE_S:  # a person who uses it every 29 days
        rig.clock.t += 29 * 86400
        t += 29 * 86400
        last = rig.refresh(last["refresh_token"])[1]
        assert "refresh_token" in last
    rig.clock.t = rig.db.device(t0["device_id"])["created"] + ABSOLUTE_S + 1
    assert rig.refresh(last["refresh_token"])[1]["error"] == "invalid_grant"  # 180 days from the sign-in, used or not


def test_a_refresh_for_a_deactivated_person_or_revoked_device_is_a_clear_401(rig):
    a, b = rig.sign_in(CASEY), rig.sign_in(OTIS)
    rig.svc.revoke_device(a["device_id"], RIVA)
    status, err, _ = rig.refresh(a["refresh_token"])  # its refresh tokens were deleted with it
    assert (status, err["error"]) == (400, "invalid_grant")
    rig.dir.set(OTIS, active=0)
    status, err, _ = rig.refresh(b["refresh_token"])
    assert (status, err["error"]) == (401, "user_inactive") and not rig.db.device(b["device_id"])["active"]
    assert rig.refresh("nonsense")[1]["error"] == "invalid_grant"
    assert rig.refresh(secrets.token_urlsafe(32))[1]["error"] == "invalid_grant"
    assert rig.refresh(a["refresh_token"], client_id="sizeup-android")[1]["error"] == "invalid_grant"


def test_an_app_below_the_minimum_version_is_told_to_upgrade_without_losing_its_token(rig, monkeypatch):
    t0 = rig.sign_in(CASEY)
    monkeypatch.setitem(auth_mod.MIN_APP, "ios", "2.0.0")
    status, err, _ = rig.refresh(t0["refresh_token"], app_version="1.9.9")
    assert (status, err["error"]) == (426, "upgrade_required")
    assert rig.refresh(t0["refresh_token"], app_version="2.0.0")[0] == 200  # the token was not spent
    s, raw, out, verifier = rig.authorize(CASEY, device_name="x")
    c, _ = rig.code_of(out)
    assert rig.exchange(c, verifier)[0] == 426  # 1.2.0 at sign-in too


def test_the_refresh_is_in_the_activity_log_once_a_day_not_each_time(rig):
    t = rig.sign_in(CASEY)
    for _ in range(5):
        t = rig.refresh(t["refresh_token"])[1]
    assert [a[1] for a in rig.activity].count("refresh") == 1
    rig.clock.t += 86400 + 1
    rig.refresh(t["refresh_token"])
    assert [a[1] for a in rig.activity].count("refresh") == 2


def test_refresh_does_not_write_last_seen_on_every_request_but_touch_is_throttled(rig):
    t = rig.sign_in(CASEY)
    first = rig.db.device(t["device_id"])["last_seen"]
    rig.clock.t += 10
    rig.api(token=rig.refresh(t["refresh_token"])[1]["access_token"])
    rig.clock.t += 400
    rig.api(token=rig.sign_in(OTIS)["access_token"])
    d = rig.db.device(t["device_id"])
    assert d["last_seen"] > first


# -- revoke (RFC 7009) -----------------------------------------------------------------------------------------------


def revoke(rig, token, **kw):
    s, raw, ctype, out = rig.call("POST", "/auth/v1/revoke", body={"token": token, **kw})
    return s, json.loads(raw)


def test_revoke_signs_the_device_out_by_either_token_and_always_says_200(rig):
    a, b = rig.sign_in(CASEY), rig.sign_in(CASEY, device_name="tablet")
    assert revoke(rig, a["refresh_token"]) == (200, {})
    assert rig.api(token=a["access_token"])[1]["error"]["code"] == "device_revoked"
    assert rig.refresh(a["refresh_token"])[1]["error"] in ("device_revoked", "invalid_grant")
    assert revoke(rig, b["access_token"]) == (200, {})
    assert rig.api(token=b["access_token"])[1]["error"]["code"] == "device_revoked"
    for junk in (
        secrets.token_urlsafe(32),
        "garbage",
        "a.b.c",
        a["refresh_token"],
        "",
        forge(
            {"alg": "none", "kid": "k1", "typ": "at+jwt"},
            {"sub": OTIS, "did": rig.sign_in(OTIS)["device_id"], "iat": 1, "exp": 2},
        ),
    ):
        assert revoke(rig, junk) == (200, {})
    assert rig.api(token=rig.sign_in(OTIS)["access_token"])[0] == 200  # nobody else was touched
    assert [a[1] for a in rig.activity].count("revoked") == 2
    assert rig.call("POST", "/auth/v1/revoke", body=b"x" * 9000)[0] == 400


def test_revoking_an_expired_access_token_still_signs_the_device_out(rig):
    t = rig.sign_in(CASEY)
    rig.clock.t += 5000
    assert revoke(rig, t["access_token"]) == (200, {}) and not rig.db.device(t["device_id"])["active"]


def test_a_revoke_runs_the_hooks_of_the_push_endpoint_and_a_failing_hook_changes_nothing(rig):
    seen = []
    rig.svc.on_revoke.append(lambda d: seen.append(d["id"]))
    rig.svc.on_revoke.append(lambda d: 1 / 0)
    t = rig.sign_in(CASEY)
    rig.svc.revoke_device(t["device_id"], RIVA)
    assert seen == [t["device_id"]] and not rig.db.device(t["device_id"])["active"]
    assert rig.svc.revoke_device(t["device_id"], RIVA) is None  # already gone: nothing again


def hits(rig, n, peer, **body):
    return [rig.call("POST", "/auth/v1/token", body={"grant_type": "x", **body}, peer=peer) for _ in range(n)]


def test_the_token_endpoints_are_limited_per_address(rig):
    rig.walk = 0.0
    got = hits(rig, 121, "203.0.113.9")
    assert [g[0] for g in got] == [400] * 120 + [429]
    assert int(got[-1][3]["Retry-After"]) >= 1 and json.loads(got[-1][1])["error"] == "rate_limited"
    assert hits(rig, 1, "203.0.113.77")[0][0] == 400  # another address is not
    rig.pace.t += 1.0  # two a second come back
    assert [g[0] for g in hits(rig, 3, "203.0.113.9")] == [400, 400, 429]
    # an IPv6 line is its /64
    hits(rig, 120, "2001:db8:1:2::1")
    assert hits(rig, 1, "2001:db8:1:2:ffff::9")[0][0] == 429 and hits(rig, 1, "2001:db8:1:3::1")[0][0] == 400


def test_a_token_the_hub_issued_counts_against_its_device_not_the_address(rig):
    tok = rig.sign_in(CASEY)
    rig.walk = 0.0
    hits(rig, 120, "203.0.113.9")
    assert hits(rig, 1, "203.0.113.9")[0][0] == 429
    out = [rig.call("POST", "/auth/v1/token", body={"grant_type": "x", "refresh_token": tok["refresh_token"]},
                    peer="203.0.113.9")[0] for _ in range(11)]
    assert out == [400] * 10 + [429]                        # ten a minute for the device
    assert hits(rig, 1, "203.0.113.200", refresh_token=tok["refresh_token"])[0][0] == 429   # from any address
    assert hits(rig, 1, "203.0.113.200", refresh_token="x" * 43)[0][0] == 400     # a made-up one is the address's


# -- switches, flags, config --------------------------------------------------------------------------------

AUTH_PATHS = [
    ("GET", "/auth/v1/authorize"),
    ("POST", "/auth/v1/token"),
    ("POST", "/auth/v1/revoke"),
    ("GET", "/.well-known/apple-app-site-association"),
    ("GET", "/.well-known/assetlinks.json"),
    ("GET", "/api/v1/me"),
]


def test_every_auth_route_is_a_404_while_the_switch_or_the_flag_is_off_and_runs_nothing(rig):
    rig.flags["auth"] = False
    for method, path in AUTH_PATHS:
        s, raw, ctype, out = rig.call(method, path, headers={"X-Test-User": CASEY, "Authorization": "Bearer x"})
        assert (s, json.loads(raw)["error"]["code"]) == (404, "not_found"), path
        assert ctype == "application/json"
    off = V1(switches=Switches(lambda: False, lambda: {"auth": True}), auth=rig.svc)
    for method, path in AUTH_PATHS:
        assert off.respond(method, path, "", {"X-Test-User": CASEY})[0] == 404, path
    with rig.mdb._lock:
        assert not rig.mdb.db.execute("SELECT name FROM sqlite_master WHERE name LIKE 'mobile_%'").fetchall()
    rig.flags["auth"] = True  # and the flag brings it back
    assert rig.authorize(CASEY)[0] == 302


def test_without_the_service_every_auth_path_is_a_404_and_no_token_ever_verifies():
    v1 = V1(switches=Switches(lambda: True, lambda: {"auth": True}), auth=None)
    for method, path in AUTH_PATHS:
        s, raw, _, _ = v1.respond(
            method,
            path,
            "",
            {"X-Test-User": CASEY, "Authorization": "Bearer " + Keys({"k1": SECRET}).sign(CASEY, "d", 1.0)},
        )
        assert s == (401 if path == "/api/v1/me" else 404), path  # /api/v1/me has no resolver but none_yet: a 401
        assert v1.handles(path) == path.startswith("/api/v1/"), path  # ... and the rest are not v1's: as before
    for path in ("/auth/v1/nope", "/auth/v1/", "/.well-known/security.txt", "/.well-known/"):
        assert not v1.handles(path), path
    token = Keys({"k1": SECRET}).sign(CASEY, "dv0123456789abcdef", __import__("time").time())
    assert (
        v1.respond("GET", "/api/v1/me", "", {"Authorization": f"Bearer {token}"})[0] == 401
    )  # nobody resolves: none_yet


def test_the_route_table_declares_who_what_flag_and_role_for_every_route(rig):
    served = rig.svc.routes()
    for r in ROUTES + served:
        if (r.method, r.path) == ("GET", "/api/v1/meta"):
            continue
        assert (r.need == "public") == (not r.path.startswith("/api/v1/")), (r.method, r.path)
        media = r.path.startswith(("/api/v1/channels", "/api/v1/clips/"))     # the recordings (#564)
        live = r.path in ("/api/v1/changes", "/api/v1/stream")
        flag = ("auth" if r in served or r.path == "/api/v1/me" else "media" if media
                else "map_base" if r.path.startswith("/api/v1/map/base")
                 else "lookup" if r.path.startswith("/api/v1/places")
                 else "map_outlines" if r.path.startswith("/api/v1/map/outlines")
                 else "map_objects" if r.path.startswith("/api/v1/map/")
                else "incoming_page" if "incoming-page" in r.path else "stream" if live
                else "listen" if r.path.startswith("/api/v1/listen")
                else "area" if r.path.startswith(("/api/v1/area", "/api/v1/me/area"))
                else "responders" if r.path.endswith(("/responders", "/response", "/duty", "/acknowledgement"))
                else "response_location" if r.path.endswith("/rig/sharing")
                else "rigs" if "/rig" in r.path else "site_info" if "/site" in r.path
                else "profiles" if r.path.endswith("/profile") else "alert_times" if r.path.endswith("/alert-times")
                else "live_card" if r.path.endswith("/me/card")
                else "live_card_start" if r.path.endswith("/card-start")
                else "push" if r.path.startswith("/api/v1/me/")
                else "documents" if r.path.startswith("/api/v1/documents/") else "reads")
        assert r.flag == flag, (r.method, r.path)
        assert r.role in ("read", "dispatch", "app", "platform") if r.need == "device" else r.role == "", r.path
    assert {(r.method, r.path) for r in served} == {(m, p) for m, p in AUTH_PATHS if p != "/api/v1/me"} | {
        ("POST", "/auth/v1/authorize")}
    me = next(r for r in ROUTES if r.path == "/api/v1/me")
    assert (me.need, me.flag, me.role) == ("device", "auth", "read")


def test_the_association_files_come_from_config_and_are_404_until_set(rig):
    s, raw, ctype, out = rig.call("GET", "/.well-known/apple-app-site-association")
    aasa = json.loads(raw)
    assert (
        s == 200
        and ctype == "application/json"
        and aasa["applinks"]["details"]
        == [{"appIDs": ["ABCDE12345.org.example.sizeup"], "components": [{"/": "/app/callback"}]}]
    )
    assert aasa["webcredentials"] == {"apps": ["ABCDE12345.org.example.sizeup"]}
    assert "max-age" in out["Cache-Control"]
    s, raw, ctype, out = rig.call("GET", "/.well-known/assetlinks.json")
    al = json.loads(raw)
    assert s == 200 and al[0]["target"] == {
        "namespace": "android_app",
        "package_name": "org.example.sizeup",
        "sha256_cert_fingerprints": ["AA:" * 31 + "AA"],
    }
    empty = Rig(clients=(Client(CLIENT, "ios", (LINK,)),))
    empty.svc.config = AuthConfig((Client(CLIENT, "ios", (LINK,)),))
    for path in ("/.well-known/apple-app-site-association", "/.well-known/assetlinks.json"):
        s, raw, _, _ = empty.call("GET", path)
        assert (s, json.loads(raw)["error"]["code"]) == (404, "not_found"), path


# -- a real server: the console's side stays shut -----------------------------------------------------------


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None


def http(url, path, method="GET", headers=None, data=None):
    req = urllib.request.Request(url + path, method=method, headers=headers or {}, data=data)
    try:
        with urllib.request.build_opener(NoRedirect).open(req, timeout=10) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


@pytest.fixture
def served(rig):
    srv = WebServer(
        "127.0.0.1",
        0,
        {},
        lambda: {},
        lambda c: None,
        lambda i: False,
        access=FakeAccess(),
        role="hub",
        mobile=rig.switches,
        mobile_auth=rig.svc,
        cad=SimpleNamespace(cad=SettingsOf(rig.dir)),
    )
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield rig, f"http://127.0.0.1:{srv.httpd.server_address[1]}"
    srv.shutdown()


def test_the_flow_over_http_with_the_servers_real_hooks(served):
    rig, url = served
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    q = urllib.parse.urlencode(
        {
            "response_type": "code",
            "client_id": CLIENT,
            "redirect_uri": LINK,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "s1",
            "device_name": "Casey's phone",
        }
    )
    assert http(url, "/auth/v1/authorize?" + q)[0] == 401  # no Access person: a page
    status, _, raw = http(url, "/auth/v1/authorize?" + q, headers={"X-Test-User": CASEY})
    assert status == 200
    press = {"X-Test-User": CASEY, "Origin": url, "Content-Type": "application/x-www-form-urlencoded"}
    status, headers, _ = http(url, "/auth/v1/authorize", "POST", press, urllib.parse.urlencode(fields(raw)).encode())
    assert status == 302
    code = urllib.parse.parse_qs(urllib.parse.urlsplit(headers["Location"]).query)["code"][0]
    form = urllib.parse.urlencode(
        {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": verifier,
            "client_id": CLIENT,
            "redirect_uri": LINK,
            "app_version": "1.2.0",
        }
    ).encode()
    status, headers, body = http(
        url, "/auth/v1/token", "POST", {"Content-Type": "application/x-www-form-urlencoded"}, form
    )
    tok = json.loads(body)
    assert status == 200 and headers["Cache-Control"] == "no-store"
    status, _, body = http(url, "/api/v1/me", headers={"Authorization": f"Bearer {tok['access_token']}"})
    assert status == 200 and json.loads(body)["email"] == CASEY
    status, _, body = http(
        url, "/api/v1/me", headers={"X-Test-User": CASEY, "Cookie": "CF_Authorization=x"}
    )  # Access is not the door
    assert (status, json.loads(body)["error"]["code"]) == (401, "unauthorized")
    status, _, body = http(url, "/.well-known/apple-app-site-association")  # no Access, no token
    assert status == 200 and "applinks" in json.loads(body)
    assert http(url, "/auth/v1/token", "POST", data=b"")[0] == 400


def test_every_console_route_refuses_a_device_bearer(served):
    rig, url = served
    tok = rig.sign_in(CASEY)["access_token"]
    from tests.test_console_pin import route_table

    paths = sorted({r.split(": ", 1)[1] for r in route_table() if r.split(": ", 1)[1].startswith("/api/cad")})
    assert len(paths) > 50, "the scan found nothing: the pattern is stale"
    for path in paths:
        for method in ("GET", "POST"):
            for headers in (
                {"Authorization": f"Bearer {tok}"},
                {"Authorization": f"Bearer {tok}", "X-Test-User": RIVA},
            ):
                status, _, body = http(
                    url,
                    path,
                    method,
                    {**headers, "Content-Type": "application/json"},
                    b"{}" if method == "POST" else None,
                )
                assert status == 401 and json.loads(body) == {"error": "a device token is not for the console"}, (
                    method,
                    path,
                )


def test_no_v1_path_reaches_the_console_api_without_a_person(served):
    rig, url = served
    for path in ("/api/v1/me", "/api/v1/cad/state", "/api/v1/../cad/state", "/auth/v1/../cad/whoami"):
        status, _, body = http(url, path)
        assert status in (401, 404) and b"state" not in body and b"whoami" not in body, path


# -- startup writes nothing, the wiring ---------------------------------------------------------------------


def tables(path):
    db = sqlite3.connect(path)
    try:
        return {
            r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'mobile_%'")
        }
    finally:
        db.close()


@pytest.fixture
def hub(tmp_path):
    from sizeup.app import make_app
    from tests.test_cloud import hub_cfg

    cfg = hub_cfg(tmp_path, mobile_enabled=True, mobile_features=("auth",),
                  mobile_clients=((CLIENT, "ios", (LINK,)),))
    app = make_app(cfg).start()
    yield cfg, app, tmp_path
    app.stop()


def test_building_the_service_writes_nothing_and_the_tables_appear_on_the_first_sign_in(hub):
    cfg, app, tmp = hub
    svc = make_auth(
        cfg, app, FakeAccess(), Switches(lambda: True, lambda: {"auth": True}), lambda m: None, {ENV: f"k1:{SECRET}"}
    )
    assert svc is not None and app.cad.devices is svc
    path = tmp / "hub" / "hub.sqlite"
    assert tables(path) == set()  # nothing at start
    assert (
        svc.db.devices() == [] and svc.db.device("dv0123456789abcdef") is None and tables(path) == set()
    )  # reads neither
    assert svc.resolve({"Authorization": "Bearer x"}) is None and tables(path) == set()
    svc.db.put_code(secrets.token_urlsafe(32), CASEY, "s", "c" * 43, CLIENT, LINK, "n")
    assert tables(path) == {"mobile_devices", "mobile_refresh", "mobile_codes"}


def test_the_key_missing_or_the_switch_off_means_no_service_and_nothing_loaded(hub, tmp_path):
    cfg, app, _ = hub
    logs = []
    sw = Switches(lambda: True, lambda: {"auth": True})
    assert make_auth(cfg, app, FakeAccess(), sw, logs.append, {}) is None
    assert any(ENV in line and "not set" in line for line in logs)
    assert make_auth(cfg, app, FakeAccess(), sw, logs.append, {ENV: "k1:tooshort"}) is None
    assert make_auth(cfg, app, None, sw, logs.append, {ENV: f"k1:{SECRET}"}) is None  # no Access: no authorize
    from dataclasses import replace

    for off in (Switches(lambda: False, lambda: {"auth": True}), Switches(lambda: True), Switches()):
        assert make_auth(cfg, app, FakeAccess(), off, logs.append, {ENV: f"k1:{SECRET}"}) is None
    assert make_auth(replace(cfg, cloud_role=""), app, FakeAccess(), sw, logs.append, {ENV: f"k1:{SECRET}"}) is None
    assert SECRET not in " ".join(logs)
    assert getattr(app.cad, "devices", None) is None


def test_settings_users_devices_over_a_real_hub(hub):
    """The console's half with real operators: list, revoke (admin: anyone's; others: their own), the deactivation hook,
    the activity rows and the role the sign-in reads from the real Settings."""
    from sizeup.cad.api import CadApi

    cfg, app, _ = hub
    cad = app.cad
    sw = Switches(lambda: True, lambda: {"auth": True})
    svc = make_auth(cfg, app, FakeAccess(), sw, lambda m: None, {ENV: f"k1:{SECRET}"})
    for name, email, role in (
        ("Riva Stone", RIVA, "admin"),
        ("Casey Rivera", CASEY, "dispatcher"),
        ("Otis Lane", OTIS, "viewer"),
    ):
        cad.settings.post("users", {"action": "add", "name": name, "email": email, "role": role})
    v1 = V1(switches=sw, auth=svc, cad=cad)

    def sign_in(email, name):
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        q = urllib.parse.urlencode(
            {
                "response_type": "code",
                "client_id": CLIENT,
                "redirect_uri": LINK,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "s",
                "device_name": name,
            }
        )
        s, raw, _, out = confirmed(v1, q, {"X-Test-User": email, "User-Agent": UA})
        assert s == 302, raw
        c = urllib.parse.parse_qs(urllib.parse.urlsplit(out["Location"]).query)["code"][0]
        body = urllib.parse.urlencode(
            {
                "grant_type": "authorization_code",
                "code": c,
                "code_verifier": verifier,
                "client_id": CLIENT,
                "redirect_uri": LINK,
                "app_version": "1.2.0",
            }
        ).encode()
        s, raw, _, _ = v1.respond("POST", "/auth/v1/token", "", {"User-Agent": UA}, "198.51.100.7", lambda n: body)
        assert s == 200, raw
        return json.loads(raw)

    casey, otis = sign_in(CASEY, "Casey's phone"), sign_in(OTIS, "Otis's phone")
    s, raw, _, _ = v1.respond("GET", "/api/v1/me", "", {"Authorization": f"Bearer {casey['access_token']}"})
    assert json.loads(raw)["role"] == "dispatcher"  # from the real Settings
    api = CadApi(cad)
    j = lambda r: json.loads(r[1])
    admin = j(api.get("/api/cad/devices", "", Identity(email=RIVA)))
    assert admin["all"] and {d["email"] for d in admin["devices"]} == {CASEY, OTIS} and admin["max"] == 3
    assert not any(k in json.dumps(admin) for k in ("refresh", "hash", "token"))
    mine = j(api.get("/api/cad/devices", "", Identity(email=CASEY)))
    assert not mine["all"] and [d["email"] for d in mine["devices"]] == [CASEY]
    assert (mine["devices"][0]["name"], mine["devices"][0]["platform"], mine["devices"][0]["app_version"]) == (
        "Casey's phone",
        "ios",
        "1.2.0",
    )
    # self-service: Casey revokes their own, not Otis's; an admin revokes anyone's
    r = api.post(
        "/api/cad/devices", json.dumps({"action": "revoke", "id": otis["device_id"]}).encode(), Identity(email=CASEY)
    )
    assert r[0] == 403
    assert v1.respond("GET", "/api/v1/me", "", {"Authorization": f"Bearer {otis['access_token']}"})[0] == 200
    r = api.post(
        "/api/cad/devices", json.dumps({"action": "revoke", "id": casey["device_id"]}).encode(), Identity(email=CASEY)
    )
    assert r[0] == 200
    assert (
        json.loads(v1.respond("GET", "/api/v1/me", "", {"Authorization": f"Bearer {casey['access_token']}"})[1])[
            "error"
        ]["code"]
        == "device_revoked"
    )
    r = api.post(
        "/api/cad/devices", json.dumps({"action": "revoke", "id": otis["device_id"]}).encode(), Identity(email=RIVA)
    )
    assert r[0] == 200
    assert (
        api.post("/api/cad/devices", b'{"action":"revoke","id":"dv0000000000000000"}', Identity(email=RIVA))[0] == 400
    )
    assert api.post("/api/cad/devices", b'{"action":"nope"}', Identity(email=RIVA))[0] == 400
    assert api.get("/api/cad/devices", "", None)[0] == 404  # no person: not for them
    kinds = [(r["kind"], r["email"]) for r in cad.activity.rows(limit=50)]
    assert ("device_enrolled", CASEY) in kinds and ("revoked", CASEY) in kinds and ("revoked", OTIS) in kinds
    rows = [r for r in cad.activity.rows(kind="device_enrolled")]
    assert rows and rows[0]["ip"] == "198.51.100.7" and rows[0]["ua"].startswith("sizeup/1.2.0")
    assert not [r for r in cad.activity.rows(email=CASEY, kind="action") if "devices" in r["route"]]  # one row, not two
    # a deactivated person's devices are revoked at once, by Settings itself
    third = sign_in(CASEY, "Casey's tablet")
    op = next(o for o in cad.settings.operators() if o["email"] == CASEY)
    cad.settings.post("users", {"action": "deactivate", "id": op["id"]})
    assert not svc.db.device(third["device_id"])["active"]
    assert (
        json.loads(v1.respond("GET", "/api/v1/me", "", {"Authorization": f"Bearer {third['access_token']}"})[1])[
            "error"
        ]["code"]
        == "device_revoked"
    )
    s, raw, _, _ = v1.respond(
        "GET",
        "/auth/v1/authorize",
        urllib.parse.urlencode(
            {
                "response_type": "code",
                "client_id": CLIENT,
                "redirect_uri": LINK,
                "code_challenge": "c" * 43,
                "code_challenge_method": "S256",
                "state": "s",
            }
        ),
        {"X-Test-User": CASEY},
        "",
    )
    assert s == 403  # and cannot enroll again
    # the sign-in never adds an operator: an unknown email on the list is not created by a token or an authorize
    s, raw, _, _ = v1.respond(
        "GET",
        "/auth/v1/authorize",
        urllib.parse.urlencode(
            {
                "response_type": "code",
                "client_id": CLIENT,
                "redirect_uri": LINK,
                "code_challenge": "c" * 43,
                "code_challenge_method": "S256",
                "state": "s",
            }
        ),
        {"X-Test-User": EVE},
        "",
    )
    assert s == 403 and not [o for o in cad.settings.operators() if o["email"] == EVE]


def test_the_devices_api_is_the_hubs_only(tmp_path):
    from sizeup.app import make_app
    from sizeup.cad.api import CadApi
    from tests.test_cloud import base

    app = make_app(base(cad_db=str(tmp_path / "cad.sqlite")))  # all-in-one: no sign-in
    r = CadApi(app.cad).get("/api/cad/devices", "", Identity(email=RIVA))
    assert r == CadApi(app.cad).get("/api/cad/nope", "", Identity(email=RIVA))  # as if there were no such path
    assert CadApi(app.cad).post("/api/cad/devices", b"{}", Identity(email=RIVA))[0] in (403, 404)


# -- config ----------------------------------------------------------------------------------------------------------

SIGNIN = f'''[cloud]
role = "hub"
[mobile]
enabled = true
apple_team_id = "ABCDE12345"
apple_bundle_ids = ["org.example.sizeup"]
android_package = "org.example.sizeup"
android_sha256 = ["{"AA:" * 31}AA"]
clients = [
  {{ id = "sizeup-ios", platform = "ios", redirect_uris = ["{LINK}"] }},
  {{ id = "sizeup-android", platform = "android", redirect_uris = ["https://hub.example.org/app/android"] }},
]
'''


def conf(tmp_path, text):
    from sizeup.config import load

    p = tmp_path / "c.toml"
    p.write_text(text)
    return load(p)


def test_the_signin_config_is_read_exactly(tmp_path):
    c = conf(tmp_path, SIGNIN)
    assert c.mobile_clients == (
        ("sizeup-ios", "ios", (LINK,)),
        ("sizeup-android", "android", ("https://hub.example.org/app/android",)),
    )
    assert (c.mobile_apple_team_id, c.mobile_apple_bundle_ids, c.mobile_android_package) == (
        "ABCDE12345",
        ("org.example.sizeup",),
        "org.example.sizeup",
    )
    assert c.mobile_android_sha256 == ("AA:" * 31 + "AA",)
    empty = conf(tmp_path, "[mobile]\nenabled = true\n")
    assert (empty.mobile_clients, empty.mobile_apple_team_id, empty.mobile_android_sha256) == ((), "", ())


@pytest.mark.parametrize(
    "old, new",
    [
        ('platform = "ios"', 'platform = "windows"'),
        ('id = "sizeup-ios"', 'id = "Has Space"'),
        ('id = "sizeup-android"', 'id = "sizeup-ios"'),  # a duplicate client id
        (f'"{LINK}"', '"http://hub.example.org/app/callback"'),  # http is never a return address
        (f'"{LINK}"', '"https://hub.example.org/app/*"'),  # no wildcard
        (f'"{LINK}"', '"https://hub.example.org/app/callback#frag"'),
        (f'"{LINK}"', '"https://hub.example.org"'),  # no path: not an exact link
        (f'"{LINK}"', f'"{SCHEME}"'),  # a custom scheme: not in a config
        (f'"{LINK}"', '"javascript:alert(1)"'),
        ('redirect_uris = ["https://hub.example.org/app/android"]', "redirect_uris = []"),
        ('apple_team_id = "ABCDE12345"', 'apple_team_id = "abc"'),
        ('apple_bundle_ids = ["org.example.sizeup"]', 'apple_bundle_ids = "org.example.sizeup"'),
        ('android_package = "org.example.sizeup"', 'android_package = 5'),
        ('android_sha256 = ["' + "AA:" * 31 + 'AA"]', 'android_sha256 = ["aa:bb"]'),
        ('android"] }', 'android"], secret = "x" }'),
    ],
)
def test_the_signin_config_refuses_anything_loose(tmp_path, old, new):
    from sizeup.config import ConfigError

    assert old in SIGNIN, old
    with pytest.raises(ConfigError, match="mobile"):
        conf(tmp_path, SIGNIN.replace(old, new, 1))


def test_the_shipped_configs_document_the_signin_keys_without_turning_it_on():
    from pathlib import Path
    from sizeup.config import load

    root = Path(__file__).resolve().parent.parent
    for f in ("config.example.toml", "deploy/hub/config.hub.toml"):
        text = (root / f).read_text()
        assert "# clients = [" in text and "SIZEUP_MOBILE_TOKEN_KEYS" in text, f
        assert load(root / f).mobile_clients == ()


def test_the_signin_spec_is_valid_and_is_the_service_routes_both_ways(rig):
    from pathlib import Path
    import yaml
    from openapi_spec_validator import validate

    doc = yaml.safe_load(
        (Path(__file__).resolve().parent.parent / "api" / "openapi" / "v1" / "auth.openapi.yaml").read_text()
    )
    validate(doc)
    promised = {(m.upper(), p) for p, item in doc["paths"].items() for m in item}
    assert promised == {(r.method, r.path) for r in rig.svc.routes()}
    assert all(
        doc["paths"][p][m.lower()].get("security") == [] for m, p in promised
    )  # none needs a bearer or Access here


# -- review round 1: races, caps, buckets, caches, leaks ----------------------------------------------------


def test_concurrent_enrollments_of_one_person_never_exceed_three_devices(rig, monkeypatch):
    from sizeup.api.v1 import devices as devices_mod

    # (BEGIN IMMEDIATE only matters across processes: inside this one the connection's Python lock serialises the
    # threads, which is what this test leans on; the database's own guard is the transaction.)
    monkeypatch.setattr(devices_mod, "MAX_OUTSTANDING_CODES", 50)  # 8 codes at once: the cap is tested apart
    n, grants = 8, []
    for i in range(n):
        s, raw, out, verifier = rig.authorize(CASEY, device_name=f"phone {i}")
        # (one person's 4th device is refused at authorize once 3 exist; none exist yet, so every code is issued)
        assert s == 302
        grants.append((rig.code_of(out)[0], verifier))
    barrier, results = threading.Barrier(n), []

    def go(i):
        code, verifier = grants[i]
        body = urllib.parse.urlencode(
            {
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
                "client_id": CLIENT,
                "redirect_uri": LINK,
            }
        ).encode()
        ctx = auth_mod.Ctx({}, {}, {}, method="POST", peer=f"203.0.113.{i}", read=lambda limit: body)
        barrier.wait()
        status, raw = rig.svc.token(ctx)
        results.append((status, json.loads(raw.body).get("error", "ok")))

    threads = [threading.Thread(target=go, args=(i,)) for i in range(n)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert sorted(r[1] for r in results) == ["device_limit"] * (n - MAX_DEVICES) + ["ok"] * MAX_DEVICES
    assert rig.db.active_count(CASEY) == MAX_DEVICES


def test_a_person_has_at_most_five_outstanding_codes_the_oldest_dropped(rig):
    first = rig.authorize(CASEY)
    c0 = rig.code_of(first[2])[0]
    later = [rig.authorize(CASEY) for _ in range(6)]
    with rig.mdb._lock:
        assert rig.mdb.db.execute("SELECT COUNT(*) FROM mobile_codes WHERE used IS NULL").fetchone()[0] == 5
    assert rig.exchange(c0, first[3])[1]["error"] == "invalid_grant"  # dropped
    assert rig.exchange(rig.code_of(later[-1][2])[0], later[-1][3])[0] == 200  # the newest lives
    rig.authorize(RIVA)
    with rig.mdb._lock:  # another person's are theirs
        assert rig.mdb.db.execute("SELECT COUNT(*) FROM mobile_codes WHERE email = ?", (RIVA,)).fetchone()[0] == 1


def test_the_sign_in_routes_have_their_own_shared_bucket_so_meta_keeps_answering(rig):
    rig.walk = 0.0
    codes = [
        rig.call("GET", "/.well-known/assetlinks.json", peer=f"198.51.{i // 250}.{i % 250}")[0] for i in range(700)
    ]
    assert 429 in codes  # the flood is limited ...
    assert rig.call("GET", "/api/v1/meta", peer="203.0.113.200")[0] == 200  # ... and meta is not drained


def test_device_active_the_revoke_hook_and_a_cache_a_revoke_clears_at_once(rig):
    t = rig.sign_in(CASEY)
    seen = []
    rig.svc.add_revoke_hook(lambda d: seen.append(d["id"]))
    assert rig.svc.device_active(t["device_id"]) and not rig.svc.device_active("dv0000000000000000")
    assert rig.api(token=t["access_token"])[0] == 200  # cached for a few seconds
    rig.svc.revoke_device(t["device_id"], RIVA)
    assert not rig.svc.device_active(t["device_id"])  # ... and cleared by the write
    assert rig.api(token=t["access_token"])[1]["error"]["code"] == "device_revoked" and seen == [t["device_id"]]


def test_the_device_row_is_cached_a_few_seconds_so_a_request_skips_the_database_lock(rig):
    t = rig.sign_in(CASEY)
    rig.api(token=t["access_token"])
    with rig.mdb._lock:  # held: a cached read is not blocked
        done = []
        th = threading.Thread(target=lambda: done.append(rig.db.device(t["device_id"])))
        th.start()
        th.join(2)
        assert done and done[0]["email"] == CASEY
    rig.clock.t += 6  # past CACHE_S: read again
    assert rig.db.device(t["device_id"])["active"]


def test_a_key_of_one_repeated_character_is_refused():
    for bad in ("a" * 40, "ab" * 20, "0123" * 10):
        assert Keys.load({ENV: f"k1:{bad}"}) is None
    assert Keys.load({ENV: f"k1:{SECRET}"}) is not None


def test_markup_in_the_request_is_never_in_a_page_or_a_redirect(rig):
    payload = "<script>alert(1)</script>\"'"
    for who in (None, EVE, CASEY):
        for extra in (
            {"state": payload},
            {"client_id": payload},
            {"device_name": payload},
            {"redirect_uri": payload},
            {"state": payload, "response_type": payload},
        ):
            s, raw, out, _ = rig.authorize(who, **{**{"state": "ok"}, **extra})
            if s == 302:  # the good case: urlencoded
                assert "<script>" not in out["Location"] and "\n" not in out["Location"]
                continue
            assert (
                raw.startswith(b"<!doctype html>")
                and b"<script>" not in raw.replace(b"<style>", b"")
                and b"alert(1)" not in raw
                and "Location" not in out
            )
    assert b"<script" not in rig.call("GET", "/auth/v1/authorize", "state=" + urllib.parse.quote(payload))[1]


def test_the_signing_key_is_in_no_log_activity_or_answer_after_a_full_lifecycle(rig):
    bodies = []
    s, raw, out, verifier = rig.authorize(CASEY)
    c, _ = rig.code_of(out)
    status, tok, _ = rig.exchange(c, verifier)
    bodies += [json.dumps(tok)]
    bodies += [json.dumps(rig.exchange(c, verifier)[1])]  # replay
    s, raw, out, verifier = rig.authorize(CASEY, device_name="two")
    c, _ = rig.code_of(out)
    t2 = rig.exchange(c, verifier)[1]
    r1 = rig.refresh(t2["refresh_token"])[1]
    bodies += [json.dumps(r1), json.dumps(rig.refresh(t2["refresh_token"])[1])]  # reuse
    bodies += [
        json.dumps(rig.api(token=tok["access_token"])),
        json.dumps(rig.api(token="x.y.z")),
        json.dumps(revoke(rig, tok["refresh_token"])),
    ]
    rig.svc.revoke_device(r1["device_id"], RIVA)
    blob = "\n".join(bodies + rig.logs + [repr(a) for a in rig.activity])
    for secret in (SECRET, SECRET2):
        assert secret not in blob
    assert tok["refresh_token"] not in "\n".join(rig.logs + [repr(a) for a in rig.activity])  # no token in a log either
    assert any(a[1] == "revoked" for a in rig.activity)


def test_a_failing_deactivation_hook_never_turns_a_saved_edit_into_an_error(hub):
    cfg, app, _ = hub
    cad = app.cad
    cad.settings.post("users", {"action": "add", "name": "Casey Rivera", "email": CASEY, "role": "dispatcher"})
    cad.settings.on_people_change = lambda: 1 / 0
    op = next(o for o in cad.settings.operators() if o["email"] == CASEY)
    cad.settings.post("users", {"action": "deactivate", "id": op["id"]})  # no exception
    assert next(o for o in cad.settings.operators() if o["email"] == CASEY)["active"] is False


def test_a_revoke_that_lands_between_a_readers_select_and_its_cache_store_is_not_hidden(rig):
    """The race: a reader has read the active row, a revoke commits, then the reader stores its row. The generation
    counter makes it skip the store, so the next read sees the revoke (it would have been served stale for 5 s)."""
    t = rig.sign_in(CASEY)
    did = t["device_id"]
    rig.db._cache.clear()
    real_q, fired = rig.db._q, []

    def q_then_revoke(sql, params=()):
        rows = real_q(sql, params)                       # the reader's SELECT is done: the row says active
        if not fired:
            fired.append(1)
            assert rig.db.revoke(did, RIVA, "test")      # a revoke commits (and clears the cache) before the store
        return rows
    rig.db._q = q_then_revoke
    first = rig.db.device(did)
    rig.db._q = real_q
    assert first["active"] is True                       # the reader itself saw the old row, as it must
    assert rig.db.device(did)["active"] is False         # ... but nobody after it does
    assert not rig.svc.device_active(did) and rig.api(token=t["access_token"])[1]["error"]["code"] == "device_revoked"


def test_device_active_is_false_for_a_deactivated_person_even_if_the_revoke_never_ran(rig):
    t = rig.sign_in(CASEY)
    assert rig.svc.device_active(t["device_id"])
    rig.dir.set(CASEY, active=0)                         # Settings deactivated them; the hook did nothing
    assert rig.db.device(t["device_id"])["active"] is True and not rig.svc.device_active(t["device_id"])
    del rig.dir.rows[CASEY]
    rig.dir.rev += 1
    assert not rig.svc.device_active(t["device_id"])


def test_a_public_routes_bucket_is_named_on_the_route():
    from sizeup.api.v1.routes import ROUTES

    assert all(r.bucket in ("", "upload") for r in ROUTES)   # the default (meta's); "upload": no bucket, a large body
    rig = Rig()
    assert {r.bucket for r in rig.svc.routes()} == {"signin"}


def test_a_viewers_revoke_stays_enabled_because_settings_keeps_ro_ok():
    from pathlib import Path

    static = Path(__file__).resolve().parent.parent / "sizeup" / "web" / "static"
    keep = [ln for ln in (static / "cad.js").read_text().splitlines() if ln.startswith("const RO_SETTINGS_KEEP")]
    assert keep and ".ro-ok" in keep[0] and ".ro-ok *" in keep[0]
    js = (static / "settings.js").read_text()
    assert 'sBtn("Revoke", "Signs this phone out of the app"' in js and '}, "Revoke"), "ro-ok")' in js


# -- mid-session, restarts, clocks and a deploy's hand-off, on the real console's Settings and a real CAD ------------


class Hub:
    """One hub task over a hub.sqlite on disk: its own connection, sign-in service and v1, as a process of its own."""

    def __init__(self, path, clock, directory=None, secret=SECRET, fence=None):
        self.clock, self.dir = clock, directory or Directory()
        self.switches = Switches(lambda: True, lambda: {"auth": True})
        self.mdb = MonitorDb(path)
        if fence is not None:
            self.mdb.may_write = fence
        self.svc = AuthService(
            DeviceDb(self.mdb, clock), Keys({"k1": secret}), People(self.dir.rows.get, lambda: self.dir.rev),
            FakeAccess(), AuthConfig((Client(CLIENT, "ios", (LINK,)),)), self.switches, clock=clock,
            log=lambda m: None, allow_schemes=True,
        )
        self.v1 = V1(switches=self.switches, auth=self.svc, cad=SettingsOf(self.dir), log=lambda m: None)

    call = Rig.call
    authorize, code_of, exchange, refresh, sign_in, api = (Rig.authorize, Rig.code_of, Rig.exchange, Rig.refresh,
                                                           Rig.sign_in, Rig.api)
    pace, walk = Clock(0.0), 10.0


def test_a_restarted_hub_keeps_the_sign_ins_and_the_spent_tokens_stay_spent(tmp_path):
    clock, path = Clock(), tmp_path / "hub.sqlite"
    a = Hub(path, clock)
    tok = a.sign_in(CASEY)
    s, raw, out, verifier = a.authorize(CASEY, device_name="two")
    pending, _ = a.code_of(out)
    a.mdb.db.close()
    b = Hub(path, clock)
    assert b.api(token=tok["access_token"])[0] == 200
    assert b.exchange(pending, verifier)[0] == 200                  # a code made before the restart
    status, new, _ = b.refresh(tok["refresh_token"])
    assert status == 200
    status, newer, _ = b.refresh(new["refresh_token"])             # the child is presented
    assert status == 200
    b.mdb.db.close()
    c = Hub(path, clock)
    status, body, _ = c.refresh(tok["refresh_token"])              # spent before this process began: theft
    assert (status, body["error"]) == (400, "invalid_grant")
    assert c.refresh(newer["refresh_token"])[0] == 400 and c.api(token=new["access_token"])[1]["error"]["code"] == (
        "device_revoked")


def test_a_stolen_refresh_token_is_caught_even_when_the_owner_comes_back_months_later(tmp_path):
    """The thief exchanges a stolen token and keeps refreshing; the app, idle, presents its old copy much later. A used
    token is remembered until the sign-in's absolute limit, so the thief's session still dies."""
    clock = Clock()
    hub = Hub(tmp_path / "hub.sqlite", clock)
    mine = hub.sign_in(CASEY)
    thief = hub.refresh(mine["refresh_token"])[1]
    for _ in range(5):                                             # 100 days of the thief staying signed in
        clock.t += 20 * 86400
        status, thief, _ = hub.refresh(thief["refresh_token"])
        assert status == 200
    status, body, _ = hub.refresh(mine["refresh_token"])
    assert (status, body["error"]) == (400, "invalid_grant")
    assert hub.refresh(thief["refresh_token"])[0] == 400
    assert hub.api(token=thief["access_token"])[1]["error"]["code"] == "device_revoked"


def test_two_refreshes_of_one_token_at_once_both_succeed_and_one_child_wins(tmp_path):
    clock, path = Clock(), tmp_path / "hub.sqlite"
    a, b = Hub(path, clock), Hub(path, clock)
    tok = a.sign_in(CASEY)
    barrier, got = threading.Barrier(2), []

    def go(hub):
        barrier.wait()
        got.append(hub.refresh(tok["refresh_token"]))

    threads = [threading.Thread(target=go, args=(h,)) for h in (a, b)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert [g[0] for g in got] == [200, 200] and a.svc.db.devices(CASEY)[0]["active"]
    assert a.refresh(got[1][1]["refresh_token"])[0] == 200         # either child; the first presented wins
    assert b.refresh(got[0][1]["refresh_token"])[0] == 400 and not a.svc.db.devices(CASEY)[0]["active"]


def test_the_hub_that_lost_the_lease_spends_nothing_and_the_new_one_takes_the_same_tokens(tmp_path):
    """A deploy's hand-off: a task that is not the leader may not write hub.sqlite (sizeup/fence.py). A code or a
    refresh token sent to it is not spent (the server answers 503), so the app sends the same one to the new task."""
    from sizeup.fence import FencedWrite

    clock, path, leader = Clock(), tmp_path / "hub.sqlite", {"old": True}
    old = Hub(path, clock, fence=lambda: leader["old"])
    tok = old.sign_in(CASEY)
    s, raw, out, verifier = old.authorize(CASEY, device_name="two")
    code_, _ = old.code_of(out)
    leader["old"] = False
    for send in (lambda: old.refresh(tok["refresh_token"]), lambda: old.exchange(code_, verifier),
                 lambda: old.authorize(CASEY)):
        with pytest.raises(FencedWrite):
            send()
    assert old.api(token=tok["access_token"])[0] == 200            # a read still works while it drains
    new = Hub(path, clock)
    assert new.refresh(tok["refresh_token"])[0] == 200 and new.exchange(code_, verifier)[0] == 200


@pytest.mark.parametrize("skew, want", [(0, 200), (-50, 200), (ACCESS_TTL_S + 25, 200), (ACCESS_TTL_S + 45, 401),
                                        (-120, 401)])
def test_a_token_from_a_task_whose_clock_differs_is_taken_within_the_leeway(tmp_path, skew, want):
    """skew: the verifying task's clock minus the signing one's. 30 s past expiry and 60 s before issue are allowed;
    the app itself never compares clocks (expires_in is a duration)."""
    path = tmp_path / "hub.sqlite"
    signer = Hub(path, Clock(1_800_000_000.0))
    tok = signer.sign_in(CASEY)
    assert tok["expires_in"] == ACCESS_TTL_S
    s, body = Hub(path, Clock(1_800_000_000.0 + skew)).api(token=tok["access_token"])
    assert s == want, body


def test_a_key_that_changed_at_a_restart_asks_for_a_refresh_not_a_new_sign_in(tmp_path):
    clock, path = Clock(), tmp_path / "hub.sqlite"
    tok = Hub(path, clock).sign_in(CASEY)
    after = Hub(path, clock, secret=SECRET2)                       # (k1 replaced outright, without the overlap)
    assert after.api(token=tok["access_token"])[1]["error"]["code"] == "unauthorized"
    status, new, _ = after.refresh(tok["refresh_token"])
    assert status == 200 and after.api(token=new["access_token"])[0] == 200


def test_the_reads_are_gated_by_settings_for_a_signed_in_device_mid_session(hub):
    """The whole chain on a real CAD: the resolver says who, the handler's one check says whether."""
    cfg, app, _ = hub
    cad = app.cad
    logs = []
    cad.log = cad.activity.log = logs.append
    sw = Switches(lambda: True, lambda: {"auth": True, "reads": True})
    svc = make_auth(cfg, app, FakeAccess(), sw, logs.append, {ENV: f"k1:{SECRET}"})
    for name, email, role in (("Riva Stone", RIVA, "platform_admin"), ("Otis Lane", OTIS, "viewer")):
        cad.settings.post("users", {"action": "add", "name": name, "email": email, "role": role})
    v1 = V1(switches=sw, auth=svc, cad=cad, log=logs.append, limits=Limits(clock=iter(range(1000)).__next__))
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    q = urllib.parse.urlencode({"response_type": "code", "client_id": CLIENT, "redirect_uri": LINK, "state": "s",
                                "code_challenge": challenge, "code_challenge_method": "S256",
                                "device_name": "Otis's phone"})
    out = confirmed(v1, q, {"X-Test-User": OTIS})[3]
    code_ = urllib.parse.parse_qs(urllib.parse.urlsplit(out["Location"]).query)["code"][0]
    body = urllib.parse.urlencode({"grant_type": "authorization_code", "code": code_, "code_verifier": verifier,
                                   "client_id": CLIENT, "redirect_uri": LINK}).encode()
    tok = json.loads(v1.respond("POST", "/auth/v1/token", "", {}, "198.51.100.7", lambda n: body)[1])
    auth = {"Authorization": f"Bearer {tok['access_token']}"}
    paths = ("/api/v1/me", "/api/v1/snapshot", "/api/v1/incidents", "/api/v1/units", "/api/v1/alarms")
    assert [v1.respond("GET", p, "", auth)[0] for p in paths] == [200] * 5
    principal = svc.resolve(auth)
    assert principal == Principal(tok["device_id"], OTIS, "Otis Lane") and svc.valid(principal)
    assert not svc.valid(Principal(tok["device_id"], RIVA))        # not that person's device
    op = next(o for o in cad.settings.operators() if o["email"] == OTIS)
    cad.settings.post("users", {"action": "deactivate", "id": op["id"]})
    assert [v1.respond("GET", p, "", auth)[0] for p in paths] == [401] * 5 and not svc.valid(principal)
    # the server's log: no email, no token, no code, no device name
    said = "\n".join(logs)
    assert "app sign-in: device_enrolled" in said
    mine = "\n".join(line for line in logs if "app sign-in" in line or "mobile" in line)
    for secret in (OTIS, "Otis", code_, verifier, tok["access_token"], tok["refresh_token"], SECRET):
        assert secret not in mine
    for secret in (code_, verifier, tok["access_token"], tok["refresh_token"], SECRET):
        assert secret not in said


@pytest.mark.parametrize("actor_role, target_role, allowed", [("app_admin", "platform_admin", False),
                                                              ("app_admin", "viewer", True),
                                                              ("platform_admin", "platform_admin", True),
                                                              ("dispatcher", "viewer", False),
                                                              ("viewer", "viewer", False)])
def test_who_may_revoke_another_persons_device(hub, actor_role, target_role, allowed):
    from sizeup.cad.api import CadApi

    cfg, app, _ = hub
    cad = app.cad
    svc = make_auth(cfg, app, FakeAccess(), Switches(lambda: True, lambda: {"auth": True}), lambda m: None,
                    {ENV: f"k1:{SECRET}"})
    for name, email, role in (("Riva Stone", RIVA, "platform_admin"), ("Casey Rivera", CASEY, actor_role),
                              ("Otis Lane", OTIS, target_role)):
        cad.settings.post("users", {"action": "add", "name": name, "email": email, "role": role})
    svc.db.put_code("x" * 43, OTIS, "s", "c" * 43, CLIENT, LINK, "n")
    device, _ = svc.db.enroll("x" * 43, OTIS, "phone", "ios", "1.0", CLIENT)
    r = CadApi(cad).post("/api/cad/devices", json.dumps({"action": "revoke", "id": device["id"]}).encode(),
                         Identity(email=CASEY))
    assert (r[0] == 200) is allowed and svc.db.device(device["id"])["active"] is not allowed, r


@pytest.mark.parametrize("path", ["/auth/v1/authorize", "/auth/v1/token", "/.well-known/assetlinks.json",
                                  "/.well-known/apple-app-site-association"])
def test_with_the_sign_in_off_its_paths_are_answered_as_any_unknown_path(path, rig):
    """Behind Access still: without a sign-in the same 401 page, with one the same 404. Built only when turned on."""
    srv = WebServer("127.0.0.1", 0, {}, lambda: {}, lambda c: None, access=FakeAccess(), role="hub",
                    mobile=Switches(lambda: True, lambda: {"auth": True}))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.httpd.server_address[1]}"
    try:
        for who in ({}, {"X-Test-User": CASEY}):
            for method in ("GET", "POST", "PUT"):
                data = None if method == "GET" else b"{}"
                got, want = (http(url, p, method, who, data) for p in (path, "/nothing/here"))
                assert (got[0], got[2]) == (want[0], want[2]), (method, who)
    finally:
        srv.shutdown()


def test_the_default_and_shipped_configs_build_no_sign_in(tmp_path):
    from sizeup.config import load

    root = __import__("pathlib").Path(__file__).resolve().parent.parent
    for f in ("config.example.toml", "deploy/hub/config.hub.toml"):
        cfg = load(root / f)
        assert not cfg.mobile_enabled and cfg.mobile_features == () and cfg.mobile_clients == ()
    with pytest.raises(Exception, match='"stream" needs "auth"'):       # who may be told is asked of the sign-in
        conf(tmp_path, '[mobile]\nfeatures = ["stream"]\n')
    assert conf(tmp_path, '[mobile]\nfeatures = ["auth", "stream"]\n').mobile_features == ("auth", "stream")


# -- a device does not outlive its person's row ------------------------------------------------------------------------


def person_of(cad, email):
    return next(o for o in cad.settings.operators() if o["email"] == email)


def users(cad, **body):
    return cad.settings.post("users", body)


def imported(cad, who, **change):
    """Settings > Import: the file's row for this person, changed."""
    o = {**person_of(cad, who), **change}
    keep = {k: o[k] for k in ("name", "role", "active", "email", "callsign")}
    doc = {**cad.settings.export(), "operators": [keep]}
    return cad.settings.post("import", {"action": "apply", "settings": doc})


CHANGES = {
    "deactivated": lambda cad, o: users(cad, action="deactivate", id=o["id"]),
    "email changed": lambda cad, o: users(cad, action="edit", id=o["id"], email="someone.else@example.org"),
    "email cleared": lambda cad, o: users(cad, action="edit", id=o["id"], email=""),
    "deactivated, then re-emailed": lambda cad, o: (users(cad, action="deactivate", id=o["id"]),
                                                    users(cad, action="edit", id=o["id"], email="")),
    "email moved to another row": lambda cad, o: (users(cad, action="edit", id=o["id"], email=""),
                                                  users(cad, action="add", name="Sam Park", email=o["email"])),
    "imported as inactive": lambda cad, o: imported(cad, o["email"], active=False),
    "imported with another email": lambda cad, o: imported(cad, o["email"], email="someone.else@example.org"),
    "imported with no email": lambda cad, o: imported(cad, o["email"], email=""),
    "row removed": lambda cad, o: (cad.store.db.execute("DELETE FROM operators WHERE id = ?", (o["id"],)),
                                   setattr(cad.store, "rev", cad.store.rev + 1)),
    "row removed and re-made": lambda cad, o: (
        cad.store.db.execute("DELETE FROM operators WHERE id = ?", (o["id"],)),
        users(cad, action="add", name="Sam Park", email="sam@example.org"),
        users(cad, action="add", name="Otis Again", email=o["email"])),
}


@pytest.mark.parametrize("hooked", [True, False], ids=["told at once", "found on use"])
@pytest.mark.parametrize("what", CHANGES)
def test_a_device_ends_with_its_persons_row(hub, what, hooked):
    """Mid-session, with Settings telling the sign-in and without (it was off, or the telling failed): the next call is
    refused, the refresh too, and the device is revoked."""
    cfg, app, _ = hub
    cad = app.cad
    sw = Switches(lambda: True, lambda: {"auth": True, "reads": True})
    svc = make_auth(cfg, app, FakeAccess(), sw, lambda m: None, {ENV: f"k1:{SECRET}"})
    if not hooked:
        cad.settings.on_people_change = lambda: None
    users(cad, action="add", name="Riva Stone", email=RIVA, role="platform_admin")
    users(cad, action="add", name="Otis Lane", email=OTIS, role="viewer")
    o = person_of(cad, OTIS)

    def enroll(n):
        c = str(n) * 43
        svc.db.put_code(c, OTIS, "s", "c" * 43, CLIENT, LINK, "n", o["id"])
        return svc.db.enroll(c, OTIS, "phone", "ios", "1.0", CLIENT, operator_id=o["id"])

    (d1, r1), (d2, r2) = enroll(1), enroll(2)
    token = svc.keys.sign(OTIS, d1["id"], time.time())
    headers = {"Authorization": f"Bearer {token}"}
    v1 = V1(switches=sw, auth=svc, cad=cad, log=lambda m: None)
    assert v1.respond("GET", "/api/v1/snapshot", "", headers)[0] == 200
    CHANGES[what](cad, o)
    if hooked and not what.startswith("row removed"):           # (no Settings action removes a row)
        assert not svc.db.device(d1["id"])["active"] and not svc.db.device(d2["id"])["active"]
    assert not svc.device_active(d1["id"]) and not svc.valid(Principal(d1["id"], OTIS))
    assert v1.respond("GET", "/api/v1/snapshot", "", headers)[0] == 401
    body = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": r2}).encode()
    s, out = v1.respond("POST", "/auth/v1/token", "", {}, "198.51.100.7", lambda n: body)[:2]
    assert s in (400, 401) and "access_token" not in json.loads(out)
    assert not svc.db.device(d1["id"])["active"] and not svc.db.device(d2["id"])["active"]


def test_a_code_made_before_the_email_moved_makes_no_device(rig):
    s, raw, out, verifier = rig.authorize(OTIS)
    code_, _ = rig.code_of(out)
    rig.dir.set(OTIS, id=99)                                   # the email is another row's now
    status, body, _ = rig.exchange(code_, verifier)
    assert (status, body["error"]) == (401, "user_inactive") and rig.svc.db.devices(OTIS) == []


# -- a lost answer: when a refresh token may be sent again -------------------------------------------------------------


def alive(rig, device_id):
    return rig.db.device(device_id)["active"]


def again(rig, token):
    """One refresh that must work: the new refresh token."""
    status, body, _ = rig.refresh(token)
    assert status == 200, body
    return body["refresh_token"]


def test_a_lost_answer_is_asked_for_again_and_either_child_works(rig):
    t0 = rig.sign_in(CASEY)
    t1 = t0["refresh_token"]
    again(rig, t1)                                  # the answer never arrives
    second = again(rig, t1)
    again(rig, second)
    assert alive(rig, t0["device_id"])
    assert sum("was retried" in m for m in rig.logs) == 1
    assert not any(t1 in m or second in m or CASEY in m for m in rig.logs)


def test_replies_out_of_order_the_first_child_presented_wins(rig):
    t = rig.sign_in(CASEY)
    first, second = again(rig, t["refresh_token"]), again(rig, t["refresh_token"])
    grandchild = again(rig, first)                  # the older answer arrived last and was kept
    assert alive(rig, t["device_id"])
    status, body, _ = rig.refresh(second)           # its sibling is dead
    assert (status, body["error"]) == (400, "invalid_grant") and not alive(rig, t["device_id"])
    assert rig.refresh(grandchild)[0] == 400


def test_a_late_duplicate_before_any_child_gives_one_more_and_after_one_ends_the_device(rig):
    t = rig.sign_in(CASEY)
    kept = again(rig, t["refresh_token"])
    again(rig, t["refresh_token"])                  # the duplicate arrives: its answer goes nowhere
    again(rig, kept)
    assert alive(rig, t["device_id"])
    assert rig.refresh(t["refresh_token"])[0] == 400 and not alive(rig, t["device_id"])   # later still: dead


@pytest.mark.parametrize("thief_first", [True, False])
def test_a_token_used_by_two_holders_ends_the_device(rig, thief_first):
    t = rig.sign_in(CASEY)
    one, other = again(rig, t["refresh_token"]), again(rig, t["refresh_token"])
    first, last = (one, other) if thief_first else (other, one)
    again(rig, first)
    assert rig.refresh(last)[0] == 400 and not alive(rig, t["device_id"])


def test_a_copy_presented_after_its_child_was_is_reuse(rig):
    t = rig.sign_in(CASEY)
    child = again(rig, t["refresh_token"])
    again(rig, child)
    assert rig.refresh(t["refresh_token"])[0] == 400 and not alive(rig, t["device_id"])


def test_the_retry_window_is_24_hours_from_the_first_exchange_and_is_not_extended(rig):
    t = rig.sign_in(CASEY)
    again(rig, t["refresh_token"])
    rig.clock.t += 23 * 3600
    again(rig, t["refresh_token"])
    rig.clock.t += 2 * 3600                          # 25 h after the first exchange, 2 h after the last
    assert rig.refresh(t["refresh_token"])[0] == 400 and not alive(rig, t["device_id"])


def test_idle_expiry_still_applies_to_a_retry(rig):
    t = rig.sign_in(CASEY)
    rig.clock.t += 30 * 86400 - 60
    again(rig, t["refresh_token"])
    rig.clock.t += 3600                              # inside the retry window, past the token's idle limit
    assert rig.refresh(t["refresh_token"])[0] == 400 and alive(rig, t["device_id"])


def test_at_most_five_children_then_429_and_nothing_is_revoked(rig):
    t = rig.sign_in(CASEY)
    kids = [again(rig, t["refresh_token"]) for _ in range(MAX_CHILDREN)]
    for _ in range(3):
        status, body, headers = rig.refresh(t["refresh_token"])
        assert (status, body["error"]) == (429, "rate_limited") and int(headers["Retry-After"]) >= 1
    assert alive(rig, t["device_id"])
    again(rig, kids[0])


def test_revoke_takes_a_dead_token(rig):
    t = rig.sign_in(CASEY)
    again(rig, again(rig, t["refresh_token"]))
    assert rig.call("POST", "/auth/v1/revoke", body={"token": t["refresh_token"]})[0] == 200
    assert not alive(rig, t["device_id"])


def test_a_retry_on_the_other_hub_of_a_hand_off_works(tmp_path):
    clock, path, leader = Clock(), tmp_path / "hub.sqlite", {"old": True}
    old = Hub(path, clock, fence=lambda: leader["old"])
    t = old.sign_in(CASEY)
    assert old.refresh(t["refresh_token"])[0] == 200          # its answer is lost as the lease moves
    leader["old"] = False
    new = Hub(path, clock)
    status, body, _ = new.refresh(t["refresh_token"])
    assert status == 200 and new.refresh(body["refresh_token"])[0] == 200


# -- the confirm page ---------------------------------------------------------------------------------------------------


def codes(rig):
    try:
        return rig.mdb.db.execute("SELECT COUNT(*) FROM mobile_codes").fetchone()[0]
    except sqlite3.OperationalError:
        return 0


def test_no_code_is_made_until_the_button_is_pressed(rig):
    s, raw, out, _ = rig.authorize(CASEY, press=False, device_name='<b>"ours"</b>')
    assert s == 200 and "Location" not in out and codes(rig) == 0
    page = raw.decode()
    assert "Sign in this phone?" in page and CASEY in page and CLIENT in page
    assert "<b>" not in page and "&lt;b&gt;" in page
    assert "frame-ancestors 'none'" in out["Content-Security-Policy"]
    assert "form-action 'self' https://hub.example.org" in out["Content-Security-Policy"]


@pytest.mark.parametrize("what", ["no origin", "another site", "another origin", "another person", "another session", "a changed field",
                                  "no tag", "late"])
def test_the_confirmation_is_the_pages_own_persons_and_unchanged(rig, what):
    s, raw, _, _ = rig.authorize(CASEY, press=False)
    form, who, headers = fields(raw), CASEY, dict(SAME_ORIGIN)
    if what == "no origin":
        headers = {}
    elif what == "another site":
        headers = {"Sec-Fetch-Site": "cross-site"}
    elif what == "another origin":
        headers = {"Origin": "https://other.example.com", "Host": "hub.example.org"}
    elif what == "another person":
        who = RIVA
    elif what == "another session":                               # the same person, signed in to Access anew
        headers["X-Test-Session"] = "sess-2"
    elif what == "a changed field":
        form["code_challenge"] = "d" * 43
    elif what == "no tag":
        form["confirm"] = ""
    elif what == "late":
        rig.clock.t += auth_mod.CONFIRM_TTL_S + 1
    s, _, _, out = rig.call("POST", "/auth/v1/authorize", "", {"X-Test-User": who, **headers}, form)
    assert s == 403 and "Location" not in out and codes(rig) == 0


def test_an_origin_that_is_this_host_is_enough(rig):
    s, raw, _, _ = rig.authorize(CASEY, press=False)
    headers = {"X-Test-User": CASEY, "Origin": "https://hub.example.org", "Host": "hub.example.org"}
    assert rig.call("POST", "/auth/v1/authorize", "", headers, fields(raw))[0] == 302


def test_a_deployed_hub_sends_a_code_only_to_an_https_app_link(rig):
    rig.svc.allow_schemes = False
    s, raw, out, _ = rig.authorize(CASEY, redirect=SCHEME)
    assert s == 400 and "Location" not in out and codes(rig) == 0
    assert rig.authorize(CASEY)[0] == 302


# -- reading the body, and the sign-in's own slots ---------------------------------------------------------------------


def test_the_body_is_read_before_a_slot_is_taken(rig):
    order = []
    real = rig.v1.limits.enter_signin
    rig.v1.limits.enter_signin = lambda: order.append("slot") or real()
    rig.v1.respond("POST", "/auth/v1/token", "", {}, "203.0.113.1", lambda n: order.append("body") or b"a=b")
    assert order == ["body", "slot"]


def test_a_sign_in_post_waits_for_a_slot_and_then_is_told_to_come_back(rig, monkeypatch):
    monkeypatch.setattr(limits_mod, "SIGNIN_WAIT_S", 0.2)
    held = [rig.v1.limits.enter_signin() for _ in range(limits_mod.SIGNIN_SLOTS)]
    assert all(held)
    began = time.monotonic()
    s, raw, _, out = rig.call("POST", "/auth/v1/token", body={"grant_type": "x"})
    assert s == 503 and out["Retry-After"] == "1" and time.monotonic() - began >= 0.2
    threading.Timer(0.05, rig.v1.limits.leave_signin).start()
    monkeypatch.setattr(limits_mod, "SIGNIN_WAIT_S", 2.0)
    assert rig.call("POST", "/auth/v1/token", body={"grant_type": "x"})[0] == 400


def test_a_slow_body_is_given_up_after_the_total_time(served, monkeypatch):
    rig, url = served
    monkeypatch.setattr(server_mod, "APP_BODY_S", 0.5)
    port = int(url.rsplit(":", 1)[1])
    with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
        began = time.monotonic()
        s.sendall(b"POST /auth/v1/token HTTP/1.1\r\nHost: x\r\nContent-Length: 40\r\n\r\n")
        for _ in range(4):
            time.sleep(0.2)
            try:
                s.sendall(b"a")                      # a byte now and then does not extend the time
            except OSError:
                break
        got = s.recv(200)
    assert got.startswith(b"HTTP/1.1 408") and time.monotonic() - began < 3


# -- a station house: many phones behind one address --------------------------------------------------------------------


def test_sixty_phones_behind_one_address_all_refresh_at_once(tmp_path):
    clock = Clock()
    directory = Directory()
    people = [f"member{i}@example.org" for i in range(60)]
    for email in people:
        directory.set(email, name=email.split("@")[0])
    hub = Hub(tmp_path / "hub.sqlite", clock, directory)
    hub.v1.limits = Limits(clock=iter(range(0, 10_000, 10)).__next__)     # (they enrolled over days, not at once)
    toks = [hub.sign_in(e) for e in people]
    clock.t += ACCESS_TTL_S + 120                                     # every access token has expired
    hub.v1.limits = Limits()                                          # the real clock, empty buckets
    one = "203.0.113.5"
    for _ in range(130):                                              # junk from the same address too
        hub.v1.respond("POST", "/auth/v1/token", "", {}, one, lambda n: b"grant_type=x")
        hub.v1.respond("GET", "/api/v1/me", "", {"Authorization": "Bearer junk"}, one)
    got, gate = [], threading.Barrier(60)

    def phone(tok):
        gate.wait()
        s, body = hub.v1.respond("GET", "/api/v1/me", "", {"Authorization": f"Bearer {tok['access_token']}"}, one)[:2]
        form = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]}).encode()
        r = hub.v1.respond("POST", "/auth/v1/token", "", {}, one, lambda n: form)
        got.append((s, json.loads(body)["error"]["code"], r[0]))

    threads = [threading.Thread(target=phone, args=(t,)) for t in toks]
    began = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert got == [(401, "token_expired", 200)] * 60 and time.monotonic() - began < 5


# -- three checks that each need their own test -------------------------------------------------------------------------


def test_a_code_is_its_clients_own(rig):
    rig.svc.config = AuthConfig((Client(CLIENT, "ios", (LINK,)), Client("sizeup-other", "ios", (LINK,))))
    s, raw, out, verifier = rig.authorize(CASEY)
    code_, _ = rig.code_of(out)
    status, body, _ = rig.exchange(code_, verifier, client="sizeup-other")
    assert (status, body["error"]) == (400, "invalid_grant") and rig.db.devices(CASEY) == []


def test_a_refresh_token_is_its_clients_own_and_is_not_spent_by_another(rig):
    t = rig.sign_in(CASEY)
    status, body, _ = rig.refresh(t["refresh_token"], client_id="sizeup-android")
    assert (status, body["error"]) == (400, "invalid_grant")
    spent = rig.mdb.db.execute("SELECT COUNT(*) FROM mobile_refresh WHERE used IS NOT NULL").fetchone()[0]
    assert spent == 0 and alive(rig, t["device_id"])


def test_a_logout_by_access_token_needs_the_devices_own_person(rig):
    t = rig.sign_in(CASEY)
    other = rig.keys.sign(OTIS, t["device_id"], rig.clock())
    assert rig.call("POST", "/auth/v1/revoke", body={"token": other})[0] == 200 and alive(rig, t["device_id"])
    assert rig.call("POST", "/auth/v1/revoke", body={"token": t["access_token"]})[0] == 200
    assert not alive(rig, t["device_id"])


def test_a_viewer_posting_devices_with_the_sign_in_off_is_answered_as_for_any_unknown_path(hub):
    from sizeup.cad.api import CadApi

    _, app, _ = hub
    app.cad.settings.post("users", {"action": "add", "name": "Riva Stone", "email": RIVA, "role": "platform_admin"})
    app.cad.settings.post("users", {"action": "add", "name": "Otis Lane", "email": OTIS, "role": "viewer"})
    api = CadApi(app.cad)
    got, unknown = (api.post(p, b'{"action":"revoke","id":"x"}', Identity(email=OTIS))
                    for p in ("/api/cad/devices", "/api/cad/nothing-here"))
    assert got == unknown and got[0] == 403


# -- what the app does later -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("later", ["dead", "idle-expired", "days later"])
def test_a_sign_out_sent_late_with_an_old_refresh_token_still_revokes(rig, later):
    t = rig.sign_in(CASEY)
    if later == "dead":
        again(rig, again(rig, t["refresh_token"]))
    rig.clock.t += {"dead": 86400, "idle-expired": 45 * 86400, "days later": 5 * 86400}[later]
    assert rig.call("POST", "/auth/v1/revoke", body={"token": t["refresh_token"]})[0] == 200
    assert not alive(rig, t["device_id"])


def test_a_late_sign_out_does_not_end_a_newer_sign_in_of_the_same_device(rig):
    first = rig.sign_in(CASEY)

    def sign_in_again():
        s, raw, out, verifier = rig.authorize(CASEY, device_id=first["device_id"])
        status, tok, _ = rig.exchange(rig.code_of(out)[0], verifier, device_id=first["device_id"])
        assert status == 200 and tok["device_id"] == first["device_id"]
        return tok

    sign_in_again()
    assert rig.call("POST", "/auth/v1/revoke", body={"token": first["refresh_token"]})[0] == 200
    assert alive(rig, first["device_id"])


# -- bodies being read at once, and the hourly prune ---------------------------------------------------------------------


def stall(rig, n, peer):
    """n sign-in POSTs whose bodies have not arrived: (the gate that lets them finish, their threads, those reading, the
    answers that came at once)."""
    gate, reading, done = threading.Event(), [], []

    def one():
        def read(limit):
            reading.append(1)
            gate.wait(10)
            return b"grant_type=x"
        done.append(rig.v1.respond("POST", "/auth/v1/token", "", {}, peer, read)[0])

    threads = [threading.Thread(target=one) for _ in range(n)]
    for t in threads:
        t.start()
    end = time.monotonic() + 10
    while len(reading) + len(done) < n and time.monotonic() < end:
        time.sleep(0.01)
    return gate, threads, reading, done


def finish(gate, threads):
    gate.set()
    for t in threads:
        t.join(10)


def test_the_bodies_read_at_once_are_capped_per_network_and_in_all(rig):
    gate, threads, reading, done = stall(rig, 200, "2001:db8:1:2::1")
    try:
        assert len(reading) == limits_mod.READS_PER_NETWORK and done == [429] * (200 - len(reading))
        more = [stall(rig, 80, f"203.0.113.{i}") for i in (1, 2)]     # other addresses, up to the total
        assert [len(m[2]) for m in more] == [80, limits_mod.READS_TOTAL - 160] and set(more[1][3]) == {503}
        for m in more:
            finish(m[0], m[1])
    finally:
        finish(gate, threads)
    assert rig.v1.limits._reads == {}                                 # every read gave its place back


def test_sixty_reads_from_one_address_at_once_are_all_taken(rig):
    gate, threads, reading, done = stall(rig, 60, "203.0.113.5")
    assert len(reading) == 60 and done == []
    finish(gate, threads)


def test_a_read_that_fails_gives_its_place_back(rig):
    def gone(limit):
        raise KeyboardInterrupt                                       # (as the server's 408: not an Exception)

    with pytest.raises(KeyboardInterrupt):
        rig.v1.respond("POST", "/auth/v1/token", "", {}, "203.0.113.5", gone)
    assert rig.v1.limits._reads == {}


def tokens_kept(rig):
    return rig.mdb.db.execute("SELECT COUNT(*) FROM mobile_refresh").fetchone()[0]


def test_ended_sign_ins_are_pruned_hourly_and_not_by_a_refresh(rig):
    assert rig.db.prune() == 0                                        # no tables yet: nothing to do
    old = rig.sign_in(CASEY)
    again(rig, old["refresh_token"])
    rig.clock.t += 181 * 86400
    new = rig.sign_in(RIVA)
    again(rig, new["refresh_token"])
    assert tokens_kept(rig) == 4                                      # the refresh deleted nothing
    assert rig.db.prune() == 2 and tokens_kept(rig) == 2
    rig.clock.t += 181 * 86400
    assert rig.db.prune() == 2
    rig.sign_in(OTIS)
    rig.clock.t += 181 * 86400
    rig.db._pruned = rig.clock() - 60                                 # within the hour: not again
    assert rig.db.prune() == 0 and tokens_kept(rig) == 1
    plan = rig.mdb.db.execute("EXPLAIN QUERY PLAN SELECT hash FROM mobile_refresh WHERE absolute_until < 1").fetchall()
    assert "mobile_refresh_absolute" in str(plan)


def test_a_task_that_may_not_write_skips_the_prune(tmp_path):
    clock, leader = Clock(), {"me": True}
    hub = Hub(tmp_path / "hub.sqlite", clock, fence=lambda: leader["me"])
    hub.sign_in(CASEY)
    clock.t += 181 * 86400
    leader["me"] = False
    assert hub.svc.db.prune() == 0 and hub.mdb.db.execute("SELECT COUNT(*) FROM mobile_refresh").fetchone()[0] == 1


def test_the_hub_built_with_the_sign_in_gives_its_janitor_the_prune(hub):
    cfg, app, _ = hub
    svc = make_auth(cfg, app, FakeAccess(), Switches(lambda: True, lambda: {"auth": True}), lambda m: None,
                    {ENV: f"k1:{SECRET}"})
    assert app.mobile_prune == svc.tidy


# -- how long a session lasts (#1252) -----------------------------------------------------------------------------

DAY = 86400


def alerting(rig):
    """The injected registration check, over a set of device ids the test changes."""
    on = set()
    rig.svc.has_alerts = lambda did: did in on
    return on


def signed_in(rig):
    t = rig.sign_in()
    return t, t["device_id"], rig.clock.t


def test_every_token_answer_says_when_the_session_ends_and_a_refresh_does_not_move_it(rig):
    t, did, t0 = signed_in(rig)
    assert t["session_expires_at"] == t0 + 180 * DAY
    rig.clock.t += 20 * DAY
    assert rig.refresh(t["refresh_token"])[1]["session_expires_at"] == t0 + 180 * DAY


def janitor(rig, until):
    """The hub's janitor, run daily up to `until` (it runs far oftener; the date it moves is written at most daily)."""
    while rig.clock.t + DAY < until:
        rig.clock.t += DAY
        rig.svc.tidy()
    rig.clock.t = until
    rig.svc.tidy()


def test_a_working_registration_waives_the_idle_limit_but_not_the_180_days(rig):
    on = alerting(rig)
    t, did, t0 = signed_in(rig)
    on.add(did)
    janitor(rig, t0 + 100 * DAY)
    t1 = rig.refresh(t["refresh_token"])[1]
    assert t1["session_expires_at"] == t0 + 180 * DAY
    janitor(rig, t0 + 180 * DAY - 60)
    assert rig.svc.session_live(did) and rig.svc.device_active(did)
    rig.clock.t = t0 + 180 * DAY + 1
    assert not rig.svc.session_live(did) and not rig.svc.device_active(did)
    assert rig.refresh(t1["refresh_token"])[1]["error"] == "invalid_grant"


def test_an_access_token_does_not_outlive_the_session(rig):
    on = alerting(rig)
    t, did, t0 = signed_in(rig)
    on.add(did)
    janitor(rig, t0 + 180 * DAY - 60)
    t1 = rig.refresh(t["refresh_token"])[1]
    bearer_ = {"Authorization": "Bearer " + t1["access_token"]}
    assert rig.svc.resolve(bearer_).device == did
    rig.clock.t += 120
    assert rig.svc.resolve(bearer_).code == "token_expired"


def test_the_push_check_and_the_admins_list_follow_the_moved_limit(rig):
    on = alerting(rig)
    t, did, t0 = signed_in(rig)
    on.add(did)
    janitor(rig, t0 + 60 * DAY)
    assert rig.svc.session_live(did)
    row = devadmin.listing(rig.svc, "", True)["devices"][0]
    assert row["ends_at"] == t0 + 180 * DAY and row["ended"] is False


def test_without_a_registration_the_list_shows_the_idle_date_and_then_ended(rig):
    t, did, t0 = signed_in(rig)
    assert devadmin.listing(rig.svc, "", True)["devices"][0]["ends_at"] == t0 + 30 * DAY
    janitor(rig, t0 + 31 * DAY)
    assert devadmin.listing(rig.svc, "", True)["devices"][0]["ended"] is True
    assert not rig.svc.session_live(did)


def test_every_phone_refused_at_once_signs_nobody_out_for_seven_days_after_it_was_last_seen_working(rig):
    """A bad push key can mark every registration refused at the same moment."""
    on = alerting(rig)
    t, did, t0 = signed_in(rig)
    on.add(did)
    janitor(rig, t0 + 90 * DAY)  # the app was never opened
    on.clear()
    janitor(rig, t0 + 97 * DAY - 60)
    assert rig.svc.session_live(did)
    assert "refresh_token" in rig.refresh(t["refresh_token"])[1]


def test_after_the_grace_the_idle_rule_applies_again(rig):
    on = alerting(rig)
    t, did, t0 = signed_in(rig)
    on.add(did)
    janitor(rig, t0 + 90 * DAY)
    on.clear()
    janitor(rig, t0 + 98 * DAY + 60)  # written daily: 7 to 8 days
    assert not rig.svc.session_live(did)
    assert rig.refresh(t["refresh_token"])[1]["error"] == "invalid_grant"


def test_losing_alerts_soon_after_a_use_leaves_the_30_days_from_that_use(rig):
    on = alerting(rig)
    t, did, t0 = signed_in(rig)
    on.add(did)
    janitor(rig, t0 + 2 * DAY)
    on.clear()
    janitor(rig, t0 + 29 * DAY)
    assert rig.svc.session_live(did)
    janitor(rig, t0 + 30 * DAY + 60)
    assert not rig.svc.session_live(did)


def test_a_session_that_has_gone_idle_stays_ended_if_alerts_come_back(rig):
    on = alerting(rig)
    t, did, t0 = signed_in(rig)
    janitor(rig, t0 + 31 * DAY)
    on.add(did)
    janitor(rig, t0 + 33 * DAY)
    assert not rig.svc.session_live(did)
    assert rig.refresh(t["refresh_token"])[1]["error"] == "invalid_grant"


def test_the_date_is_written_at_most_daily(rig):
    on = alerting(rig)
    t, did, t0 = signed_in(rig)
    on.add(did)
    janitor(rig, t0 + 40 * DAY)
    dates = set()
    for _ in range(48):
        rig.clock.t += 3600
        rig.svc.tidy()
        dates.add(rig.svc.db.session_until(did))
        assert 7 * DAY <= rig.svc.db.session_until(did) - rig.clock.t <= 8 * DAY
    assert len(dates) <= 3


def test_a_failing_registration_check_is_a_no_and_breaks_nothing(rig):
    def broken(did):
        raise RuntimeError("invented")

    rig.svc.has_alerts = broken
    t, did, t0 = signed_in(rig)
    rig.clock.t = t0 + DAY
    rig.svc.tidy()
    assert "refresh_token" in rig.refresh(t["refresh_token"])[1]
    assert any("registration check failed" in line for line in rig.logs)


def test_a_registration_check_that_raises_counts_as_no(rig):
    def broken(did):
        raise RuntimeError("invented")

    rig.svc.has_alerts = broken
    t, did, t0 = signed_in(rig)
    janitor(rig, t0 + 25 * DAY)
    assert rig.svc.db.session_until(did) == t0 + 30 * DAY  # nothing moved
    assert devadmin.listing(rig.svc, "", True)["devices"][0]["ends_at"] == t0 + 30 * DAY
    janitor(rig, t0 + 31 * DAY)
    assert rig.refresh(t["refresh_token"])[1]["error"] == "invalid_grant"


def test_only_the_phone_with_working_alerts_is_kept_alive(rig):
    on = alerting(rig)
    with_alerts, without = rig.sign_in(CASEY), rig.sign_in(RIVA)
    t0 = rig.clock.t
    on.add(with_alerts["device_id"])
    janitor(rig, t0 + 40 * DAY)
    assert rig.svc.session_live(with_alerts["device_id"])
    assert not rig.svc.session_live(without["device_id"])
    assert rig.refresh(without["refresh_token"])[1]["error"] == "invalid_grant"
    assert "refresh_token" in rig.refresh(with_alerts["refresh_token"])[1]


def test_the_hourly_check_still_runs_after_the_clock_is_set_back(rig):
    asked = []
    rig.svc.has_alerts = lambda did: asked.append(did) or False
    signed_in(rig)
    rig.clock.t += DAY
    rig.svc.tidy()
    rig.svc.tidy()
    assert len(asked) == 1  # hourly
    rig.clock.t -= 7200
    rig.svc.tidy()
    assert len(asked) == 2


# -- the live stream (#561) with the real sign-in --------------------------------------------------------------


@pytest.fixture
def live_hub(tmp_path):
    """A real hub and WebServer with the real sign-in and `stream` on: real devices, real Settings, a real change log."""
    from sizeup.app import make_app
    from sizeup.cad.api import CadApi
    from tests.test_cloud import hub_cfg

    cfg = hub_cfg(tmp_path, mobile_enabled=True, mobile_features=("auth", "stream"),
                  mobile_clients=((CLIENT, "ios", (LINK,)),))
    app = make_app(cfg).start()
    sw = Switches(lambda: True, lambda: {"auth": True, "stream": True})
    svc = make_auth(cfg, app, FakeAccess(), sw, lambda m: None, {ENV: f"k1:{SECRET}"})
    srv = WebServer("127.0.0.1", 0, {}, lambda: {}, lambda c: None, lambda i: False, access=FakeAccess(), role="hub",
                    mobile=sw, mobile_auth=svc, cad=CadApi(app.cad))
    v1 = srv.httpd.RequestHandlerClass.v1
    v1.changes.heartbeat_s, v1.changes.tick_s, v1.changes.recorder.batch_s = 0.3, 0.05, 0.02
    v1.changes.prepare()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield SimpleNamespace(app=app, svc=svc, v1=v1, port=srv.httpd.server_address[1])
    srv.shutdown()
    v1.changes.close()
    app.stop()


def enroll(v1, email, name="phone") -> dict:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    q = urllib.parse.urlencode({"response_type": "code", "client_id": CLIENT, "redirect_uri": LINK, "state": "s",
                                "code_challenge": challenge, "code_challenge_method": "S256", "device_name": name})
    s, raw, _, out = confirmed(v1, q, {"X-Test-User": email, "User-Agent": UA})
    assert s == 302, raw
    c = urllib.parse.parse_qs(urllib.parse.urlsplit(out["Location"]).query)["code"][0]
    body = urllib.parse.urlencode({"grant_type": "authorization_code", "code": c, "code_verifier": verifier,
                                   "client_id": CLIENT, "redirect_uri": LINK}).encode()
    s, raw, _, _ = v1.respond("POST", "/auth/v1/token", "", {"User-Agent": UA}, "198.51.100.7", lambda n: body)
    assert s == 200, raw
    return json.loads(raw)


def test_a_signed_in_stream_hears_changes_and_closes_when_the_sign_in_no_longer_holds(live_hub):
    from tests.test_api_v1_changes import Sse

    h = live_hub
    settings = h.app.cad.settings
    people = (("Riva Stone", RIVA, "admin"), ("Casey Rivera", CASEY, "dispatcher"), ("Otis Lane", OTIS, "viewer"),
              ("Eve Park", EVE, "dispatcher"))
    for name, email, role in people:
        settings.post("users", {"action": "add", "name": name, "email": email, "role": role})
    tokens = {"revoke": enroll(h.v1, CASEY, "a"), "sign out": enroll(h.v1, CASEY, "b"),
              "demote": enroll(h.v1, EVE), "deactivate": enroll(h.v1, OTIS), "stays": enroll(h.v1, RIVA)}

    for headers in ({}, {"Authorization": "Bearer nonsense"}):
        for path in ("/api/v1/stream", "/api/v1/changes"):
            s = Sse(h.port, path, headers)
            assert s.status == 401 and json.loads(s.resp.read())["error"]["code"] == "unauthorized"
            s.close()

    streams = {}
    for what, tok in tokens.items():
        streams[what] = Sse(h.port, headers={"Authorization": f"Bearer {tok['access_token']}"})
        assert streams[what].status == 200 and streams[what].until("hello")
    h.app.cad.auto.set_mode("pcfd", "Lt. Ruiz")
    h.app.cad.create({"type": "STRU", "address": "5 Sample Way", "operator": "Lt. Ruiz"})
    for what, s in streams.items():
        assert s.until("change")[2]["kind"] == "incident", what

    def user(email):
        return settings.store.one("SELECT id FROM operators WHERE email = ?", (email,))

    began = time.time()
    h.svc.revoke_device(tokens["revoke"]["device_id"], RIVA)
    body = urllib.parse.urlencode({"token": tokens["sign out"]["refresh_token"]}).encode()
    urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{h.port}/auth/v1/revoke", data=body), timeout=5)
    settings.post("users", {"action": "edit", "id": user(EVE)["id"], "role": "viewer"})
    settings.post("users", {"action": "deactivate", "id": user(OTIS)["id"]})
    for what in ("revoke", "sign out", "demote", "deactivate"):
        e = streams[what].until("close", timeout=8)
        assert e and e[2]["reason"] == "revoked", (what, e)
        assert streams[what].event() is None
    assert time.time() - began < 7                                              # (asked again every 5 s)

    h.app.cad.create({"type": "ALARM", "address": "8 Example Rd", "operator": "Lt. Ruiz"})
    assert streams["stays"].until("change")                                     # the others' going changed nothing here
    for what, tok in tokens.items():
        s = Sse(h.port, headers={"Authorization": f"Bearer {tok['access_token']}"})
        assert s.status == (200 if what in ("demote", "stays") else 401), what      # a viewer may read: it reopens
        s.close()
    for s in streams.values():
        s.close()


def test_the_stream_ignores_an_access_jwt_of_another_application(live_hub, monkeypatch):
    """Behind an Access application that admits the app's service token, every request arrives with that application's
    JWT: the stream asks neither it nor the console's Access, only the device token."""
    from tests.test_api_v1_changes import Sse

    h = live_hub
    h.app.cad.settings.post("users", {"action": "add", "name": "Casey Rivera", "email": CASEY, "role": "dispatcher"})
    token = enroll(h.v1, CASEY)["access_token"]
    asked = []
    monkeypatch.setattr(FakeAccess, "identify", lambda self, headers: asked.append(1))       # (enrolled: not again)
    jwt = "eyJhbGciOiJSUzI1NiJ9.eyJhdWQiOiJhbm90aGVyLWFwcCJ9.c2ln"                            # invented, and not ours
    access = {"Cf-Access-Jwt-Assertion": jwt, "Cookie": f"CF_Authorization={jwt}", "X-Test-User": CASEY}
    s = Sse(h.port, headers=access)                                          # no device token: nobody
    assert s.status == 401
    s.close()
    s = Sse(h.port, headers={**access, "Authorization": f"Bearer {token}"})
    assert s.status == 200 and s.until("hello")
    s.close()
    assert not asked


def test_a_stream_stays_valid_past_the_access_token_and_not_past_the_sign_in(rig):
    tok = rig.sign_in(CASEY)
    me = Principal(tok["device_id"], CASEY)
    rig.clock.t += ACCESS_TTL_S + 3600                                          # the token is dead, the sign-in is not
    assert rig.api(token=tok["access_token"])[0] == 401 and rig.svc.valid(me)
    rig.clock.t += IDLE_S                                                       # nobody refreshed it for 30 days
    assert not rig.svc.valid(me)
