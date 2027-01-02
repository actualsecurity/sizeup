"""Sharing the production hub (#619, docs/mobile-api.md "Sharing the production hub"): /api/v1 is inert until switched
on, a v1 failure never reaches the console, v1 is capped, and the app's door is a device token only. The console's own
responses are pinned in test_console_pin.py. The values here are invented."""
from __future__ import annotations

import itertools
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from sizeup import rbac
from sizeup.api.v1 import handler as v1_handler
from sizeup.api.v1 import limits as limits_mod
from sizeup.api.v1.errors import JSON
from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.routes import NEEDS, PUBLIC, ROLES, ROUTES, Route
from sizeup.api.v1.switches import FEATURES, Switches
from sizeup.cloud.access import Identity
from sizeup.config import ConfigError, load
from sizeup.fence import FencedWrite
from sizeup.web import server as web_server
from tests.test_cad import make_cad
from tests.test_cloud import HubRun, hub_cfg
from tests.test_roles import AMY, CASEY, DEE, JORDAN, VAL, people

ROOT = Path(__file__).resolve().parent.parent
DEVICE = Principal("dev-0001", "member@example.org")


class Box:
    """The switches as a test turns them: read on every request, like the hub's config."""

    def __init__(self, enabled=True, **flags):
        self.enabled, self.flags = enabled, flags

    def switches(self, **kw) -> Switches:
        return Switches(lambda: self.enabled, lambda: self.flags, **kw)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def table(seen: list, boom: Exception | None = None):
    def h(ctx):
        seen.append(ctx.principal)
        if boom is not None:
            raise boom
        return 200, {"ok": True, "features": ctx.features}
    return [Route("GET", "/api/v1/meta", h, "public"),
            Route("GET", "/api/v1/things", h, "device", "reads", "read"),
            Route("POST", "/api/v1/things", h, "device", "push", "read"),
            Route("GET", "/api/v1/open", h, "public", "reads"),
            Route("GET", "/api/v1/bare", h, "device", role="read")]  # no flag: only the master switch gates it


def err(r):
    status, body, ctype, headers = r
    assert ctype == JSON and headers["Cache-Control"] == "no-store"
    e = json.loads(body)["error"]
    return status, e["code"], headers


class Standing:
    """The CAD as far as the handler's role check goes: everyone is an active viewer."""
    clock = staticmethod(time.time)

    def __init__(self):
        self.settings = self

    def standing_readonly(self, email):
        return {"email": email, "role": "viewer", "active": True, "may": "viewer", "bootstrap": False}


# -- the master switch and the flags ----------------------------------------------------------------------------

def test_the_switch_is_off_by_default_and_every_v1_path_but_meta_is_a_404():
    seen, resolved = [], []
    v1 = V1(table(seen), resolver=lambda h: resolved.append(1))
    for method, path in [("GET", "/api/v1/things"), ("POST", "/api/v1/things"), ("GET", "/api/v1/open"),
                         ("GET", "/api/v1/nope"), ("DELETE", "/api/v1/things"), ("POST", "/api/v1/meta"),
                         ("PUT", "/api/v1/meta"), ("OPTIONS", "/api/v1/meta")]:
        status, code, _ = err(v1.respond(method, path, "", {"Authorization": "Bearer x"}))
        assert (status, code) == (404, "not_found"), (method, path)
    assert seen == [] and resolved == []            # no handler, no token read
    for method in ("GET", "HEAD"):
        assert v1.respond(method, "/api/v1/meta", "", {})[0] == 200
    assert v1.respond("GET", "/api/v1/" + "x" * 600, "", {})[0] == 414


def test_off_is_the_same_answer_as_a_path_that_does_not_exist():
    v1 = V1(table([]), switches=Box(enabled=False).switches())
    assert v1.respond("GET", "/api/v1/things", "", {})[1] == v1.respond("GET", "/api/v1/nope", "", {})[1]


def test_the_switch_is_read_on_every_request_and_meta_reports_every_flag_off_when_it_is_off():
    box, seen = Box(enabled=False, reads=True), []
    v1 = V1(table(seen), switches=box.switches(), resolver=lambda h: DEVICE, cad=Standing())
    meta = lambda: json.loads(v1.respond("GET", "/api/v1/meta", "", {})[1])["features"]
    assert meta() == {f: False for f in FEATURES}
    assert v1.respond("GET", "/api/v1/things", "", {})[0] == 404
    box.enabled = True
    assert v1.respond("GET", "/api/v1/things", "", {})[0] == 200
    assert meta() == {**{f: False for f in FEATURES}, "reads": True}
    box.enabled = False
    assert v1.respond("GET", "/api/v1/things", "", {})[0] == 404 and meta()["reads"] is False
    assert seen.count(DEVICE) == 1                    # the one handler run of /things: the two 404s ran nothing


def test_a_flag_off_route_behaves_like_the_switch_off_and_a_flag_on_one_is_served():
    box, seen = Box(reads=False, push=False), []
    v1 = V1(table(seen), switches=box.switches(), resolver=lambda h: DEVICE, cad=Standing())
    for method, path in [("GET", "/api/v1/things"), ("POST", "/api/v1/things"), ("GET", "/api/v1/open")]:
        assert err(v1.respond(method, path, "", {}))[:2] == (404, "not_found")
    box.flags["reads"] = True
    assert v1.respond("GET", "/api/v1/things", "", {})[0] == 200 and v1.respond("GET", "/api/v1/open", "", {})[0] == 200
    status, _, _, headers = v1.respond("POST", "/api/v1/things", "", {})  # its own flag off: no such method here
    assert status == 405 and headers["Allow"] == "GET"
    assert v1.respond("GET", "/api/v1/meta", "", {})[0] == 200
    flags = json.loads(v1.respond("GET", "/api/v1/meta", "", {})[1])["features"]
    assert list(flags) == list(FEATURES) and flags["reads"] and not flags["push"]


