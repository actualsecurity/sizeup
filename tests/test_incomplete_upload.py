"""A request body shorter than its Content-Length (the client went away, a proxy cut it) is a 408 the station sends
again unchanged, never a 400 bad_json it would take for a refusal for good (sizeup/web/server.py _read,
sizeup/cloud/station.py _rejected); a refused batch says its seq range in the log. Invented data only."""
from __future__ import annotations

import json
import socket
import time

import pytest

from sizeup.cloud.client import REJECTED
from tests.test_cloud import TOKEN, HubRun, hub_cfg


@pytest.fixture
def hub(tmp_path):
    h = HubRun(hub_cfg(tmp_path))
    yield h
    h.close()


def _raw_post(hub, body: bytes, claim: int, close: bool = True, wait: float = 10.0, path="/api/station/events"):
    """POST claiming `claim` bytes but sending `body`; (status, answer). close: the client goes away (half-closes);
    else it stays connected and silent."""
    host, port = hub.url.removeprefix("http://").split(":")
    s = socket.create_connection((host, int(port)), timeout=wait)
    try:
        s.sendall((f"POST {path} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {TOKEN}\r\n"
                   f"Content-Type: application/json\r\nContent-Length: {claim}\r\n\r\n").encode() + body)
        if close:
            s.shutdown(socket.SHUT_WR)
        data = b""
        while b"\r\n\r\n" not in data or not data.endswith(b"}"):
            chunk = s.recv(65536)
            if not chunk:
                break
            data += chunk
        head, _, rest = data.partition(b"\r\n\r\n")
        return int(head.split()[1]), json.loads(rest or b"{}")
    finally:
        s.close()


BATCH = json.dumps({"epoch": "e1", "events": [{"seq": 4, "at": 1.0, "type": "x", "data": {}},
                                              {"seq": 5, "at": 1.0, "type": "x", "data": {}}]}).encode()


def test_408_is_retried_as_is_by_the_station():
    assert 408 not in REJECTED


