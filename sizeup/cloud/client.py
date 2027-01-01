"""The station's HTTPS client to the hub: one kept-alive connection per thread (a new TLS handshake
through Cloudflare per request would add ~100-200 ms to every "talking now" update), the bearer
token on every request and, when set, the Cloudflare Access service-token headers."""

from __future__ import annotations

import http.client
import json
import math
import random
import ssl
import time
from typing import Callable
from urllib.parse import urlsplit


# The hub's 401 / 409 reasons (sizeup/cloud/stations.py REASONS): what to do on this side. The token is SIZEUP_STATION_TOKEN in
# /etc/sizeup/station.env (`sudo sizeup-station secrets`), the id [station] id in /etc/sizeup/config.toml.
REFUSED_HINT = {
    "no_token": "set SIZEUP_STATION_TOKEN (sizeup-station secrets)",
    "token_unknown": "check SIZEUP_STATION_TOKEN (sizeup-station secrets): an admin issues one in Settings > Platform > Stations",
    "token_revoked": "an admin revoked it: ask for a new one (Settings > Platform > Stations: Rotate)",
    "id_mismatch": "the token is another station's: check [station] id in the config and SIZEUP_STATION_TOKEN "
                   "(Settings > Platform > Stations)",
    "read_only": "that is a status token: the station needs its station token",
    "multi_station_off": "the hub takes one station until multi-station lands: this one waits (its outbox keeps everything)",
    "rate_limited": "too many refused requests from here: check SIZEUP_STATION_TOKEN (sizeup-station secrets)",
}

# Cloudflare's bot protection answered, not the hub (#1595): a challenge only a browser can pass. Neither the token nor the
# service token is at fault; it is tried again like any outage.
BLOCKED = "bot_protection"
BLOCKED_SAID = ("Cloudflare is blocking this station (bot protection). Its keys are not the problem: an admin must let "
                "/api/station/ through in Cloudflare")


def blocked(r) -> bool:
    """This answer is Cloudflare's challenge (its header cf-mitigated)."""
    return r.status in (403, 429, 503) and (r.getheader("cf-mitigated") or "").strip().lower() == "challenge"


def _plain(o):
    """json.dumps' default: a numpy scalar as its Python value, anything else as its text."""
    return o.item() if hasattr(o, "item") else str(o)