def test_a_route_with_no_flag_is_gated_by_the_master_switch_alone():
    box = Box(enabled=False)
    v1 = V1(table([]), switches=box.switches(), resolver=lambda h: DEVICE, cad=Standing())
    assert v1.respond("GET", "/api/v1/bare", "", {})[0] == 404
    box.enabled = True
    assert v1.respond("GET", "/api/v1/bare", "", {})[0] == 200


def test_a_broken_switch_is_an_off_switch():
    def boom():
        raise RuntimeError("no config")
    v1 = V1(table([]), switches=Switches(boom))
    assert v1.respond("GET", "/api/v1/things", "", {})[0] == 404 and v1.respond("GET", "/api/v1/meta", "", {})[0] == 200
    assert V1(table([]), switches=Switches(lambda: True, boom)).respond("GET", "/api/v1/things", "", {})[0] == 404


def test_every_route_declares_its_flag_its_role_and_who_may_call_it():
    assert ROUTES and all(r.need in NEEDS for r in ROUTES)
    for r in ROUTES:
        if (r.method, r.path) in PUBLIC:
            # meta: the one route served with mobile off; a public route has no person, so no flag and no role
            assert r.need == "public" and r.flag == "" and r.role == ""
        else:
            assert r.need == "device" and r.flag in FEATURES, (r.method, r.path)   # the flag it needs
            assert r.role in ROLES, (r.method, r.path)                              # and the least role
    assert set(FEATURES) == {"auth", "reads", "stream", "push", "media", "responders", "incoming_page", "rigs", "rig_choice", "around",
                             "lookup", "listen", "documents", "site_info", "auto_answers", "profiles", "area",
                             "dispatching", "listen_clips", "response_location",
                             "rig_follow", "chief_cars", "driver_lists", "manning", "alert_times", "rig_signs",
                             "map_objects", "map_outlines", "map_base",
                             "live_card", "live_card_start"}


# -- the catch-all ----------------------------------------------------------------------------------------------

def test_a_handler_that_raises_is_a_500_in_the_envelope_and_logs_the_class_only():
    logs, secret = [], "Bearer sk-live-0123456789abcdef"
    v1 = V1(table([], ValueError(f"bad token {secret}")), switches=Box(reads=True).switches(),
            resolver=lambda h: DEVICE, cad=Standing(), log=logs.append)
    status, code, headers = err(v1.respond("GET", "/api/v1/things", "q=1", {"Authorization": secret}))
    assert (status, code) == (500, "internal")
    assert logs == ["api v1: GET /api/v1/things failed: ValueError"]
    assert "sk-live" not in json.dumps(logs) and "bad token" not in json.dumps(logs)


def test_the_log_names_the_route_template_never_the_path_a_token_could_be_in():
    logs = []

    def boom(ctx):
        raise KeyError("x")
    v1 = V1([Route("GET", "/api/v1/things/{id}", boom, "public", "reads")], switches=Box(reads=True).switches(),
            log=logs.append)
    assert v1.respond("GET", "/api/v1/things/sk-live-0123456789abcdef", "", {})[0] == 500
    assert logs == ["api v1: GET /api/v1/things/{id} failed: KeyError"]
    v1 = V1([], switches=Box().switches(), log=logs.append, resolver=None)
    assert v1._where("/api/v1/other/sk-live-0123") == "/api/v1/..."


def test_a_broken_resolver_or_log_is_a_500_not_a_crash_and_no_handler_runs():
    seen = []

    def resolver(h):
        raise OSError("keystore down")

    def log(msg):
        raise OSError("disk full")
    v1 = V1(table(seen), switches=Box(reads=True).switches(), resolver=resolver, log=log)
    assert err(v1.respond("GET", "/api/v1/things", "", {}))[:2] == (500, "internal") and seen == []


def test_the_handover_signal_is_not_swallowed():
    from sizeup.fence import FencedWrite
    v1 = V1(table([], FencedWrite("not the leader")), switches=Box(reads=True).switches(), resolver=lambda h: DEVICE, cad=Standing())
    with pytest.raises(FencedWrite):
        v1.respond("GET", "/api/v1/things", "", {})


def test_the_in_flight_slot_is_given_back_when_a_handler_raises():
    v1 = V1(table([], KeyError("x")), switches=Box(reads=True).switches(), resolver=lambda h: DEVICE, cad=Standing(),
            limits=Limits(1, 1, Clock()), log=lambda m: None)
    for _ in range(3):
        assert v1.respond("GET", "/api/v1/things", "", {})[0] == 500        # never a 503 busy: the slot came back


