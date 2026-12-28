"""Live audio as 16-bit PCM at 8 kHz, like the clips: the codec per the hub's caps, lossless at int16, the post sizes."""

from __future__ import annotations

import base64
import json

import numpy as np
import pytest

from sizeup.cloud import livelane
from sizeup.radio import liveaudio
from sizeup.radio.liveaudio import encode, mulaw_encode, pcm16_encode
from tests.test_live_audio import DT, TX, FakeClient, Clock, Rig, lane, meta  # noqa: F401


def _floats(data: bytes):
    """16-bit little-endian PCM bytes -> float -1..1."""
    return np.frombuffer(data, "<i2").astype(np.float32) / 32768.0


def test_pcm16_round_trip_is_lossless_at_int16_and_clips():
    rng = np.random.default_rng(1)
    pcm = rng.integers(-32768, 32768, 4000).astype("<i2")
    x = pcm.astype(np.float64) / 32767.0                    # (what the encoder scales by)
    got = np.frombuffer(pcm16_encode(x), "<i2")
    assert len(got) == 4000 and len(pcm16_encode(x)) == 8000
    assert np.max(np.abs(got.astype(int) - pcm.astype(int))) <= 1          # (-32768 is the one that clips)
    y = np.clip(rng.uniform(-0.9, 0.9, 2000), -1, 1)
    assert np.array_equal(np.frombuffer(pcm16_encode(y), "<i2"), np.round(y * 32767).astype("<i2"))
    assert np.max(np.abs(_floats(pcm16_encode(y)) - y)) < 1.5 / 32768           # the only loss is the int16 grid
    hot = np.array([2.0, -2.0, 1.0, -1.0, 0.0])
    assert list(np.frombuffer(pcm16_encode(hot), "<i2")) == [32767, -32768, 32767, -32767, 0]
    assert encode(y, "pcm16_8k") == pcm16_encode(y) and encode(y) == mulaw_encode(y) == encode(y, "mulaw8k")


def _stream_codecs(codec):
    r = Rig()
    if codec is not None:
        r.audio.codec = codec
    r.feed(TX)
    return r, [d for ch in r.sink.chunks.values() for _t, d in ch]


def test_no_cap_is_mulaw_and_the_cap_is_pcm16_with_the_chunks_ms_unchanged():
    _r, old = _stream_codecs(None)
    _r, new = _stream_codecs(lambda: "pcm16_8k")
    assert old and new and {d["codec"] for d in old} == {"mulaw8k"} and {d["codec"] for d in new} == {"pcm16_8k"}
    assert [d["ms"] for d in old] == [d["ms"] for d in new]
    assert all(len(d["data"]) == d["ms"] * 8 for d in old) and all(len(d["data"]) == d["ms"] * 16 for d in new)
    # the same voice, two encodings: mu-law decodes to within its step of the PCM
    a = liveaudio.mulaw_decode(old[1]["data"])
    b = _floats(new[1]["data"])
    assert len(a) == len(b) and np.max(np.abs(a - b)) < 0.05


def test_a_streams_codec_is_fixed_at_its_start():
    r = Rig()
    codec = ["mulaw8k"]
    r.audio.codec = lambda: codec[0]
    seen = []

    def each(rig):
        if rig.sink.chunks and not seen:
            codec[0] = "pcm16_8k"                            # the hub's caps change mid-stream
            seen.append(1)
    r.feed(TX, each=each)
    assert {d["codec"] for ch in r.sink.chunks.values() for _t, d in ch} == {"mulaw8k"}


def test_the_station_picks_the_codec_from_the_hubs_caps(tmp_path):
    from sizeup.cloud.station import StationLink
    link = StationLink.__new__(StationLink)
    link.hub_caps = frozenset({"live_audio"})
    assert link.live_codec() == "mulaw8k"                    # an older hub
    link.hub_caps = frozenset({"live_audio", livelane.PCM16_CAP})
    assert link.live_codec() == "pcm16_8k" and livelane.PCM16_CAP == "live_pcm16"


@pytest.mark.parametrize("codec", ["mulaw8k", "pcm16_8k"])
def test_a_real_post_validates_against_the_schema(codec):
    from tests import contracts as k
    r, _ = _stream_codecs((lambda: codec))
    clock = Clock(0.0)
    ln = lane(clock)
    sid = next(iter(r.sink.chunks))
    assert ln.admit(meta(sid))
    for _t, d in r.sink.chunks[sid]:
        assert ln.chunk(sid, d)
    c = FakeClient()
    assert ln.send_once(c)
    [body] = c.bodies
    assert k.errors("station-live", body) == [] and k.undeclared("station-live", body) == []
    assert {x["codec"] for x in body["streams"][0]["chunks"]} == {codec}
    for ch in body["streams"][0]["chunks"]:
        assert len(base64.b64decode(ch["data"])) == ch["ms"] * (16 if codec == "pcm16_8k" else 8)


def test_the_post_with_8_streams_of_pcm16_fits_the_hubs_body_limit(monkeypatch):
    monkeypatch.setattr(livelane, "MAX_STREAMS", 8)           # (the planned cap)
    from sizeup.cloud import liveaudio as hub_live
    clock = Clock(0.0)
    ln = lane(clock, want=tuple(f"fm:C{i}" for i in range(8)))
    n = livelane.STREAM_CHUNKS                                # the worst post: every stream's queue full (2 s)
    for i in range(8):
        assert ln.admit({**meta(f"C{i}-1", label=f"C{i}"), "key": f"fm:C{i}"})
    sids = list(ln._streams)
    assert len(sids) == 8
    for sid in sids:
        for q in range(n):
            ln.chunk(sid, {"seq": q, "t0": 1000.0 + q / 4, "ms": 250, "codec": "pcm16_8k", "data": bytes(4000)})
    body, _ends = ln._body(clock())
    size = len(json.dumps(body, separators=(",", ":")))
    assert size < hub_live.MAX_BODY
    per_s = len(sids) * 4000 * 4 * 4 / 3                       # 4 chunks a second, base64
    assert per_s < 8 * 22_000
