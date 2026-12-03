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


def test_a_refused_batch_says_its_seq_range(hub, capsys):
    body = json.dumps({"epoch": "e1", "events": "no"}).encode()
    assert _raw_post(hub, body, len(body))[1]["reason"] == "bad_batch"
    assert "400 bad_batch" in capsys.readouterr().out


def test_the_seq_range_of_a_parseable_batch(hub):
    from sizeup.cloud.hub import Hub
    d = json.loads(BATCH)
    assert Hub._batch_what(BATCH, d) == "seq 4-5, 2 event(s)"
    assert Hub._batch_what(b"xyz") == "3 bytes"
    assert Hub._batch_what(None) == "body over the limit"