@pytest.fixture
def hub_with_v1(tmp_path, monkeypatch):
    """A real hub (the console and its database) with [mobile] on and a v1 route table that fails on /api/v1/boom."""
    seen = []

    def boom(ctx):
        raise RuntimeError("secret body " + (ctx.headers.get("Authorization") or ""))
    routes = table(seen) + [Route("GET", "/api/v1/boom", boom, "public", "reads")]
    on = Switches(lambda: True, lambda: {"reads": True})
    built = []                         # the V1 the server makes (a test that needs its limiter's clock reaches it here)

    def make(**kw):
        built.append(V1(routes, **{**kw, "switches": on}))
        return built[-1]
    monkeypatch.setattr(web_server, "V1", make)
    h = HubRun(hub_cfg(tmp_path, mobile_enabled=True))
    h.seen = seen
    h.v1s = built
    yield h
    h.close()


def http(url, path, method="GET", headers=None, data=None):
    req = urllib.request.Request(url + path, method=method, headers=headers or {}, data=data)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def test_a_v1_failure_never_stops_the_console(hub_with_v1, capsys):
    h = hub_with_v1
    status, _, body = http(h.url, "/api/v1/boom", headers={"Authorization": "Bearer sk-live-1234"})
    assert status == 500 and json.loads(body)["error"]["code"] == "internal"
    for _ in range(3):
        assert http(h.url, "/api/v1/boom")[0] == 500
        assert http(h.url, "/healthz")[0] == 200
        assert http(h.url, "/api/cad/whoami")[0] == 200
    out = capsys.readouterr().out
    assert "api v1: GET /api/v1/boom failed: RuntimeError" in out
    assert "secret body" not in out and "sk-live" not in out


# -- resource caps ----------------------------------------------------------------------------------------------

def test_the_token_buckets_are_the_designs_reads_10_a_second_burst_30_writes_2_burst_10():
    clock = Clock()
    lim = Limits(clock=clock)
    assert [lim.admit("d1", False) for _ in range(30)] == [0] * 30
    assert lim.admit("d1", False) == 1                           # the 31st: wait 1 s
    clock.t += 0.1
    assert lim.admit("d1", False) == 0 and lim.admit("d1", False) == 1     # 10 a second: one token per 0.1 s
    clock.t += 10
    assert [lim.admit("d1", False) for _ in range(30)] == [0] * 30       # refilled, never past the burst
    assert lim.admit("d1", False) > 0
    assert [lim.admit("d1", True) for _ in range(10)] == [0] * 10       # writes: their own bucket
    assert lim.admit("d1", True) == 1
    clock.t += 0.5
    assert lim.admit("d1", True) == 0 and lim.admit("d1", True) == 1
    assert lim.admit("d2", False) == 0 and lim.admit("d2", True) == 0    # another device: its own


def test_a_head_is_limited_as_a_read_like_a_get():
    v1 = V1(table([]), switches=Box(reads=True, push=True).switches(), resolver=lambda h: DEVICE, cad=Standing(),
            limits=Limits(clock=Clock()))
    assert all(v1.respond("GET", "/api/v1/things", "", {})[0] == 200 for _ in range(30))     # the read burst, used up
    assert v1.respond("GET", "/api/v1/things", "", {})[0] == 429
    status, _, _, headers = v1.respond("HEAD", "/api/v1/things", "", {})
    assert status == 429 and headers["Retry-After"] == "1"                 # a HEAD is a read: the same empty bucket
    assert v1.respond("POST", "/api/v1/things", "", {})[0] == 200          # ... and not the writes' fresh one


def test_the_limit_is_a_429_with_retry_after_and_the_envelopes_retry_after_s():
    clock = Clock()
    v1 = V1(table([]), switches=Box(reads=True, push=True).switches(), resolver=lambda h: DEVICE, cad=Standing(),
            limits=Limits(clock=clock))
    assert all(v1.respond("POST", "/api/v1/things", "", {})[0] == 200 for _ in range(10))
    status, body, _, headers = v1.respond("POST", "/api/v1/things", "", {})
    assert status == 429 and headers["Retry-After"] == "1"
    e = json.loads(body)["error"]
    assert e["code"] == "rate_limited" and e["retry_after_s"] == 1
    assert v1.respond("GET", "/api/v1/things", "", {})[0] == 200      # reads are not the writes' bucket
    clock.t += 1
    assert v1.respond("POST", "/api/v1/things", "", {})[0] == 200


def test_requests_without_a_principal_are_limited_per_address_and_all_together():
    clock = Clock()
    v1 = V1(table([]), switches=Box(reads=True).switches(), limits=Limits(clock=clock))
    codes = lambda peer, n: [v1.respond("GET", "/api/v1/meta", "", {}, peer)[0] for _ in range(n)]
    assert codes("203.0.113.5", 120) == [200] * 120 and codes("203.0.113.5", 1) == [429]   # meta: every phone at once
    assert codes("203.0.113.6", 1) == [200]                          # another address
    codes("2001:db8:1:2::1", 120)                                    # an IPv6 line is its /64
    assert codes("2001:db8:1:2:ffff::9", 1) == [429] and codes("2001:db8:1:3::1", 1) == [200]
    bad = lambda n: [v1.respond("GET", "/api/v1/things", "", {}, "203.0.113.8")[0] for _ in range(n)]
    assert bad(15) == [401] * 15 and bad(1) == [429]                 # no principal elsewhere: 15
    # a flood of bad tokens is limited too, and still a 401 until it is
    assert v1.respond("GET", "/api/v1/things", "", {}, "203.0.113.7")[0] == 401
    for i in range(600):                                              # many addresses: the shared bucket (burst 600)
        v1.respond("GET", "/api/v1/meta", "", {}, f"198.51.{i // 250}.{i % 250}")
    assert v1.respond("GET", "/api/v1/meta", "", {}, "198.51.100.250")[0] == 429


