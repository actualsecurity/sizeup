"""Alerts and the app's real sign-in, over a real hub and its own wiring (sizeup/app.py make_server): a phone enrolls,
registers over HTTP, is sent a call by a fake SNS, and is sent nothing once its sign-in ends, however it ends. Invented
people and addresses."""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import socket
import threading
import time
import urllib.parse

import pytest

from sizeup import app as app_mod
from sizeup.api.v1.tokens import ENV
from sizeup.config import ConfigError, _mobile
from sizeup.push import service
from tests.test_api_v1_auth import CASEY, CLIENT, LINK, RIVA, SAME_ORIGIN, SECRET, FakeAccess, fields, http
from tests.test_cloud import hub_cfg
from tests.test_push import ARN, TOKEN, FakeSns


class Hub:
    def __init__(self, tmp_path, monkeypatch):
        monkeypatch.setenv(ENV, f"k1:{SECRET}")
        monkeypatch.setenv("SIZEUP_SNS_APNS_ARN", ARN)
        monkeypatch.setattr(app_mod, "access_verifier", lambda cfg: FakeAccess())
        monkeypatch.setattr(service, "_service", None)
        cfg = hub_cfg(tmp_path, mobile_enabled=True, mobile_features=("auth", "push"), mobile_critical_alerts=True,
                      mobile_clients=((CLIENT, "ios", (LINK,)),))
        self.app = app_mod.make_app(cfg).start()
        self.server = app_mod.make_server(self.app)
        self.push = service.installed()
        self.sns = self.push.sns = FakeSns()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.httpd.server_address[1]}"
        for name, email, role in (("Riva Stone", RIVA, "admin"), ("Casey Rivera", CASEY, "dispatcher")):
            self.app.cad.settings.post("users", {"action": "add", "name": name, "email": email, "role": role})

    def stop(self):
        self.server.shutdown()
        self.push.close()
        self.app.stop()

    def sign_in(self, email=CASEY) -> dict:
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        q = urllib.parse.urlencode({"response_type": "code", "client_id": CLIENT, "redirect_uri": LINK, "state": "s",
                                    "code_challenge": challenge, "code_challenge_method": "S256", "device_name": "p"})
        s, _, page = http(self.url, f"/auth/v1/authorize?{q}", "GET", {"X-Test-User": email})
        assert s == 200, page
        s, headers, raw = http(self.url, "/auth/v1/authorize", "POST", {"X-Test-User": email, **SAME_ORIGIN},
                               urllib.parse.urlencode(fields(page)).encode())
        assert s == 302, raw
        code = urllib.parse.parse_qs(urllib.parse.urlsplit(headers["Location"]).query)["code"][0]
        s, _, raw = http(self.url, "/auth/v1/token", "POST", {}, urllib.parse.urlencode(
            {"grant_type": "authorization_code", "code": code, "code_verifier": verifier, "client_id": CLIENT,
             "redirect_uri": LINK, "app_version": "1.2.0"}).encode())
        assert s == 200, raw
        return json.loads(raw)

    def api(self, method, path, tok, body=None):
        s, _, raw = http(self.url, path, method, {"Authorization": f"Bearer {tok['access_token']}"},
                         None if body is None else json.dumps(body).encode())
        return s, json.loads(raw)

    def register(self, tok):
        return self.api("PUT", "/api/v1/me/push", tok, {"token": TOKEN, "environment": "production",
                                                        "notifications": "authorized", "critical": "authorized"})

    def ring(self, address="12 Example St"):
        """A call, one look, and every send ended."""
        self.app.cad.store.create_incident(address=address, type="STRU", emergency=True, source="manual", lat=None)
        self.push.tick()
        end = time.monotonic() + 10
        while time.monotonic() < end and (self.push._busy or self.push.store.q(
                "SELECT 1 FROM push_outbox WHERE state IN ('queued', 'sending')")):
            time.sleep(0.02)
        return len(self.sns.sent)


@pytest.fixture
def hub(tmp_path, monkeypatch):
    h = Hub(tmp_path, monkeypatch)
    yield h
    h.stop()


def sign_out(hub, tok):
    s, _, _ = http(hub.url, "/auth/v1/revoke", "POST", {}, urllib.parse.urlencode({"token": tok["refresh_token"]}).encode())
    assert s == 200


def admin_revokes(hub, tok):
    svc = hub.app.cad.devices
    assert svc.revoke_device(svc.list_devices(CASEY)[0]["id"], RIVA)


def deactivated(hub, tok):
    who = hub.app.cad.settings.known_person(CASEY)
    hub.app.cad.settings.post("users", {"action": "deactivate", "id": who["id"]})


def session_runs_out(hub, tok):
    with hub.app.mdb._lock:                  # no hook fires for this: it is asked at each send
        hub.app.mdb.db.execute("UPDATE mobile_refresh SET idle_until = ?", (time.time() - 1,))


