#!/usr/bin/env python3
"""Every phone opens the app at once (an alert went out): what does a LOCAL hub answer, and does the console notice?

    python tools/mobile_burst.py                      40 phones in one instant
    python tools/mobile_burst.py --phones 80 --spread 2 --expired

It starts its own hub (tools/mobile_hub.py: the real sign-in, invented calls from tools/dev_seed.py) on a free loopback
port with its own temporary state, gives each made-up phone its own person, device and address, and has each do what
the app does when an alert is opened: snapshot, the call, its size-up, the stream, and for one in four the listen (where
served). --expired: each first refreshes its sign-in, as after a quiet quarter hour. A console is timed before and
during. It takes no address to aim at: it can only ever reach the hub it started."""
from __future__ import annotations

import argparse
import collections
import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOST = "127.0.0.1"
CHANNEL = "Example Fire"


# -- the hub (a process of its own, so that the phones' work is not its work) -------------------------------------

def hub(port: int, state: str, phones: int) -> int:
    sys.path[:0] = [str(ROOT), str(ROOT / "tools")]
    import mobile_hub

    from sizeup.api.v1.switches import Switches

    def mobile():
        on = {"reads": True, "auth": True, "stream": True, "media": True}
        return Switches(lambda: True, lambda: on)

    real = mobile_hub.sign_in

    def sign_in(cad, folder, switches, redirects):
        svc = real(cad, folder, switches, redirects)
        out = []
        for i in range(phones):
            email = f"phone{i}@example.org"
            cad.settings.person(email)
            who = cad.settings.known_person(email)
            device, refresh = svc.db.enroll(f"burst{i}", email, "Example phone", "ios", "1", mobile_hub.CLIENT,
                                            operator_id=who["id"])
            now = time.time()
            out.append({"refresh": refresh, "access": svc.keys.sign(email, device["id"], now),
                        "expired": svc.keys.sign(email, device["id"], now - 3600)})
        cad.channel_record = lambda label: True
        if hasattr(cad, "live_relay"):                     # the listen (#564): an all-in-one has no live lane
            from sizeup.cloud import liveaudio
            cad.live_relay = liveaudio.Relay(liveaudio.Want())
            cad.live_relay.station_live = lambda: True
            cad.station_here = lambda: True
            cad.record_traffic({"id": "burst-1", "start": time.time() - 60, "end": time.time() - 55, "unit": "E99",
                                "text": "Example transmission", "source": CHANNEL, "talkgroup": None})
        (folder / "burst-phones.tmp").write_text(json.dumps(out))
        os.replace(folder / "burst-phones.tmp", folder / "burst-phones.json")
        return svc

    mobile_hub.mobile, mobile_hub.sign_in = mobile, sign_in
    return mobile_hub.main(["--port", str(port), "--state", state])


# -- the phones ---------------------------------------------------------------------------------------------------

def ask(port: int, method: str, path: str, headers: dict, body: bytes | None = None, first_line: bool = False):
    """(status or what went wrong, seconds, body or first line, the answer if it stays open)."""
    began = time.monotonic()
    conn = http.client.HTTPConnection(HOST, port, timeout=30)
    try:
        conn.request(method, path, body, headers)
        res = conn.getresponse()
        if first_line and res.status == 200:
            got = res.readline()
            return res.status, time.monotonic() - began, got, res      # (held: dropping it closes the socket)
        got = res.read()
        conn.close()
        return res.status, time.monotonic() - began, got, None
    except (ConnectionResetError, BrokenPipeError, ConnectionRefusedError, http.client.RemoteDisconnected) as e:
        conn.close()
        return type(e).__name__, time.monotonic() - began, b"", None
    except (TimeoutError, socket.timeout, OSError, http.client.HTTPException) as e:
        conn.close()
        return type(e).__name__, time.monotonic() - began, b"", None