def test_the_buckets_are_bounded_in_memory():
    from sizeup.api.v1 import limits
    lim = Limits(clock=Clock())
    for i in range(limits.MAX_KEYS + 500):
        lim.admit(f"dev-{i}", False)
        lim.admit(None, False, f"192.0.2.{i}")
    assert len(lim._devices) <= limits.MAX_KEYS and len(lim._ips) <= limits.MAX_KEYS


def test_one_flooding_address_does_not_429_another_nor_drain_the_shared_bucket():
    lim = Limits(clock=Clock())
    assert [lim.admit(None, False, "203.0.113.5") for _ in range(15)] == [0] * 15
    assert all(lim.admit(None, False, "203.0.113.5") > 0 for _ in range(500))      # the flood is refused at its address
    assert lim.admit(None, False, "203.0.113.6") == 0                               # another address: unaffected
    assert lim._shared["anon"].tokens > 80                              # ... and the shared bucket is intact


def test_device_buckets_survive_a_flood_of_made_up_addresses():
    from sizeup.api.v1 import limits
    lim = Limits(clock=Clock())
    assert [lim.admit("dev-1", False) for _ in range(30)] == [0] * 30              # the device's burst is used up
    for i in range(limits.MAX_KEYS * 2):
        lim.admit(None, False, f"10.{i // 65536}.{i // 256 % 256}.{i % 256}")
    assert lim.admit("dev-1", False) > 0                  # still its own empty bucket, not reset by the eviction


def test_a_flood_of_bad_tokens_does_not_starve_meta():
    v1 = V1(table([]), switches=Box(reads=True).switches(), limits=Limits(clock=Clock()))
    for i in range(300):
        v1.respond("GET", "/api/v1/things", "", {}, f"198.51.100.{i % 250}")    # bad tokens: the shared bucket drains
    assert v1.respond("GET", "/api/v1/things", "", {}, "198.51.100.251")[0] == 429
    assert v1.respond("GET", "/api/v1/meta", "", {}, "192.0.2.77")[0] == 200       # an app's launch still works


def test_v1s_share_of_concurrent_requests_is_capped_and_the_console_is_not_held_up():
    gate, inside = threading.Event(), threading.Semaphore(0)

    def slow(ctx):
        inside.release()
        gate.wait(10)
        return 200, {}
    v1 = V1([Route("GET", "/api/v1/slow", slow, "public", "reads")], switches=Box(reads=True).switches(),
            limits=Limits(2, 4, Clock()))
    out = []
    ts = [threading.Thread(target=lambda: out.append(v1.respond("GET", "/api/v1/slow", "", {}, f"192.0.2.{i}")[0]))
          for i in range(2)]
    for t in ts:
        t.start()
    assert inside.acquire(timeout=5) and inside.acquire(timeout=5)
    status, body, _, headers = v1.respond("GET", "/api/v1/slow", "", {}, "192.0.2.9")      # a third: refused at once
    assert status == 503 and headers["Retry-After"] == "1" and json.loads(body)["error"]["code"] == "busy"
    gate.set()
    for t in ts:
        t.join(5)
    assert out == [200, 200] and v1.respond("GET", "/api/v1/slow", "", {}, "192.0.2.9")[0] == 200


def test_at_most_two_streams_per_device_and_a_cap_on_all():
    lim = Limits(max_streams=3)
    assert lim.open_stream("d1") and lim.open_stream("d1") and not lim.open_stream("d1")
    assert lim.open_stream("d2") and not lim.open_stream("d3") and lim.streams() == 3     # the global cap
    lim.close_stream("d1")
    assert lim.open_stream("d3") and not lim.open_stream("d1")
    for d in ("d1", "d2", "d3", "d3", "d1", "zz"):
        lim.close_stream(d)                                                               # never negative
    assert lim.streams() == 0 and lim.open_stream("d1")


# -- who: fail closed ---------------------------------------------------------------------------------------------

def test_a_device_route_is_a_401_until_there_are_devices():
    seen = []
    v1 = V1(table(seen), switches=Box(reads=True, push=True).switches())
    for method in ("GET", "POST"):
        r = v1.respond(method, "/api/v1/things", "", {"Authorization": "Bearer abc.def.ghi"})
        assert err(r)[:2] == (401, "unauthorized")
    assert seen == []


@pytest.mark.parametrize("who", [None, "", "member@example.org", {"email": "member@example.org"}, ("dev", "m@e.org"),
                                 Principal("", "member@example.org"), Principal("dev-1", ""), Principal("dev-1", "svc"),
                                 object()])
def test_only_a_device_of_a_person_is_a_principal(who):
    """A resolver that yields anything else (nobody, a station, a service, a bare email) is a 401: never a handler."""
    seen = []
    v1 = V1(table(seen), switches=Box(reads=True).switches(), resolver=lambda h: who)
    assert err(v1.respond("GET", "/api/v1/things", "", {}))[:2] == (401, "unauthorized") and seen == []


# -- every route enforces its need (#581): the tables are walked, so a new route cannot skip it ----------------------

ALL_ON = Switches(lambda: True, lambda: {f: True for f in FEATURES})
GUARDED = [r for r in ROUTES if r.need != "public"]