def finite(v):
    """v with every NaN / Infinity (a float, or a numpy scalar that is one) as None, through dicts, lists and tuples."""
    if isinstance(v, dict):
        return {k: finite(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [finite(x) for x in v]
    if hasattr(v, "item") and not isinstance(v, (str, bytes)):
        try:
            v = v.item()
        except (TypeError, ValueError):     # an array of more than one: json.dumps' default writes its text
            return v
    return None if isinstance(v, float) and not math.isfinite(v) else v


def dumps(obj, default: Callable | None = _plain) -> bytes:
    """Station <-> hub JSON is RFC 8259 (no NaN, no Infinity: contracts/README.md), compact. A number that is not
    finite goes as null: json.dumps' default wrote the bare token NaN, which no other reader takes, and the hub's clock
    skew read from one was NaN. Strict first; the walk only when that refuses for that reason. The hub's answers
    (sizeup/cloud/hub.py _json) pass default=None: an object it can't write stays a TypeError there."""
    try:
        return json.dumps(obj, separators=(",", ":"), default=default, allow_nan=False).encode()
    except ValueError as e:
        if "Out of range float" not in str(e):    # (a circular reference: as before)
            raise
        return json.dumps(finite(obj), separators=(",", ":"), default=default, allow_nan=False).encode()


def _null(_name: str) -> None:
    return None


def _finite_float(s: str) -> float | None:
    """A number token as a float, None when it doesn't fit one (1e999 reads as Infinity otherwise)."""
    f = float(s)
    return f if math.isfinite(f) else None


def loads(raw: bytes | str):
    """JSON from the other side, with the bare tokens NaN / Infinity / -Infinity (an older sender) and a number too big
    for a float (1e999) read as None: nothing made from one is ever NaN or infinite."""
    return json.loads(raw, parse_constant=_null, parse_float=_finite_float)


# The hub refused what was sent itself, not the station or the moment: the same body is refused again (a malformed
# event, a batch too large). The outbox splits such a batch to find the event (sizeup/cloud/station.py _rejected);
# everything else (5xx, network, 401 / 403 / 404 / 408 / 409 / 429) is retried as it is, with backoff (408: the hub got
# a body cut short, #1111). A 400 bad_json is sent again whole once, at once, before it is split (station.py _bad_json).
REJECTED = frozenset({400, 413, 422})


class HubError(RuntimeError):
    def __init__(self, msg: str, status: int = 0, retry_after: float | None = None, reason: str = "",
                 body: dict | None = None):
        super().__init__(msg)
        self.status = status       # 0 = never reached the hub (network, TLS, timeout)
        self.retry_after = retry_after   # the hub's Retry-After (a deploy's handoff: 503 + 2 s), seconds
        self.reason = reason       # the hub's word for a refusal ({error, reason}: "id_mismatch", ...), "" none
        self.body = body           # the hub's JSON answer, when it sent one ({error, reason, ...})


def retry_after(value) -> float | None:
    """A Retry-After header in seconds (the delta form only; the date form: None)."""
    try:
        v = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return v if 0 <= v <= 3600 else None


class Backoff:
    """The link threads' wait after a failure (#247). A hub deploy is a gap of seconds now (the hot/cold handoff:
    a 503 with Retry-After from the old task, a Cloudflare 502 / 530 for a moment), so the first tries come quickly:
    first doubling, at most fast_cap for the first fast_for seconds of a failure streak; only an outage longer than
    that backs off to cap. The hub's Retry-After is taken (within those bounds). ok() ends the streak."""

    def __init__(self, first: float = 1.0, fast_cap: float = 5.0, cap: float = 60.0, fast_for: float = 180.0,
                 clock: Callable[[], float] = time.monotonic, jitter: Callable[[float, float], float] = random.uniform):
        self.first, self.fast_cap, self.cap, self.fast_for = first, fast_cap, cap, fast_for
        self.clock, self.jitter = clock, jitter
        self.since: float | None = None
        self.n = 0

    def fail(self, err: BaseException | None = None) -> float:
        now = self.clock()
        if self.since is None:
            self.since, self.n = now, 0
        self.n += 1
        cap = self.fast_cap if now - self.since < self.fast_for else self.cap
        wait = min(cap, self.first * 2 ** min(self.n - 1, 30))
        ra = getattr(err, "retry_after", None)
        if ra is not None:
            wait = min(cap, max(0.5, ra))
        return wait * self.jitter(0.8, 1.2)

    def ok(self) -> None:
        self.since, self.n = None, 0


class HubClient:
    def __init__(self, base_url: str, token: str, access_id: str = "", access_secret: str = "",
                 timeout: float = 15.0, user_agent: str = ""):
        u = urlsplit(base_url)
        self.https = u.scheme == "https"
        self.host, self.port = u.hostname or "", u.port or (443 if self.https else 80)
        self.prefix = (u.path or "").rstrip("/")
        self.timeout = timeout
        from sizeup import USER_AGENT
        self.headers = {"Authorization": f"Bearer {token}", "User-Agent": user_agent or USER_AGENT + " station", "Accept": "application/json"}
        if access_id and access_secret:
            self.headers.update({"CF-Access-Client-Id": access_id, "CF-Access-Client-Secret": access_secret})
        self._conn: http.client.HTTPConnection | None = None
        self._conn_timeout = 0.0
        self.last_sent = 0                 # the last request's body, bytes as sent

    def _connect(self, timeout: float) -> http.client.HTTPConnection:
        if self._conn is None or self._conn_timeout != timeout:
            self.close()
            if self.https:
                self._conn = http.client.HTTPSConnection(self.host, self.port, timeout=timeout,
                                                         context=ssl.create_default_context())
            else:
                self._conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
            self._conn_timeout = timeout
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except OSError:
                pass
        self._conn = None

    def get_bytes(self, path: str, timeout: float | None = None) -> bytes:
        """GET, the answer's bytes as they are (a pool job's audio, #639 phase 2). HubError on anything but a 2xx."""
        conn = self._connect(timeout or self.timeout)
        try:
            conn.request("GET", self.prefix + path, headers=dict(self.headers))
            r = conn.getresponse()
            raw = r.read()
        except (OSError, http.client.HTTPException) as e:
            self.close()
            raise HubError(f"can't reach the hub: {type(e).__name__}: {e}") from e
        if not 200 <= r.status < 300:
            self.close()
            if blocked(r):
                raise HubError(BLOCKED_SAID, r.status, retry_after(r.getheader("Retry-After")), BLOCKED)
            raise HubError(f"hub said {r.status}", r.status, retry_after(r.getheader("Retry-After")))
        return raw

    def request(self, method: str, path: str, body: dict | None = None, timeout: float | None = None,
                gzip_body: bool = False, raw_gzip: bytes | None = None) -> dict:
        """JSON in, JSON out. HubError on anything but a 2xx JSON answer (the connection is then dropped). gzip_body:
        the body gzipped (the aircraft posts, #235: an endpoint that takes it). raw_gzip: a JSON body already gzipped
        (the station's spooled log batches, sizeup/cloud/logship.py), sent as it is."""
        data = dumps(body) if body is not None else raw_gzip
        headers = dict(self.headers, **({"Content-Type": "application/json"} if data is not None else {}))
        if raw_gzip is not None and body is None:
            headers["Content-Encoding"] = "gzip"
        elif gzip_body and data is not None:
            import gzip
            data = gzip.compress(data, 6)
            headers["Content-Encoding"] = "gzip"
        self.last_sent = len(data or b"")
        for attempt in (0, 1):     # a kept-alive connection the hub (or Cloudflare) closed: one quiet retry
            conn = self._connect(timeout or self.timeout)
            try:
                conn.request(method, self.prefix + path, body=data, headers=headers)
                r = conn.getresponse()
                raw = r.read()
            except (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError) as e:
                self.close()
                if attempt == 0:
                    continue
                raise HubError(f"hub closed the connection: {e}") from e
            except (OSError, http.client.HTTPException) as e:
                self.close()
                raise HubError(f"can't reach the hub: {type(e).__name__}: {e}") from e
            if r.getheader("Connection", "").lower() == "close":
                self.close()
            if not 200 <= r.status < 300:
                self.close()
                if blocked(r):
                    raise HubError(BLOCKED_SAID, r.status, retry_after(r.getheader("Retry-After")), BLOCKED)
                reason, doc = "", None
                try:
                    doc = loads(raw)
                    msg = doc.get("error") or raw[:200].decode(errors="replace")
                    reason = str(doc.get("reason") or "")[:40]
                except (ValueError, AttributeError):
                    doc = None
                    msg = raw[:200].decode(errors="replace").strip() or r.reason
                if (r.status == 401 and reason) or (r.status == 409 and reason == "multi_station_off") \
                        or (r.status == 429 and reason == "rate_limited"):
                    # the hub refused this station's token (sizeup/cloud/stations.py): what and what to do, never the token
                    raise HubError(f"hub refused this station ({reason}): {msg}"
                                   + (f" · {REFUSED_HINT[reason]}" if reason in REFUSED_HINT else ""), r.status,
                                   reason=reason, body=doc if isinstance(doc, dict) else None)
                # Cloudflare Access answers a missing/expired service token with a login page (302/403 HTML)
                raise HubError(f"hub said {r.status}: {msg}", r.status, retry_after(r.getheader("Retry-After")), reason,
                               doc if isinstance(doc, dict) else None)
            try:
                return loads(raw or b"{}")
            except ValueError as e:
                self.close()
                raise HubError(f"hub sent something that isn't JSON ({r.getheader('Content-Type')}): "
                               "is Cloudflare Access letting the station through?", r.status) from e
        raise HubError("unreachable")
