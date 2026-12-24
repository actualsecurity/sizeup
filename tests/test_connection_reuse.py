"""A connection is used again only when all of the last request was read (sizeup/web/server.py handle_one_request),
and an ordinary request still keeps it open. Invented data only."""
from __future__ import annotations

import json
import socket

import pytest

from sizeup.cad.api import CadApi
from tests.test_api_v1 import serve
from tests.test_cad import make_cad
from tests.test_cloud import TOKEN, HubRun, hub_cfg

BATCH = json.dumps({"epoch": "e1", "events": []}).encode()


@pytest.fixture
def hub(tmp_path):
    h = HubRun(hub_cfg(tmp_path))
    yield h
    h.close()


def _answers(url: str, first: bytes) -> int:
    """How many answers come back on one connection to `first`, then a plain GET /healthz."""
    host, port = url.removeprefix("http://").split(":")
    with socket.create_connection((host, int(port)), timeout=5) as s:
        s.sendall(first)
        f, n = s.makefile("rb"), 0
        try:
            for last in (False, True):
                status = f.readline()
                if not status:
                    return n
                assert status.startswith(b"HTTP/1.1 "), status
                n += 1
                length = 0
                while (h := f.readline()) not in (b"\r\n", b""):
                    if h.lower().startswith(b"content-length:"):
                        length = int(h.split(b":")[1])
                if not first.startswith(b"HEAD"):
                    f.read(length)
                if not last:
                    s.sendall(b"GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n")
        except (ConnectionResetError, BrokenPipeError):
            pass
        return n


def _req(line: str, *headers: str, body: bytes = b"") -> bytes:
    if "/api/station/" in line:
        headers = (f"Authorization: Bearer {TOKEN}", *headers)
    return "\r\n".join([f"{line} HTTP/1.1", "Host: x", *headers, "", ""]).encode() + body


@pytest.mark.parametrize("req", [
    _req("GET /healthz"),
    _req("GET /healthz", "Content-Length: 0"),
    _req("HEAD /healthz"),
    _req("GET /api/v1/meta"),
    _req("POST /api/station/events", "Content-Type: application/json", f"Content-Length: {len(BATCH)}", body=BATCH),
], ids=["get", "get-0", "head", "v1", "post"])
def test_an_ordinary_request_keeps_the_connection(hub, req):
    assert _answers(hub.url, req) == 2


@pytest.mark.parametrize("req", [
    _req("GET /healthz", "Content-Length: 5", body=b"hello"),
    _req("HEAD /healthz", "Content-Length: 5", body=b"hello"),
    _req("GET /healthz", "Transfer-Encoding: chunked", body=b"5\r\nhello\r\n0\r\n\r\n"),
    _req("GET /healthz", "Content-Length: 0", "Content-Length: 5", body=b"hello"),
    _req("GET /healthz", "Content-Length: +5", body=b"hello"),
    _req("GET /healthz", "Content-Length: x", body=b"hello"),
    _req("GET /api/v1/meta", "Content-Length: 5", body=b"hello"),
    _req("GET /nowhere", "Content-Length: 5", body=b"hello"),
    _req("POST /nowhere", "Content-Length: 5", body=b"hello"),
], ids=["get", "head", "chunked", "repeated", "plus", "words", "v1", "get-404", "post-404"])
def test_a_body_nobody_read_ends_the_connection(hub, req):
    assert _answers(hub.url, req) == 1


@pytest.fixture
def console(tmp_path):
    """A console with no sign-in in front, so its own routes are reached."""
    srv, url = serve(cad=CadApi(make_cad(tmp_path)))
    yield url
    srv.shutdown()


@pytest.mark.parametrize("req", [
    _req("GET /api/cad/state"),
    _req("POST /api/cad/nothing", "Content-Length: 2", body=b"{}"),
], ids=["state", "post"])
def test_the_console_keeps_its_connection(console, req):
    assert _answers(console, req) == 2


@pytest.mark.parametrize("req", [
    _req("GET /api/cad/state", "Content-Length: 5", body=b"hello"),
    _req("POST /api/cad/nothing", "Content-Length: 999999999", body=b"hello"),
    _req("POST /api/cad/nothing", "Content-Length: -5", body=b"hello"),
    _req("POST /api/cad/nothing", "Transfer-Encoding: chunked", body=b"5\r\nhello\r\n0\r\n\r\n"),
], ids=["get", "too-big", "minus", "chunked"])
def test_a_body_the_console_never_read_ends_its_connection(console, req):
    assert _answers(console, req) == 1