def test_half_a_body_then_the_client_goes_away_is_408_not_400(hub, capsys):
    code, doc = _raw_post(hub, BATCH[: len(BATCH) // 2], len(BATCH))
    assert (code, doc) == (408, {"error": "incomplete_body"})
    out = capsys.readouterr().out
    assert f"incomplete upload: /api/station/events got {len(BATCH) // 2} of {len(BATCH)} bytes" in out
    assert "epoch" not in out


def test_a_stalled_body_is_408(hub, monkeypatch, capsys):
    import sizeup.web.server as server
    monkeypatch.setattr(server, "BODY_READ_S", 0.5)
    t0 = time.monotonic()
    code, doc = _raw_post(hub, BATCH[:10], len(BATCH), close=False)
    assert (code, doc) == (408, {"error": "incomplete_body"})
    assert time.monotonic() - t0 < 8
    assert f"got 10 of {len(BATCH)} bytes" in capsys.readouterr().out


@pytest.mark.parametrize("path", ["/api/station/state", "/api/station/logs", "/api/station/metrics"])
def test_every_station_route_answers_408(hub, path):
    assert _raw_post(hub, b'{"a":', 100, path=path)[0] == 408


def test_a_full_but_bad_json_body_is_still_400_bad_json(hub, capsys):
    bad = b'{"epoch": "e1", "events": [tru'
    code, doc = _raw_post(hub, bad, len(bad))
    assert code == 400 and doc["reason"] == "bad_json"
    assert f"400 bad_json ({len(bad)} bytes)" in capsys.readouterr().out


def test_a_refused_batch_says_its_byte_count_when_it_is_not_a_batch(hub, capsys):
    body = json.dumps({"epoch": "e1", "events": "no"}).encode()
    assert _raw_post(hub, body, len(body))[1]["reason"] == "bad_batch"
    assert f"400 bad_batch ({len(body)} bytes)" in capsys.readouterr().out


def _response(s) -> tuple[int, bytes]:
    """One whole response off a kept-alive socket (its head and body can arrive in separate segments)."""
    data = b""
    while b"\r\n\r\n" not in data:
        data += s.recv(65536)
    head, _, rest = data.partition(b"\r\n\r\n")
    n = int(next((l.split(b":")[1] for l in head.split(b"\r\n") if l.lower().startswith(b"content-length")), b"0"))
    while len(rest) < n:
        rest += s.recv(65536)
    return int(head.split()[1]), rest


def _conn(hub):
    host, port = hub.url.removeprefix("http://").split(":")
    return socket.create_connection((host, int(port)), timeout=10)


def test_a_steady_slow_upload_is_not_cut_by_the_idle_timeout(hub, monkeypatch, capsys):
    """BODY_READ_S is an idle timeout, not a total deadline: a body read 3 bytes every 0.1 s for ~1.9 s (timeout 1.5 s:
    the whole read outlasts it, no single gap comes near it) is taken. The hub's own reads set the pace, with the body
    already sent: a client thread pacing it could be stalled past the timeout on a loaded machine (#1246)."""
    import sizeup.web.server as server
    monkeypatch.setattr(server, "BODY_READ_S", 1.5)
    body = json.dumps({"epoch": "e1", "events": [], "pad": "x" * 15}).encode()
    reads = []                                   # (when each piece was read, the socket's timeout then)
    handler = hub.server.httpd.RequestHandlerClass
    setup = handler.setup

    def slow_reads(self):
        setup(self)
        read1 = self.rfile.read1

        def piece(n=-1):
            time.sleep(0.1)
            reads.append((time.monotonic(), self.connection.gettimeout()))
            return read1(min(n, 3))
        self.rfile.read1 = piece
    monkeypatch.setattr(handler, "setup", slow_reads)
    s = _conn(hub)
    try:
        s.sendall((f"POST /api/station/events HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {TOKEN}\r\n"
                   f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n").encode() + body)
        code, data = _response(s)
    finally:
        s.close()
    assert code == 200, data[:200]
    assert reads[-1][0] - reads[0][0] > 1.5      # the whole read outlasted the idle timeout
    assert {t for _, t in reads} == {1.5}        # ... each piece given all of it, never what a deadline has left
    assert "incomplete upload" not in capsys.readouterr().out


def test_the_socket_timeout_is_restored_after_a_body(hub, monkeypatch):
    """A keep-alive connection idle for longer than BODY_READ_S after a POST is still served (the timeout is put back)."""
    import sizeup.web.server as server
    monkeypatch.setattr(server, "BODY_READ_S", 0.5)
    body = b'{"epoch":"e1","events":[]}'
    s = _conn(hub)
    try:
        s.sendall((f"POST /api/station/events HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {TOKEN}\r\n"
                   f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n").encode() + body)
        assert _response(s)[0] == 200
        time.sleep(2.0)
        s.sendall(b"GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n")
        assert _response(s)[0] == 200
    finally:
        s.close()


def test_a_second_station_with_a_short_body_gets_one_408_and_no_409(hub):
    """_other_status reads the body inside an `except Exception`: it must not swallow the 408 and write a second answer."""
    from tests.test_station_view import status
    reg = hub.app.hub.stations
    first = json.dumps({"at": 1.0, "status": status(id="t")}).encode()
    assert _raw_post(hub, first, len(first), path="/api/station/state")[0] == 200
    other = reg.add("st-b", "B")
    s = _conn(hub)
    try:
        s.sendall((f"POST /api/station/state HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {other}\r\n"
                   f"Content-Type: application/json\r\nContent-Length: 500\r\n\r\n{{\"at\":").encode())
        s.shutdown(socket.SHUT_WR)
        data = b""
        while chunk := s.recv(65536):
            data += chunk
    finally:
        s.close()
    assert data.count(b"HTTP/1.") == 1 and data.split()[1] == b"408", data[:300]


def test_the_seq_range_of_a_parseable_batch(hub):
    from sizeup.cloud.hub import Hub
    d = json.loads(BATCH)
    assert Hub._batch_what(BATCH, d) == "seq 4-5, 2 event(s)"
    assert Hub._batch_what(b"xyz") == "3 bytes"
    assert Hub._batch_what(None) == "body over the limit"