def trapped(seen: list):
    """The real route table with every handler replaced by one that records that it ran."""
    def h(ctx):
        seen.append(ctx.principal)
        return 200, {}
    return [r._replace(handler=h) for r in ROUTES]


def concrete(route) -> str:
    return re.sub(r"\{\w+\}", "1", route.path)


def test_every_route_that_is_not_public_is_a_401_without_a_person_over_http(monkeypatch):
    from sizeup.api.v1 import limits
    from tests.test_api_v1 import serve
    # one address asks every route at once, more than its burst: this is about who is asking, not how often
    monkeypatch.setattr(limits, "ANON_BURST", float(len(GUARDED) + 1))

    class Access:
        def identify(self, headers):
            return Identity(email="member@example.org")          # signed in to Access: still no device
    assert GUARDED
    srv, url = serve(access=Access(), role="hub", mobile=ALL_ON)
    try:
        for r in GUARDED:
            status, _, body = http(url, concrete(r), r.method)
            assert (status, json.loads(body)["error"]["code"]) == (401, "unauthorized"), (r.method, r.path)
    finally:
        srv.shutdown()


@pytest.mark.parametrize("need", ["device", "nobody-knows"])
def test_a_need_that_is_not_public_wants_a_person(need):
    seen = []
    v1 = V1([Route("GET", "/api/v1/x", lambda ctx: seen.append(1) or (200, {}), need, role="read")], switches=ALL_ON)
    assert err(v1.respond("GET", "/api/v1/x", "", {}))[:2] == (401, "unauthorized") and seen == []


def signed_in(tmp_path, routes, email, admin=True):
    """v1 over a CAD with test_roles' people, as `email`: each request from another phone of theirs (the table has more
    writes than one phone may send at once)."""
    cad, n = make_cad(tmp_path), itertools.count(1)
    people(cad, admin=admin)
    return cad, V1(routes, switches=ALL_ON, resolver=lambda h: Principal(f"dev-{next(n)}", email), cad=cad)


def test_every_route_that_is_not_public_refuses_a_deactivated_person(tmp_path):
    seen = []
    _, v1 = signed_in(tmp_path, trapped(seen), DEE)
    for r in GUARDED:
        assert err(v1.respond(r.method, concrete(r), "", {}))[:2] == (403, "user_inactive"), (r.method, r.path)
    assert seen == []


@pytest.mark.parametrize("email", [CASEY, AMY, JORDAN, VAL, DEE, "stranger@example.org"])
def test_a_route_refuses_a_role_below_its_own_as_the_cad_api_does(tmp_path, email):
    levels = ("read", "dispatch", "app", "platform", "")
    seen = []
    routes = [Route("GET", f"/api/v1/x{n}", lambda ctx: seen.append(1) or (200, {}), "device", role=level)
              for n, level in enumerate(levels)]
    cad, v1 = signed_in(tmp_path, routes, email)
    st = cad.settings.standing_readonly(email)
    for n, level in enumerate(levels):
        ran = len(seen)
        status = v1.respond("GET", f"/api/v1/x{n}", "", {})[0]
        ok = st["active"] and rbac.reaches(st["may"], level or "platform")      # no role: platform only
        assert (status, len(seen) - ran) == ((200, 1) if ok else (403, 0)), (email, level)


def test_every_route_in_the_table_asks_no_more_than_its_role_of_a_viewer(tmp_path):
    seen = []
    _, v1 = signed_in(tmp_path, trapped(seen), VAL)
    for r in GUARDED:
        want = 200 if rbac.reaches("viewer", r.role or "platform") else 403
        assert v1.respond(r.method, concrete(r), "", {})[0] == want, (r.method, r.path)


def test_with_no_standing_to_ask_about_a_person_is_refused(tmp_path):
    seen = []
    routes = [Route("GET", "/api/v1/r", lambda ctx: seen.append(1) or (200, {}), "device", role="read")]
    v1 = V1(routes, switches=ALL_ON, resolver=lambda h: DEVICE)                     # no CAD
    assert err(v1.respond("GET", "/api/v1/r", "", {}))[:2] == (403, "forbidden")
    cad = make_cad(tmp_path)                                                        # a CAD, and no email to look up
    v1 = V1(routes, switches=ALL_ON, resolver=lambda h: Principal("dev-1", "x@y"), cad=cad)
    assert err(v1.respond("GET", "/api/v1/r", "", {}))[:2] == (403, "forbidden") and seen == []


@pytest.mark.parametrize("need", ["device", "nobody-knows"])
def test_a_deactivated_person_is_refused_whatever_the_need(tmp_path, need):
    seen = []
    _, v1 = signed_in(tmp_path, [Route("GET", "/api/v1/x", lambda ctx: seen.append(1) or (200, {}), need,
                                       role="read")], DEE)
    assert err(v1.respond("GET", "/api/v1/x", "", {}))[:2] == (403, "user_inactive") and seen == []


def test_a_route_whose_flag_is_off_answers_every_method_as_a_missing_one():
    v1 = V1(table([]), switches=Box(reads=False, push=False).switches())
    for method in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
        off, missing = (v1.respond(method, p, "", {}) for p in ("/api/v1/things", "/api/v1/nothing"))
        assert off == missing and off[0] == 404, method


# -- the other methods: draining, the fence, and the connection afterwards --------------------------------------

