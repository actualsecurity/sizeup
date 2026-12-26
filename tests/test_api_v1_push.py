"""/api/v1/me/push* (#563) over HTTP: a signed-in device acts only for itself, the flag gates it, bodies are bounded,
and the token and SNS endpoint are never answered back. The request-body hook is #656's."""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from sizeup.api.v1.principal import Principal
from sizeup.api.v1.reads import Reads
from sizeup.api.v1.routes import ROUTES
from sizeup.api.v1.switches import Switches
from sizeup.push import service, sns
from sizeup.push.store import Store
from tests.test_api_v1 import conforms, serve
from tests.test_cad import make_cad
from tests.test_push import ARN, TOKEN, FakeSns, SignIn

ME = Principal("dev-0001", "member@example.org")
BOSS = Principal("dev-0002", "chief@example.org")
PEOPLE = {ME.email: {"active": True, "may": "viewer"}, BOSS.email: {"active": True, "may": "app_admin"}}
GOOD = {"token": TOKEN, "environment": "production", "notifications": "authorized", "critical": "authorized"}
PATH = "/api/v1/me/push"


@pytest.fixture
def rig(tmp_path, monkeypatch):
    flags = {"push": True}
    fake = FakeSns()
    svc = service.PushService(Store(tmp_path / "hub.sqlite"), sns.Apps(apns=ARN), None, PEOPLE.get, signin=SignIn(),
                              sns=fake, active=lambda: flags["push"], log=lambda m: None, submit=lambda fn: fn())
    service.install(svc)
    who = lambda h: {"Bearer me": ME, "Bearer boss": BOSS}.get(h.get("Authorization"))      # noqa: E731
    cad = SimpleNamespace(cad=make_cad(tmp_path))                  # (the handler asks each person's role)
    monkeypatch.setattr(Reads, "standing", lambda self, p: PEOPLE.get(p.email))
    srv, url = serve(role="hub", mobile=Switches(lambda: True, lambda: flags), mobile_resolver=who, cad=cad)
    yield type("Rig", (), {"url": url, "flags": flags, "db": tmp_path / "hub.sqlite", "svc": svc})
    srv.shutdown()
    service.install(None)


def call(rig, method="PUT", path=PATH, body=None, token="me", raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(rig.url + path, method=method, data=data,
                                 headers={"Authorization": f"Bearer {token}"} if token else {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_every_push_route_needs_a_device_and_the_flag():
    mine = [r for r in ROUTES if r.path.startswith("/api/v1/me/push")]
    assert len(mine) == 5 and all((r.need, r.flag) == ("device", "push") for r in mine)


def test_register_choose_and_remove_without_ever_answering_the_token(rig):
    status, body = call(rig, body=GOOD)
    assert status == 200, body
    conforms(status, body, "PUT", PATH)
    assert TOKEN not in body.decode() and "arn:" not in body.decode() and json.loads(body)["registered"] is True
    choices = {**service.DEFAULT_CHOICES, "prealert": "off"}
    status, body = call(rig, path=PATH + "-choices", body=choices)
    assert status == 200 and json.loads(body)["choices"] == choices
    conforms(*call(rig, "GET"), "GET", PATH)
    status, body = call(rig, "DELETE")
    assert status == 200 and json.loads(body)["registered"] is False


def test_refusals_happen_before_anything_is_written(rig):
    assert call(rig, body=GOOD, token="")[0] == 401
    for bad in ({**GOOD, "environment": "staging"}, {**GOOD, "token": "short"}, {**GOOD, "extra": 1},
                {k: v for k, v in GOOD.items() if k != "critical"}):
        assert call(rig, body=bad)[0] == 400, bad
    assert call(rig, raw=b"{not json")[0] == 400
    assert call(rig, raw=b" " * 5000)[0] == 413
    assert call(rig, path=PATH + "-choices", body={**service.DEFAULT_CHOICES, "radio": "critical"})[0] == 400
    rig.flags["push"] = False
    assert call(rig, body=GOOD)[0] == 404
    assert not rig.db.exists()


def test_only_an_app_admin_sends_a_test_and_only_to_their_own_phone(rig):
    call(rig, body=GOOD)
    call(rig, body={**GOOD, "token": "cd" * 32}, token="boss")
    assert call(rig, path=PATH + "-tests/key-000001", body={"level": "critical"})[0] == 403
    status, body = call(rig, path=PATH + "-tests/key-000001", body={"level": "critical"}, token="boss")
    assert status == 200, body
    conforms(status, body, "PUT", PATH + "-tests/{key}")
    assert [r["device_id"] for r in rig.svc.store.q("SELECT device_id FROM push_outbox")] == [BOSS.device]


@pytest.mark.parametrize("request_text, status", [
    ("PUT /api/v1/me/push HTTP/1.1\r\nAuthorization: Bearer me\r\n\r\n", b"400"),
    ("PUT /api/v1/me/push HTTP/1.1\r\nAuthorization: Bearer me\r\nContent-Length: 99999\r\n\r\n", b"413"),
    ("DELETE /api/v1/me/push HTTP/1.1\r\nAuthorization: Bearer me\r\nContent-Length: 4\r\n\r\nabcd", b"200"),
])
def test_a_body_that_is_missing_or_not_read_never_stays_on_the_connection(rig, request_text, status):
    u = urlsplit(rig.url)
    with socket.create_connection((u.hostname, u.port), timeout=10) as s:
        s.sendall(request_text.replace("\r\n", "\r\nHost: x\r\n", 1).encode())
        got = b""
        while chunk := s.recv(4096):                # the server closes: nothing is left to be read as a next request
            got += chunk
    assert got.split()[1] == status
    assert got.count(b"HTTP/1.1 ") == 1