def burst(port: int, phones: list, call: str, spread: float, expired: bool, listens: float) -> tuple:
    got, held, lock = [], [], threading.Lock()
    every = max(1, round(1 / listens)) if listens else 0
    start = threading.Barrier(len(phones) + 1)

    def note(what, r):
        with lock:
            got.append((what, r[0], r[1], r[2]))
            if r[3] is not None:
                held.append(r[3])

    def phone(i: int, who: dict):
        start.wait()
        time.sleep(spread * i / len(phones))
        address = {"Cf-Connecting-Ip": f"192.0.2.{i + 1}"}
        token = who["expired"] if expired else who["access"]
        if expired:
            # the app's first read is told the token is over, then it refreshes and asks again
            note("expired read", ask(port, "GET", "/api/v1/snapshot", {**address, "Authorization": f"Bearer {token}"}))
            form = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": who["refresh"],
                                           "client_id": "sizeup-ios"}).encode()
            r = ask(port, "POST", "/auth/v1/token",
                    {**address, "Content-Type": "application/x-www-form-urlencoded"}, form)
            note("token", r)
            if r[0] != 200:
                return
            token = json.loads(r[2])["access_token"]
        h = {**address, "Authorization": f"Bearer {token}"}
        wants = [("snapshot", "/api/v1/snapshot", False), ("call", f"/api/v1/incidents/{call}", False),
                 ("size-up", f"/api/v1/incidents/{call}/size-up", False), ("stream", "/api/v1/stream", True)]
        if every and i % every == 0:
            wants.append(("listen", "/api/v1/listen?channel=" + urllib.parse.quote("fm:" + CHANNEL), True))
        ts = [threading.Thread(target=lambda w=w: note(w[0], ask(port, "GET", w[1], h, first_line=w[2]))) for w in wants]
        for t in ts:
            t.start()
        for t in ts:
            t.join()

    ts = [threading.Thread(target=phone, args=(i, who)) for i, who in enumerate(phones)]
    for t in ts:
        t.start()
    start.wait()
    began = time.monotonic()
    for t in ts:
        t.join()
    return got, held, time.monotonic() - began


# -- the console --------------------------------------------------------------------------------------------------

class Console:
    """One console: reads /api/cad/state often, holds /api/cad/stream, and times a note from its write to the push."""

    def __init__(self, port: int, call: str):
        self.port, self.call, self.stop = port, call, threading.Event()
        self.state, self.push, self.bad, self.sent = [], [], 0, {}
        self.health, self.station = [], []
        self.threads = [threading.Thread(target=f, daemon=True)
                        for f in (self._reads, self._stream, self._writes, self._others)]
        for t in self.threads:
            t.start()

    def _reads(self):
        while not self.stop.wait(0.25):
            r = ask(self.port, "GET", "/api/cad/state", {})
            self.state.append(r[1])
            self.bad += r[0] != 200

    def _others(self):
        """A new connection each time, as the container's health check makes, and a station's POST: they stand in the
        port's queue with the phones. (An all-in-one takes no station: its POST is timed to its refusal.)"""
        while not self.stop.wait(0.1):
            r = ask(self.port, "GET", "/healthz", {})
            self.health.append(r[1])
            self.bad += r[0] != 200
            r = ask(self.port, "POST", "/api/station/events", {"Content-Type": "application/json"}, b"{}")
            self.station.append(r[1])
            self.bad += not isinstance(r[0], int)

    def _writes(self):
        n = 0
        while not self.stop.wait(0.7):
            n += 1
            word = f"burst-probe-{n}-{time.monotonic_ns()}"
            body = json.dumps({"text": word, "operator": "Casey"}).encode()
            self.sent[word.encode()] = time.monotonic()
            r = ask(self.port, "POST", f"/api/cad/incident/{self.call}/note",
                    {"Content-Type": "application/json", "Origin": f"http://{HOST}:{self.port}"}, body)
            self.bad += r[0] != 200

    def _stream(self):
        conn = http.client.HTTPConnection(HOST, self.port, timeout=10)
        conn.request("GET", "/api/cad/stream")
        res, tail = conn.getresponse(), b""
        while not self.stop.is_set():
            data = res.read1(65536)
            if not data:
                break
            tail = tail[-200:] + data
            for word in [w for w in list(self.sent) if w in tail]:
                self.push.append(time.monotonic() - self.sent.pop(word))
        conn.close()

    def take(self) -> str:
        state, push, self.state, self.push = self.state, self.push, [], []
        health, station, self.health, self.station = self.health, self.station, [], []

        def pct(xs):
            xs = sorted(xs)
            return f"{xs[len(xs) // 2] * 1000:.0f}/{xs[-1] * 1000:.0f} ms (n={len(xs)})" if xs else "none"
        return (f"state p50/max {pct(state)}, note to push p50/max {pct(push)}, health p50/max {pct(health)}, "
                f"station post p50/max {pct(station)}, failed {self.bad}")