def serve_put(monkeypatch, **kw):
    """A server whose v1 is one public PUT route; ran: what its handler saw."""
    from tests.test_api_v1 import serve
    ran = []
    routes = [Route("PUT", "/api/v1/things", lambda ctx: ran.append(1) or (200, {}), "public")]
    monkeypatch.setattr(web_server, "V1", lambda **k: V1(routes, **{**k, "switches": ALL_ON}))
    srv, url = serve(role="hub", **kw)
    return srv, url, ran


def test_another_method_is_refused_while_draining(monkeypatch):
    srv, url, ran = serve_put(monkeypatch)
    try:
        srv.gate.draining.set()
        status, _, body = http(url, "/api/v1/things", "PUT", data=b"{}")
        assert status == 503 and json.loads(body)["error"]["code"] == "updating" and ran == []
    finally:
        srv.shutdown()


def test_another_method_is_refused_as_a_write_by_the_fence(monkeypatch):
    fence = mock.MagicMock()
    fence.ok.return_value = False
    srv, url, ran = serve_put(monkeypatch, fence=fence)
    try:
        status, _, body = http(url, "/api/v1/things", "PUT", data=b"{}")
        assert status == 503 and json.loads(body)["error"]["code"] == "updating" and ran == []
    finally:
        srv.shutdown()


def test_another_method_closes_the_connection(monkeypatch):
    srv, _, ran = serve_put(monkeypatch)
    try:
        with socket.create_connection(("127.0.0.1", srv.httpd.server_address[1]), timeout=10) as s:
            s.sendall(b"PUT /api/v1/things HTTP/1.1\r\nHost: x\r\nContent-Length: 14\r\n\r\nunread body\r\n\r\n")
            got = b""
            try:
                while chunk := s.recv(4096):                 # until the server closes (a time-out here: it did not)
                    got += chunk
            except ConnectionResetError:
                pass
        assert got.startswith(b"HTTP/1.1 200") and got.count(b"HTTP/1.1 ") == 1 and ran == [1]
    finally:
        srv.shutdown()


# -- PUT, PATCH, DELETE, OPTIONS go through the same gate, fence and accounting (#581) -------------------------------

@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE", "OPTIONS"])
def test_other_methods_are_gated_fenced_and_counted(monkeypatch, method):
    from tests.test_api_v1 import serve
    inflight, fail = [], []
    perf = mock.MagicMock()

    def h(ctx):
        inflight.append(srv.gate.inflight)
        if fail:
            raise FencedWrite("not the leader")
        return 200, {}
    routes = [Route(method, "/api/v1/things", h, "public")]
    monkeypatch.setattr(web_server, "V1", lambda **kw: V1(routes, **{**kw, "switches": ALL_ON}))
    srv, url = serve(role="hub", perf=perf)
    try:
        def counted(n):                                      # the accounting is after the answer is sent
            deadline = time.monotonic() + 5
            while perf.request.call_count < n and time.monotonic() < deadline:
                time.sleep(0.01)
        assert http(url, "/api/v1/things", method)[0] == 200 and inflight == [1]     # a drain waits for it
        counted(1)                                           # before the next one's, or the two can swap
        fail.append(True)
        status, headers, body = http(url, "/api/v1/things", method)
        assert status == 503 and json.loads(body)["error"]["code"] == "updating" and headers["Retry-After"] == "2"
        assert srv.gate.wait_idle(5)
        counted(2)
        assert [c.args[:3] for c in perf.request.call_args_list] == [(method, "/api/v1/things", 200),
                                                                     (method, "/api/v1/things", 503)]
    finally:
        srv.shutdown()


def test_the_handler_gets_the_principal_and_never_a_cad():
    seen = []
    v1 = V1(table(seen), switches=Box(reads=True).switches(), resolver=lambda h: DEVICE, cad=Standing())
    assert v1.respond("GET", "/api/v1/things", "", {})[0] == 200 and seen == [DEVICE]
    from sizeup.api.v1.routes import Ctx
    assert not {"cad", "api", "who", "store"} & set(Ctx._fields)         # nothing in a handler's hands reaches the CAD


def test_an_access_cookie_or_header_is_not_a_device(hub_with_v1):
    """A signed-in browser (Access) on a device route is a 401, and the handler never runs."""
    h = hub_with_v1
    for hdr in ({"Cf-Access-Jwt-Assertion": "a.b.c"}, {"Cookie": "CF_Authorization=a.b.c"}, {"X-Test-User": "m@e.org"}):
        status, _, body = http(h.url, "/api/v1/things", headers=hdr)
        assert status == 401 and json.loads(body)["error"]["code"] == "unauthorized"
    assert h.seen == []


def test_v1_does_not_ask_for_access_and_the_console_still_does():
    from sizeup.cloud.access import Identity
    from tests.test_api_v1 import serve

    class Access:
        def identify(self, headers):
            return Identity(email="member@example.org") if headers.get("X-Test-User") else None
    srv, url = serve(access=Access(), role="hub", mobile=Box(reads=True).switches())
    try:
        assert http(url, "/api/v1/meta")[0] == 200                      # no Access person: public meta is served
        assert http(url, "/api/v1/meta", headers={"X-Test-User": "x"})[0] == 200
        assert http(url, "/api/v1/nope")[0] == 404                       # the envelope's, not Access's 401
        assert http(url, "/api/cad/whoami")[0] == 401                   # the console still wants its person
    finally:
        srv.shutdown()



