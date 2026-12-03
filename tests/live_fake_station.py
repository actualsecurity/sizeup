"""A fake station's live lane (#986) for the hub and browser tests (its bodies are contracts/schemas/station-live's): synthetic tones as 8 kHz mu-law chunks, posted the
way the station's lane posts them (POST /api/station/live, ~250 ms each, seq from 0, t0 the air time of each chunk's
first sample). Everything here is generated; no captured audio."""

from __future__ import annotations

import base64
import json
import math
import threading
import time
import urllib.request

RATE = 8000
CHUNK_MS = 250


def mulaw(sample: int) -> int:
    """One 16-bit PCM sample as G.711 mu-law."""
    bias, clip = 0x84, 32635
    sign = 0x80 if sample < 0 else 0
    s = min(abs(sample), clip) + bias
    exp, mask = 7, 0x4000
    while exp > 0 and not s & mask:
        exp -= 1
        mask >>= 1
    mant = (s >> (exp + 3)) & 0x0F
    return ~(sign | (exp << 4) | mant) & 0xFF


def tone_chunk(seq: int, hz: float = 600.0, ms: int = CHUNK_MS, level: int = 6000) -> str:
    n = RATE * ms // 1000
    off = seq * n
    return base64.b64encode(bytes(mulaw(int(level * math.sin(2 * math.pi * hz * (off + i) / RATE))) for i in range(n))).decode()


def pcm16_chunk(seq: int, hz: float = 600.0, ms: int = CHUNK_MS, level: int = 6000) -> str:
    """One chunk as "pcm16_8k": int16 little-endian samples."""
    n = RATE * ms // 1000
    off = seq * n
    return base64.b64encode(b"".join(int(level * math.sin(2 * math.pi * hz * (off + i) / RATE)).to_bytes(2, "little", signed=True)
                                     for i in range(n))).decode()


def stream(sid: str, label: str, start: float, chunks: list[dict], kind: str = "fm", end: dict | None = None,
           provisional: bool = True) -> dict:
    s = {"sid": sid, "kind": kind, "key": f"{'airband' if kind == 'airband' else 'fm'}:{label}", "source": f"fm:{label}",
         "system": "airband" if kind == "airband" else "fm", "channel": label, "start": start,
         "provisional": provisional, "chunks": chunks}
    if end is not None:
        s["end"] = end
    return s


def chunk(seq: int, t0: float, ms: int = CHUNK_MS, hz: float = 600.0, codec: str = "mulaw8k") -> dict:
    data = pcm16_chunk(seq, hz, ms) if codec == "pcm16_8k" else tone_chunk(seq, hz, ms)
    return {"seq": seq, "t0": round(t0, 3), "ms": ms, "codec": codec, "data": data}


def post(url: str, token: str, body: dict, path: str = "/api/station/live", timeout: float = 2.0) -> tuple[int, dict]:
    req = urllib.request.Request(url + path, method="POST", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


class FakeStation:
    """Streams one key-up in real time: a chunk every CHUNK_MS once its audio has been heard (as the station's tap
    can only send a chunk after its last sample), then the end. ingest: a callable taking the post's body (a Relay's
    ingest, or a hub's HTTP route)."""

    def __init__(self, ingest):
        self.ingest = ingest
        self.answers: list[dict] = []
        self.keyup_at = 0.0
        self._t: threading.Thread | None = None

    def key_up(self, sid: str, label: str, seconds: float, end: dict | None = None, kind: str = "fm",
               hz: float = 600.0, start: float | None = None, lead: float = 0.0, codec: str = "mulaw8k") -> None:
        """lead: the stream's `start` this long before chunk 0 (an AM opening: the squelch's 0.4 s pre-roll against the
        lane's 0.2 s, so chunk 0 begins 0.2 s after `start`)."""
        self.keyup_at = time.time() if start is None else start
        self.stream_start = self.keyup_at - lead

        def run() -> None:
            n = int(seconds * 1000 // CHUNK_MS)
            for seq in range(n):
                t0 = self.keyup_at + seq * CHUNK_MS / 1000
                wait = t0 + CHUNK_MS / 1000 - time.time()
                if wait > 0:
                    time.sleep(wait)
                self.answers.append(self.ingest({"v": 1, "station": "st-test", "streams": [stream(sid, label, self.stream_start, [chunk(seq, t0, hz=hz, codec=codec)], kind)]}))
            if end is not None:
                self.answers.append(self.ingest({"v": 1, "station": "st-test", "streams": [stream(sid, label, self.stream_start, [], kind, end=end)]}))
        self._t = threading.Thread(target=run, name="fake-station-live", daemon=True)
        self._t.start()

    def join(self, timeout: float = 30.0) -> None:
        if self._t is not None:
            self._t.join(timeout)