@pytest.mark.parametrize("ends", [sign_out, admin_revokes, deactivated, session_runs_out])
def test_enroll_register_get_an_alert_then_the_sign_in_ends_and_get_nothing(hub, ends):
    tok = hub.sign_in()
    s, state = hub.register(tok)                      # a PUT with a body, read by the sign-in's body reader
    assert s == 200 and state["registered"], state
    device = hub.app.cad.devices.list_devices(CASEY)[0]["id"]
    assert service.working_registration(device)
    assert hub.ring() == 1
    endpoint, payload, _ = hub.sns.sent[0]
    assert endpoint.endswith(device) and payload["aps"]["interruption-level"] == "critical"
    ends(hub, tok)
    assert hub.ring("14 Example St") == 1


def test_a_body_that_is_no_registration_is_refused(hub):
    tok = hub.sign_in()
    s, out = hub.api("PUT", "/api/v1/me/push", tok, {"token": "x"})
    assert s == 400 and out["error"]["code"] == "bad_request"
    s, out = hub.api("PUT", "/api/v1/me/push", tok)
    assert s == 400, out
    s, out = hub.api("PUT", "/api/v1/me/push", tok, {"token": "a" * 5000})
    assert s == 413, out
    assert hub.api("GET", "/api/v1/me/push", tok)[1]["registered"] is False
    assert hub.register(tok)[0] == 200
    s, out = hub.api("DELETE", "/api/v1/me/push", tok)
    assert s == 200 and out["registered"] is False and hub.ring() == 0


def test_a_sign_in_ended_while_the_body_was_arriving_registers_nothing(hub):
    tok = hub.sign_in()
    body = json.dumps({"token": TOKEN, "environment": "production", "notifications": "authorized",
                       "critical": "authorized"}).encode()
    u = urllib.parse.urlsplit(hub.url)
    with socket.create_connection((u.hostname, u.port), timeout=10) as s:
        s.sendall((f"PUT /api/v1/me/push HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {tok['access_token']}\r\n"
                   f"Content-Length: {len(body)}\r\n\r\n").encode() + body[:5])
        time.sleep(0.5)                                # the request is admitted and its body being read
        sign_out(hub, tok)
        s.sendall(body[5:])
        got = b""
        while chunk := s.recv(4096):
            got += chunk
    assert got.split()[1] == b"401", got
    assert hub.push.store.q("SELECT 1 FROM push_phones") == []


def test_a_put_has_the_cap_on_bodies_being_read(hub, monkeypatch):
    tok = hub.sign_in()
    monkeypatch.setattr("sizeup.api.v1.limits.DEVICE_BODIES", 0)
    s, out = hub.register(tok)
    assert s == 429 and out["error"]["code"] == "rate_limited", out


def test_a_registration_stops_working(hub):
    tok = hub.sign_in()
    hub.register(tok)
    device = hub.app.cad.devices.list_devices(CASEY)[0]["id"]
    run = hub.push.store.run
    for change in ("disabled = 1", "notifications = 'denied'", "refused = updated + 1", "updated = 1"):
        before = hub.push.store.one("SELECT * FROM push_phones")
        run(f"UPDATE push_phones SET {change}")
        assert service.working_registration(device) is False, change
        run("UPDATE push_phones SET disabled = ?, notifications = ?, refused = ?, updated = ?, accepted = ?",
            (before["disabled"], before["notifications"], before["refused"], before["updated"], before["accepted"]))
        assert service.working_registration(device)
    run("UPDATE push_phones SET updated = 1, accepted = ?", (time.time(),))       # a send SNS took counts too
    assert service.working_registration(device)
    assert service.working_registration("dv0000000000000000") is False


def test_working_alerts_keep_an_idle_sign_in_and_the_hub_is_told_by_push(hub):
    tok = hub.sign_in()
    hub.register(tok)
    svc = hub.app.cad.devices
    device = svc.list_devices(CASEY)[0]["id"]
    assert svc.has_alerts(device) is True
    with hub.app.mdb._lock:                             # close to going idle
        hub.app.mdb.db.execute("UPDATE mobile_refresh SET idle_until = ?", (time.time() + 3600,))
    svc.tidy()
    assert svc.db.session_until(device) > time.time() + 6 * 86400
    hub.api("DELETE", "/api/v1/me/push", tok)
    assert svc.has_alerts(device) is False


def test_push_without_auth_does_not_start():
    with pytest.raises(ConfigError, match="push needs auth"):
        _mobile({"mobile": {"enabled": True, "features": ["push"]}}, "hub")
    assert _mobile({"mobile": {"enabled": True, "features": ["auth", "push"]}}, "hub")["mobile_features"] == ("auth", "push")