@pytest.mark.parametrize("path", ["/api/cad/whoami", "/api/cad/state", "/api/cad/nope"])
def test_a_device_bearer_is_refused_on_the_console(path, tmp_path):
    from sizeup.cloud.access import Identity
    from tests.test_api_v1 import serve

    class Access:
        def identify(self, headers):
            return Identity(email="member@example.org") if headers.get("X-Test-User") else None
    srv, url = serve(access=Access(), role="hub", cad=None)
    try:
        for hdrs in ({"Authorization": "Bearer dev.abc.def"}, {"Authorization": "bearer x", "X-Test-User": "m@e.org"}):
            status, _, body = http(url, path, headers=hdrs)
            assert status == 401 and b"device token" in body
        status, _, _ = http(url, path, headers={"X-Test-User": "m@e.org"})
        assert status == 404                  # the console's own answer without a bearer (no CAD here)
        post = {"Authorization": "Bearer x", "Content-Type": "application/json"}
        assert http(url, path, "POST", post, b"{}")[0] == 401
    finally:
        srv.shutdown()


def test_a_bearer_is_refused_by_the_console_on_a_real_hub_and_the_stations_still_works(hub_with_v1):
    h = hub_with_v1
    assert http(h.url, "/api/cad/whoami")[0] == 200
    assert http(h.url, "/api/cad/whoami", headers={"Authorization": "Bearer dev.abc.def"})[0] == 401
    status, _, body = http(h.url, "/api/station/status", headers={"Authorization": "Bearer not-a-station-token"})
    assert status in (401, 403) and b"device token" not in body        # the station's own door, its own answer
    status, _, body = http(h.url, "/api/v1/things", headers={"Authorization": "Bearer not-a-station-token"})
    assert status == 401 and json.loads(body)["error"]["code"] == "unauthorized"        # a station bearer on v1: no


def test_the_hub_takes_its_switch_from_the_config_it_started_with_and_a_change_needs_a_restart(tmp_path):
    """[mobile] enabled is read from the config once, at start (docs/cloud.md): a hub started with it off answers 404
    for every v1 path but meta (a POST to meta included), and the same config started with it on is a different hub
    (the POST to meta is then a 405: the route exists). Nothing else turns the switch on."""
    off = HubRun(hub_cfg(tmp_path / "off"))
    try:
        assert off.app.cfg.mobile_enabled is False
        assert http(off.url, "/api/v1/nope")[0] == 404
        assert http(off.url, "/api/v1/meta", "POST", data=b"{}")[0] == 404
        assert json.loads(http(off.url, "/api/v1/meta")[2])["features"] == {f: False for f in FEATURES}
    finally:
        off.close()
    on = HubRun(hub_cfg(tmp_path / "on", mobile_enabled=True))               # the restart, with the config changed
    try:
        status, headers, _ = http(on.url, "/api/v1/meta", "POST", data=b"{}")
        assert status == 405 and headers["Allow"] == "GET"
        assert http(on.url, "/api/v1/meta")[0] == 200
    finally:
        on.close()


# -- config -----------------------------------------------------------------------------------------------------

def conf(tmp_path, text: str):
    p = tmp_path / "c.toml"
    p.write_text(text)
    return load(p)


def test_mobile_is_off_without_a_section_and_the_shipped_configs_say_off():
    assert load(ROOT / "config.example.toml").mobile_enabled is False
    hub = load(ROOT / "deploy" / "hub" / "config.hub.toml")
    assert hub.mobile_enabled is False and (hub.mobile_max_requests, hub.mobile_max_streams) == (8, 128)
    assert "[mobile]" not in (ROOT / "deploy" / "station" / "config.station.toml").read_text()


@pytest.mark.parametrize("requests, streams", [(4, 0), (1, 128), (64, 64), (8, 16)])
def test_mobile_section_enables_and_accepts_the_bounds(tmp_path, requests, streams):
    c = conf(tmp_path, f'[cloud]\nrole = "hub"\n[mobile]\nenabled = true\nmax_requests = {requests}\n'
                       f'max_streams = {streams}\n')
    assert (c.mobile_enabled, c.mobile_max_requests, c.mobile_max_streams) == (True, requests, streams)


def test_mobile_defaults_and_no_section(tmp_path):
    assert conf(tmp_path, "[mobile]\n").mobile_enabled is False
    assert conf(tmp_path, "").mobile_enabled is False


@pytest.mark.parametrize("body", ["enabled = 1", 'enabled = "true"', "max_requests = 0", "max_requests = 65",
                                  "max_requests = 2.5", "max_requests = true", "max_streams = -1", "max_streams = 129",
                                  "enabeld = true", "token = 'x'"])
def test_mobile_bad_values_and_unknown_keys_are_refused(tmp_path, body):
    with pytest.raises(ConfigError, match="mobile"):
        conf(tmp_path, f"[mobile]\n{body}\n")


def test_mobile_is_never_a_station_key(tmp_path):
    with pytest.raises(ConfigError, match="hub's section"):
        conf(tmp_path, '[cloud]\nrole = "station"\nhub_url = "https://hub.example.org"\ntoken = "' + "t" * 32 +
             '"\n[mobile]\nenabled = true\n')


def test_the_configs_document_the_switch():
    for f in ("config.example.toml", "deploy/hub/config.hub.toml"):
        text = (ROOT / f).read_text()
        assert "[mobile]" in text and "enabled = false" in text, f