# -- the run ------------------------------------------------------------------------------------------------------

def free_port() -> int:
    with socket.socket() as s:
        s.bind((HOST, 0))
        return s.getsockname()[1]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--phones", type=int, default=40, choices=range(1, 201), metavar="1..200")
    ap.add_argument("--spread", type=float, default=0.0, help="seconds over which they open (default: one instant)")
    ap.add_argument("--listen", type=float, default=0.25, help="the share that also listens")
    ap.add_argument("--calls", type=int, default=1, metavar="N", help="run tools/dev_seed.py N times (3 calls each, "
                    "most left open) and put 200 notes on the call: a CAD of a busy day's size, or more")
    ap.add_argument("--expired", action="store_true", help="each phone refreshes its sign-in first")
    ap.add_argument("--hub", nargs=2, metavar=("PORT", "STATE"), help=argparse.SUPPRESS)   # this script's own child
    args = ap.parse_args(argv)
    if args.hub:
        return hub(int(args.hub[0]), args.hub[1], args.phones)
    with tempfile.TemporaryDirectory(prefix="mobile-burst-") as tmp:
        port, log = free_port(), Path(tmp) / "hub.log"
        with log.open("w") as out:
            child = subprocess.Popen([sys.executable, __file__, "--hub", str(port), tmp, "--phones", str(args.phones)],
                                     stdout=out, stderr=subprocess.STDOUT)
        try:
            tokens = Path(tmp) / "burst-phones.json"
            for _ in range(300):
                if tokens.exists() and ask(port, "GET", "/healthz", {})[0] == 200:
                    break
                if child.poll() is not None:
                    raise SystemExit("the hub did not start:\n" + log.read_text()[-3000:])
                time.sleep(0.1)
            for n in range(args.calls):
                subprocess.run([sys.executable, str(ROOT / "tools" / "dev_seed.py"), *(["--building"] if not n else []),
                                "--base", f"http://{HOST}:{port}"], check=True, capture_output=True, timeout=120)
            phones = json.loads(tokens.read_text())
            first = ask(port, "GET", "/api/v1/snapshot", {"Authorization": "Bearer dev-local"})
            call = json.loads(first[2])["incidents"][0]["id"]
            for n in range(200 if args.calls > 1 else 0):
                ask(port, "POST", f"/api/cad/incident/{call}/note",
                    {"Content-Type": "application/json", "Origin": f"http://{HOST}:{port}"},
                    json.dumps({"text": f"Example note {n}: water supply established, crews working",
                                "operator": "Casey"}).encode())
            sizes = {name: (r[0], len(r[2])) for name, path in
                     (("snapshot", "/api/v1/snapshot"), ("call", f"/api/v1/incidents/{call}"),
                      ("size-up", f"/api/v1/incidents/{call}/size-up"), ("console state", "/api/cad/state"))
                     for r in [ask(port, "GET", path, {} if path.startswith("/api/cad") else {"Authorization": "Bearer dev-local"})]}
            print(f"(status, bytes): {sizes}")
            console = Console(port, call)
            time.sleep(6)
            print(f"console before: {console.take()}")
            got, held, took = burst(port, phones, call, args.spread, args.expired, args.listen)
            time.sleep(2)
            print(f"console during: {console.take()}")
            console.stop.set()
            for c in held:
                c.close()
            print(f"{args.phones} phones over {args.spread:g} s{', sign-ins expired' if args.expired else ''}: "
                  f"{len(got)} requests, all answered in {took:.2f} s")
            by = collections.defaultdict(collections.Counter)
            for what, status, secs, body in got:
                code = ""
                if isinstance(status, int) and status >= 400:
                    try:
                        err = json.loads(body)["error"]
                        code = " " + (err["code"] if isinstance(err, dict) else err)
                    except (ValueError, KeyError, TypeError):
                        pass
                by[what][f"{status}{code}"] += 1
            for what, counts in by.items():
                slow = max(secs for w, _, secs, _ in got if w == what)
                print(f"  {what:13s} {dict(counts)}  slowest {slow:.2f} s")
        finally:
            child.terminate()
            try:
                child.wait(10)
            except subprocess.TimeoutExpired:
                child.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())
