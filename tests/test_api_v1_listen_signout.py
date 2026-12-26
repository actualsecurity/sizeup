"""A live listen (#564) ends within seconds of a real sign-out, a real revocation or a deactivation: the app's own
sign-in and the server, over a socket, nothing stubbed between them. Invented people."""
from __future__ import annotations

import json
import socket
import time
import urllib.parse

import pytest

from sizeup.cad.api import CadApi
from sizeup.cloud.hub import HubApp
from tests.test_api_v1 import serve
from tests.test_api_v1_audio import add
from tests.test_api_v1_auth import CASEY, Rig, http
from tests.test_cloud import hub_cfg
from tests.test_settings import post


def listen(port: int, token: str) -> tuple[socket.socket, bytearray]:
    s = socket.create_connection(("127.0.0.1", port), timeout=15)
    s.sendall(f"GET /api/v1/listen?channel=fm:Example%20Fire HTTP/1.1\r\nHost: x\r\n"
              f"Authorization: Bearer {token}\r\n\r\n".encode())
    got = bytearray()
    until(s, got, b'"type":"listen"')
    return s, got


def until(s: socket.socket, got: bytearray, what: bytes) -> None:
    while what not in got:
        piece = s.recv(65536)
        assert piece, bytes(got[:600])
        got += piece


@pytest.mark.parametrize("how", ["sign_out", "revoke", "deactivate"])
def test_a_listen_ends_within_seconds(tmp_path, monkeypatch, how):
    app = HubApp(hub_cfg(tmp_path), log=lambda m: None)
    cad, relay = app.cad, app.hub.relay
    add(cad, "fm:Example Fire", "old-clip")
    added = post(cad, "users", action="add", name="Casey Rivera", email=CASEY, role="viewer")
    monkeypatch.setattr(relay, "station_live", lambda: True)
    monkeypatch.setattr(relay.want, "known", None)
    rig = Rig()
    rig.flags.update(media=True, listen=True)
    token = rig.sign_in(CASEY)
    srv, url = serve(role="hub", cad=CadApi(cad), live=relay, mobile_auth=rig.svc, mobile=rig.switches)
    s = None
    try:
        s, got = listen(srv.httpd.server_address[1], token["access_token"])
        assert relay.want._phones
        began = time.monotonic()
        if how == "sign_out":
            form = urllib.parse.urlencode({"token": token["refresh_token"]}).encode()
            assert http(url, "/auth/v1/revoke", "POST", {"Content-Type": "application/x-www-form-urlencoded"}, form)[0] == 200
        elif how == "revoke":
            assert rig.svc.revoke_device(token["device_id"], "an admin")
        else:
            rig.dir.set(CASEY, active=0)
            post(cad, "users", action="deactivate", id=added["id"])
        until(s, got, b'"type":"close"')
        assert time.monotonic() - began < 6
        closed = [json.loads(x) for x in got.split(b"\r\n\r\n", 1)[1].split(b"\n") if b'"close"' in x]
        assert closed == [{"type": "close", "reason": "revoked"}]
        deadline = time.monotonic() + 5
        while relay.want._phones and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not relay.want._phones                           # and the station is asked for nothing more
    finally:
        if s is not None:
            s.close()
        srv.shutdown()