def test_a_flood_from_one_address_is_a_429_through_the_servers_address_wiring(hub_with_v1):
    h = hub_with_v1
    for v in h.v1s:                    # the limiter refills on the real clock: a slow machine would earn a 16th request
        now = v.limits.clock()
        v.limits.clock = lambda now=now: now
    codes = [http(h.url, "/api/v1/meta", headers={"Cf-Connecting-Ip": "203.0.113.5"})[0] for _ in range(125)]
    assert codes == [200] * 120 + [429] * 5                      # burst 120 from one address, as Cloudflare names it
    status, headers, body = http(h.url, "/api/v1/meta", headers={"Cf-Connecting-Ip": "203.0.113.5"})
    assert status == 429 and headers["Retry-After"] == "1" and json.loads(body)["error"]["code"] == "rate_limited"
    assert http(h.url, "/api/v1/meta", headers={"Cf-Connecting-Ip": "203.0.113.6"})[0] == 200     # another address
    assert http(h.url, "/healthz", headers={"Cf-Connecting-Ip": "203.0.113.5"})[0] == 200         # the console: never


def test_the_server_hands_its_resolver_to_v1_so_the_sign_in_work_needs_no_server_edit(monkeypatch, tmp_path):
    from tests.test_api_v1 import serve
    seen = []

    def resolver(headers):
        seen.append(headers.get("Authorization"))
        return DEVICE if headers.get("Authorization") == "Bearer fake-device-token" else None
    on = Switches(lambda: True, lambda: {"reads": True})
    from sizeup.api.v1 import handler
    monkeypatch.setattr(handler, "ROUTES", table([]))
    srv, url = serve(role="hub", mobile=on, mobile_resolver=resolver, cad=SimpleNamespace(cad=make_cad(tmp_path)))
    try:
        assert http(url, "/api/v1/things")[0] == 401
        assert http(url, "/api/v1/things", headers={"Authorization": "Bearer fake-device-token"})[0] == 200
        assert seen == [None, "Bearer fake-device-token"]
    finally:
        srv.shutdown()


# -- a short wait for a request slot (every phone reads at once after a change) ------------------------------------

def waiter(lim: Limits, got: list) -> threading.Thread:
    t = threading.Thread(target=lambda: got.append(lim.enter()))
    t.start()
    return t


def until(cond) -> None:
    end = time.monotonic() + 5
    while not cond():
        assert time.monotonic() < end
        time.sleep(0.005)


def test_a_request_over_the_cap_waits_for_a_slot_and_gets_the_one_that_frees(monkeypatch):
    monkeypatch.setattr(limits_mod, "WAIT_S", 5.0)
    lim, got = Limits(max_requests=1), []
    assert lim.enter()
    t = waiter(lim, got)
    until(lambda: lim.waiting() == 1)
    lim.leave()
    t.join(2)
    assert got == [True] and lim.waiting() == 0
    lim.leave()
    assert lim.enter()                                                          # nothing leaked


def test_the_wait_ends_in_a_refusal_and_only_so_many_wait(monkeypatch):
    monkeypatch.setattr(limits_mod, "MAX_WAITING", 2)
    monkeypatch.setattr(limits_mod, "WAIT_S", 0.4)
    lim, got = Limits(max_requests=1), []
    assert lim.enter()
    t0 = time.monotonic()
    ts = [waiter(lim, got) for _ in range(2)]
    until(lambda: lim.waiting() == 2)
    t1 = time.monotonic()
    assert not lim.enter() and time.monotonic() - t1 < 0.2                      # a third waiter: refused at once
    assert not lim.enter(wait=False)
    for t in ts:
        t.join(2)
    assert got == [False, False] and time.monotonic() - t0 >= 0.4 and lim.waiting() == 0
    lim.leave()
    assert lim.enter()


def test_only_a_signed_in_request_waits(monkeypatch):
    asked = []
    lim = Limits(clock=Clock())
    monkeypatch.setattr(lim, "enter", lambda wait=True: asked.append(wait) or False)
    v1 = V1(table([]), switches=Box(reads=True).switches(), limits=lim,
            resolver=lambda h: Principal("d1", "who@example.org"))
    assert v1.respond("GET", "/api/v1/things", "", {})[0] == 503
    assert v1.respond("GET", "/api/v1/meta", "", {})[0] == 503
    assert asked == [True, False]


def test_an_alerts_burst_waits_for_a_slot_and_none_is_turned_away():
    """A hundred phones, five reads each, in one instant (tools/mobile_burst.py): all wait their turn."""
    limits = Limits()
    got, start = [], threading.Barrier(500)

    def read():
        start.wait()
        ok = limits.enter()
        if ok:
            time.sleep(0.005)
            limits.leave()
        got.append(ok)

    threads = [threading.Thread(target=read) for _ in range(500)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert got.count(True) == 500


def test_a_port_queue_the_kernel_would_cut_is_said_at_start(tmp_path):
    f = tmp_path / "somaxconn"
    f.write_text("128\n")
    assert "128" in web_server.backlog_note(str(f)) and str(web_server.LISTEN_BACKLOG) in web_server.backlog_note(str(f))
    for enough in ("512\n", "4096\n", "not a number"):
        f.write_text(enough)
        assert web_server.backlog_note(str(f)) == ""
    assert web_server.backlog_note(str(tmp_path / "absent")) == ""
