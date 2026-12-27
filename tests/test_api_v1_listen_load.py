"""Live listening over real sockets (#564): 60 phones listening, stalled or vanished take nothing from the station's
posts or from a console's live audio, and leave nothing behind. A real hub and relay; invented bytes, no audio played."""
from __future__ import annotations

import base64
import json
import socket
import threading
import time

from sizeup.api.v1 import listen as listen_mod
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.switches import Switches
from sizeup.cad.api import CadApi
from sizeup.cloud import liveaudio
from sizeup.cloud.hub import HubApp
from tests.live_fake_station import stream
from tests.test_api_v1 import serve
from tests.test_api_v1_audio import add
from tests.test_cloud import hub_cfg
from tests.test_settings import post

CHANNEL, SID = "fm:Example Fire", "fire-1800000000000"
CHUNKS = 160                                                  # 40 s of one transmission, posted four at a time


def resolver(headers):
    token = headers.get("Authorization", "")[7:]
    return Principal(token, f"{token}@example.org") if token.startswith("phone") else None


def phone(port: int, n: int, small: bool = False, query: str = "") -> socket.socket:
    s = socket.socket()
    if small:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    s.settimeout(30)
    s.connect(("127.0.0.1", port))
    s.sendall(f"GET /api/v1/listen?channel=fm:Example%20Fire{query} HTTP/1.1\r\nHost: x\r\n"
              f"Authorization: Bearer phone{n}\r\n\r\n".encode())
    return s


def until(s: socket.socket, what: bytes) -> bytes:
    got = b""
    while what not in got:
        piece = s.recv(65536)
        assert piece, got[:300]
        got += piece
    return got


def listening_now(s: socket.socket) -> None:
    """The listen's first line has arrived, left unread (a phone that will stall reads nothing at all)."""
    deadline = time.monotonic() + 30
    while b'"type":"listen"' not in (got := s.recv(65536, socket.MSG_PEEK)):
        assert got and time.monotonic() < deadline, got[:300]
        time.sleep(0.01)


def test_sixty_phones_listening_stalled_or_gone_leave_the_station_and_console_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(listen_mod, "LEASE_S", 1000.0)           # no lease runs out until this test says so (below)
    monkeypatch.setattr(listen_mod.Body, "write_timeout", 1.0)
    app = HubApp(hub_cfg(tmp_path), log=lambda m: None)
    cad, relay = app.cad, app.hub.relay
    add(cad, CHANNEL, "old-clip")
    for n in range(listen_mod.TOTAL):
        post(cad, "users", action="add", name=f"Phone {n}", email=f"phone{n}@example.org", role="viewer")
    monkeypatch.setattr(relay, "station_live", lambda: True)
    monkeypatch.setattr(relay.want, "known", None)                # (no station has reported its channels here)
    srv, url = serve(role="hub", cad=CadApi(cad), live=relay, mobile_resolver=resolver,
                     mobile=Switches(lambda: True, lambda: {"media": True, "listen": True}))
    srv.httpd.socket.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 16384)     # (so a phone that stops reading
    port = srv.httpd.server_address[1]                                          # blocks its writes early)
    listens = srv.httpd.RequestHandlerClass.v1.reads.listens
    later = [0.0]                                                # added to the leases' clocks, to run them out
    monkeypatch.setattr(listens, "mono", lambda: time.monotonic() + later[0])
    monkeypatch.setattr(relay.want, "clock", lambda: time.time() + later[0])
    socks, threads_before = [], threading.active_count()
    try:
        relay.want.heartbeat("console", "person@example.org", [CHANNEL], True)
        asked = relay.want.channels()
        assert asked == {CHANNEL}
        def listener(n: int, small: bool = False) -> socket.socket:
            # one at a time: 60 opened at once can outlast the request slots' wait, and the hub tells those to try
            # again (503, limits.py), which is not what this is about
            s = phone(port, n, small)
            socks.append(s)
            listening_now(s)
            return s
        reading = [listener(n) for n in range(20)]
        stalled = [listener(n, small=True) for n in range(20, 40)]
        gone = [listener(n) for n in range(40, 60)]
        assert listens.count() == listen_mod.TOTAL
        relay.want.heartbeat("console", "person@example.org", [CHANNEL], True)
        for s in gone:
            s.close()                                            # no `end`: the app was killed, or lost the network
        heard = [bytearray() for _ in reading]

        def read(s, into):
            try:
                while piece := s.recv(65536):
                    into += piece
            except OSError:
                pass
        readers = [threading.Thread(target=read, args=(s, into), daemon=True) for s, into in zip(reading, heard)]
        for t in readers:
            t.start()

        console = bytearray()

        def console_hears():
            while SID not in relay.streams:
                time.sleep(0.01)
            for piece in relay.listen(SID):
                console.extend(piece)
        listening = threading.Thread(target=console_hears, daemon=True)
        listening.start()

        data = base64.b64encode(b"\xff" * 2000).decode()
        took, slowest = 0, 0.0
        for at in range(0, CHUNKS, 4):
            chunks = [{"seq": q, "t0": 1_800_000_000 + q * 0.25, "ms": 250, "codec": "mulaw8k", "data": data}
                      for q in range(at, at + 4)]
            one = stream(SID, "Example Fire", time.time(), chunks, "fm",
                         end={"outcome": "dropped", "clips": []} if at + 4 == CHUNKS else None)
            asked_at = time.monotonic()
            got = relay.ingest({"v": 1, "station": "", "streams": [one]}, "")
            assert not got["dropped"], got
            took += got["took"]
            slowest = max(slowest, time.monotonic() - asked_at)
            relay.want.heartbeat("console", "person@example.org", [CHANNEL], True)
            time.sleep(0.02)
        assert took == CHUNKS and slowest < 2.0, slowest         # the station's post never waits on a phone
        listening.join(10)
        assert not listening.is_alive()
        assert console.count(b'"seq":') == CHUNKS and b'"end"' in console
        assert relay.want.channels() == asked                    # phones asked for nothing beside the console
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and any(h.count(b'"type":"audio"') < CHUNKS for h in heard):
            time.sleep(0.05)
        assert [h.count(b'"type":"audio"') for h in heard] == [CHUNKS] * len(reading)
        time.sleep(1.5)                                          # past the write timeout

        def rest(s) -> bytes:
            got = bytearray()
            try:
                while piece := s.recv(65536):
                    got.extend(piece)
            except OSError:
                pass
            return bytes(got)
        assert all(rest(s).count(b'"type":"audio"') < CHUNKS for s in stalled)     # they really did stall
        later[0] = listen_mod.LEASE_S + 1                        # no keep: every listen lapses, stalled ones too
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and (listens.count() or relay.want._phones
                                               or threading.active_count() > threads_before + 1):
            time.sleep(0.1)
            relay.want.channels()
        assert listens.count() == 0 and not relay.want._phones
        assert threading.active_count() <= threads_before + 1, [t.name for t in threading.enumerate()]
    finally:
        for s in socks:
            s.close()
        srv.shutdown()
