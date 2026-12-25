"""Recordings behind the real sign-in (#564, #558): the hub as app.make_server builds it from its config; a phone
enrolls, plays a clip, and is refused once revoked or deactivated; no token gets nothing. Cloudflare Access is the
tests' stand-in. Everything is invented."""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import socket
import threading
import urllib.parse

import pytest

from sizeup import app as app_mod
from sizeup.api.v1 import audio
from sizeup.api.v1.tokens import ENV
from sizeup.config import ConfigError
from tests.test_api_v1_audio import WAV, add, wav
from tests.test_api_v1_auth import CASEY, CLIENT, LINK, RIVA, SECRET, FakeAccess, fields, http
from tests.test_cloud import hub_cfg
from tests.test_settings import post


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setattr(audio, "RECHECK_S", 0.0)
    monkeypatch.setenv(ENV, f"k1:{SECRET}")
    monkeypatch.setattr(app_mod, "access_verifier", lambda cfg: FakeAccess())
    cfg = hub_cfg(tmp_path, mobile_enabled=True, mobile_features=("auth", "media"), host="127.0.0.1", port=0,
                  mobile_clients=((CLIENT, "ios", (LINK,)),))
    app = app_mod.make_app(cfg).start()
    srv = app_mod.make_server(app)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    for name, email, role in (("Riva", RIVA, "platform_admin"), ("Casey", CASEY, "viewer")):
        post(app.cad, "users", action="add", name=name, email=email, role=role)
    app.audio.put("signin-clip", WAV, channel="Example Fire", at=app.cad.clock())
    add(app.cad, "fm:Example Fire", "signin-clip")
    yield app, f"http://127.0.0.1:{srv.httpd.server_address[1]}"
    srv.shutdown()
    app.stop()


def enroll(url: str, who: str = CASEY) -> dict:
    """The app's whole sign-in over HTTP: authorize, the person's press, the code for tokens."""
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    q = urllib.parse.urlencode({"response_type": "code", "client_id": CLIENT, "redirect_uri": LINK,
                                "code_challenge": challenge, "code_challenge_method": "S256", "state": "s1",
                                "device_name": "Example phone"})
    status, _, page = http(url, "/auth/v1/authorize?" + q, headers={"X-Test-User": who})
    assert status == 200, page
    press = {"X-Test-User": who, "Origin": url, "Content-Type": "application/x-www-form-urlencoded"}
    status, headers, page = http(url, "/auth/v1/authorize", "POST", press, urllib.parse.urlencode(fields(page)).encode())
    assert status == 302, page
    code = urllib.parse.parse_qs(urllib.parse.urlsplit(headers["Location"]).query)["code"][0]
    status, _, body = http(url, "/auth/v1/token", "POST", {"Content-Type": "application/x-www-form-urlencoded"},
                           urllib.parse.urlencode({"grant_type": "authorization_code", "code": code,
                                                   "code_verifier": verifier, "client_id": CLIENT,
                                                   "redirect_uri": LINK, "app_version": "1.2.0"}).encode())
    assert status == 200, body
    return json.loads(body)


PATHS = ("/api/v1/clips/signin-clip/audio", "/api/v1/clips/signin-clip/audio?format=mulaw", "/api/v1/channels",
         "/api/v1/channels/fm:Example%20Fire/recordings")


def ask(url, path, token=None, **headers):
    status, _, body = http(url, path, headers={**({"Authorization": f"Bearer {token}"} if token else {}), **headers})
    return status, body


def refused(url, token, code, status=401, **headers):
    for path in PATHS:
        got, body = ask(url, path, token, **headers)
        assert got == status and json.loads(body)["error"]["code"] == code, (path, got, body[:80])
        assert b"RIFF" not in body and b"Example" not in body


def test_enroll_play_then_revoke_and_deactivate_each_refuse(hub):
    app, url = hub
    first, second = enroll(url), enroll(url)
    for tok in (first, second):
        assert ask(url, PATHS[0], tok["access_token"]) == (200, WAV)
        assert [ask(url, p, tok["access_token"])[0] for p in PATHS] == [200] * len(PATHS)

    status, _, _ = http(url, "/auth/v1/revoke", "POST", {"Content-Type": "application/x-www-form-urlencoded"},
                        urllib.parse.urlencode({"token": first["refresh_token"]}).encode())
    assert status == 200
    refused(url, first["access_token"], "device_revoked")
    assert ask(url, PATHS[0], second["access_token"]) == (200, WAV)             # that phone only

    casey = app.cad.store.one("SELECT id FROM operators WHERE email = ?", (CASEY,))["id"]
    post(app.cad, "users", action="deactivate", id=casey)
    for path in PATHS:
        got, body = ask(url, path, second["access_token"])
        assert got == 401 and json.loads(body)["error"]["code"] in ("user_inactive", "device_revoked"), (got, body)
        assert b"RIFF" not in body


def test_without_a_token_nothing_is_played_or_listed(hub):
    _, url = hub
    refused(url, None, "unauthorized")
    refused(url, None, "unauthorized", **{"X-Test-User": CASEY})            # the console's sign-in is not the app's
    refused(url, "made-up-token", "unauthorized")


@pytest.mark.parametrize("end", ["signed out", "deactivated", "record off"])
def test_a_download_running_is_cut_part_way(hub, end):
    app, url = hub
    big = wav(4_000_000)                                     # 8 MB: far more than the sockets buffer
    app.audio.put("big-clip", big, channel="Example Fire", at=app.cad.clock())
    add(app.cad, "fm:Example Fire", "big-clip")
    token = enroll(url)["access_token"]
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    s.settimeout(20)
    s.connect(("127.0.0.1", int(url.rsplit(":", 1)[1])))
    try:
        s.sendall(f"GET /api/v1/clips/big-clip/audio HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {token}\r\n\r\n".encode())
        got = s.recv(1000)
        assert got.startswith(b"HTTP/1.1 200")
        if end == "signed out":
            assert http(url, "/auth/v1/revoke", "POST", {"Content-Type": "application/x-www-form-urlencoded"},
                        urllib.parse.urlencode({"token": token}).encode())[0] == 200
        elif end == "deactivated":
            casey = app.cad.store.one("SELECT id FROM operators WHERE email = ?", (CASEY,))["id"]
            post(app.cad, "users", action="deactivate", id=casey)
        else:
            app.channel_pref = lambda key: {"record": False}
        n = len(got)
        while (piece := s.recv(65536)):
            n += len(piece)
    finally:
        s.close()
    assert n < len(big), end


def test_media_without_the_sign_in_refuses_to_start(tmp_path):
    from tests.test_api_v1_auth import conf
    with pytest.raises(ConfigError, match="media.*auth"):
        conf(tmp_path, '[mobile]\nenabled = true\nfeatures = ["media"]\n')
    assert conf(tmp_path, '[mobile]\nenabled = true\nfeatures = ["auth", "media"]\n').mobile_features == ("auth", "media")
