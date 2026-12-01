"""Live audio (#986): the hub's CPU per active stream and per listener, measured on a real hub in this process.

    .venv/bin/python tools/live_bench.py [--seconds 20]

A hub (HubApp + WebServer, no station, no radios) serves on an ephemeral port. A child process plays the station and
the browsers: it keeps a listener's want heartbeat, posts N synthetic tone streams to POST /api/station/live every 250 ms
(8 kHz mu-law, base64, as the station's lane does) and opens M GET /api/live/<sid> per stream, reading them to the end.
What they cost: the CPU of the hub's own request threads on those routes (sizeup/perf.py's per-route accounting, the
same numbers as Settings > System > Performance): the station's posts (ingest) and the listeners' GETs (relay), as a share
of one vCPU (the hub has 0.5). Synthetic data only; nothing is kept."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

CHILD = r"""
import json, sys, threading, time, urllib.request
sys.path.insert(0, sys.argv[1])
from tests.live_fake_station import chunk, stream
url, token, n, m, secs = sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5]), float(sys.argv[6])
def post(path, body, auth=True):
    h = {"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if auth else {})}
    return urllib.request.urlopen(urllib.request.Request(url + path, json.dumps(body).encode(), h, method="POST"), timeout=5).read()
labels = [f"B{k}" for k in range(n)]
stop = time.time() + secs
def want():
    while time.time() < stop + 1:
        post("/api/live/want", {"id": "bench-tab", "sources": [f"fm:{x}" for x in labels]}, auth=False)
        time.sleep(2)
threading.Thread(target=want, daemon=True).start()
time.sleep(0.5)
t0 = time.time()
sids = [f"{x}-{int(t0 * 1000)}" for x in labels]
def listen(sid):
    with urllib.request.urlopen(url + f"/api/live/{sid}?from=0", timeout=secs + 20) as r:
        while r.read(4096):
            pass
seq = 0
started = False
while time.time() < stop:
    body = {"v": 1, "streams": [stream(sid, x, t0, [chunk(seq, t0 + seq * 0.25)]) for sid, x in zip(sids, labels)]}
    post("/api/station/live", body)
    if not started:
        started = True
        for sid in sids:
            for _ in range(m):
                threading.Thread(target=listen, args=(sid,), daemon=True).start()
    seq += 1
    time.sleep(max(0, t0 + seq * 0.25 - time.time()))
post("/api/station/live", {"v": 1, "streams": [stream(sid, x, t0, [], end={"outcome": "dropped", "clips": []})
                                               for sid, x in zip(sids, labels)]})
post("/api/live/want", {"id": "bench-tab", "sources": []}, auth=False)
"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=20.0)
    args = ap.parse_args()
    from sizeup.cloud import liveaudio
    from sizeup.config import ChannelCfg
    liveaudio.MAX_PER_PERSON = 1000                    # (every bench listener is one address)
    from tests.test_cloud import TOKEN, HubRun, hub_cfg
    chans = tuple(ChannelCfg(f"B{k}", 450.0 + k, "traffic") for k in range(4))
    with tempfile.TemporaryDirectory(prefix="live-bench-") as d:
        hub = HubRun(hub_cfg(Path(d), channels=chans))
        try:
            time.sleep(2)
            perf = hub.app.perf

            def live_cpu() -> dict:
                got = {"ingest": 0.0, "listen": 0.0, "want": 0.0}
                with perf._lock:          # what the ticks summed, and what came since the last one
                    rows = [(k, r[1]) for k, r in list(perf.route_total.items()) + list(perf._routes.items())]
                for key, c in rows:
                    k = str(key)
                    if "station/live" in k:
                        got["ingest"] += c
                    elif "live/want" in k:
                        got["want"] += c
                    elif "/api/live" in k:
                        got["listen"] += c
                return got
            out = {"runs": []}
            for n, m in ((1, 0), (1, 1), (4, 1), (4, 4), (1, 10)):
                b0, w0 = live_cpu(), time.time()
                subprocess.run([sys.executable, "-c", CHILD, str(ROOT), hub.url, TOKEN, str(n), str(m), str(args.seconds)],
                               check=True, timeout=args.seconds + 60)
                time.sleep(1)
                b1, secs = live_cpu(), time.time() - w0
                d = {k: (b1[k] - b0[k]) / secs * 100 for k in b1}
                out["runs"].append({"streams": n, "listeners_per_stream": m,
                                    "ingest_pct_vcpu": round(d["ingest"], 3), "listen_pct_vcpu": round(d["listen"], 3),
                                    "want_pct_vcpu": round(d["want"], 3),
                                    "per_stream_pct": round(d["ingest"] / n, 3),
                                    "per_listener_pct": round(d["listen"] / (n * m), 3) if m else None})
            print(json.dumps(out, indent=1))
        finally:
            hub.close()


if __name__ == "__main__":
    main()
