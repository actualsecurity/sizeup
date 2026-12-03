"""GET /api/audio/<id>.wav answers byte ranges (fix/live-lapse, sizeup/web/server.py byte_range): a browser seeks in a
clip only when it is answered ranges, so a clip played from where live stopped (live-player.js lostAt / resumeAt) or a
page from its voice (#t=) played from its start before. /api/audio is core: a plain GET answers exactly as before (the
same bytes, the same headers, Accept-Ranges added) from every place a clip is read (the database before its upload,
the local store, S3, the disk cache), and no Range header, valid or not, ever makes a 500 (RFC 9110 14.2: an invalid
or several ranges -> the whole clip, 200; one that can't be met -> 416, Content-Range: bytes */<length>). Every page
that plays a clip still plays it against the real handler. The mobile API (/api/v1) serves no audio (it says only
has_audio). Synthetic tones and ids only."""

from __future__ import annotations

import http.client
import time

import pytest

from sizeup import audiostore
from tests.test_audio_store import FakeBucket, Lease, cold, row, s3store, tone
from tests.test_cloud import HubRun, hub_cfg

# what main's handler sent for a plain GET (measured on main at 565eecb4: Date and Server-Timing vary)
MAIN_HEADERS = {"Cache-Control", "Content-Length", "Content-Type", "Date", "Server", "Server-Timing"}
SOURCES = ("database", "local", "s3", "disk_cache")


@pytest.fixture(scope="module", params=SOURCES)
def hub(request, tmp_path_factory):
    """A hub serving one 2 s FG1 clip read from `request.param` (one hub per source, shared by this module's tests)."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        yield from _hub(request, tmp_path_factory.mktemp(request.param), monkeypatch)


def _hub(request, tmp_path, monkeypatch):
    if request.param in ("s3", "disk_cache"):
        bucket = FakeBucket()
        monkeypatch.setenv("SIZEUP_AUDIO_BUCKET", "sizeup-audio-test")
        monkeypatch.setattr(audiostore, "from_env", lambda log=print: s3store(bucket))
    else:
        monkeypatch.setenv("SIZEUP_AUDIO_DIR", str(tmp_path / "objects"))
        monkeypatch.delenv("SIZEUP_AUDIO_BUCKET", raising=False)
    h = HubRun(hub_cfg(tmp_path, gis_layers=()))
    h.app.fence = Lease()
    if request.param == "database":
        h.app.audio.upload_pending = lambda *a, **k: 0             # never uploaded: its bytes stay in audio.sqlite
    now = time.time()
    h.cid = f"FG1-{int((now - 3) * 1000)}"
    h.wav = tone(2.0)
    h.app.apply("traffic", {"id": h.cid, "source": "FG1", "start": now - 3, "end": now - 1, "text": "", "status": "done"},
                h.wav)
    if request.param == "database":
        assert row(h.app.audio, h.cid)[:2] == ("db", len(h.wav))    # its bytes still in audio.sqlite
    else:
        end = time.time() + 10                                     # uploaded (here, or by the hub's own uploader)
        while row(h.app.audio, h.cid)[0] == "db" and time.time() < end:
            h.app.audio.upload_pending()
            time.sleep(0.05)
        assert row(h.app.audio, h.cid)[0] != "db" and row(h.app.audio, h.cid)[1] == 0, row(h.app.audio, h.cid)
        cold(h.app.audio)
    h.source = request.param
    h.reset = lambda: _reset(h)
    try:
        yield h
    finally:
        h.close()


def _reset(h):
    """Before each request: the clip read again from its source, not the process's memory (the disk cache's case: read
    once from S3 onto the disk, then from the disk)."""
    if h.source == "database":
        return
    a = h.app.audio
    if h.source == "disk_cache":
        if not getattr(h, "warmed", False):
            cold(a)
            assert a.get(h.cid) == h.wav
            h.warmed = True
        with a._mem:
            a._recent.clear()
            a._recent_bytes = 0
    else:
        cold(a)


def get(h, method, headers, path=None):
    h.reset()
    c = http.client.HTTPConnection(h.url.split("//", 1)[1], timeout=10)
    try:
        c.request(method, path or f"/api/audio/{h.cid}.wav", headers=headers)
        r = c.getresponse()
        return r.status, dict(r.getheaders()), r.read()
    finally:
        c.close()


def test_a_plain_get_is_byte_identical_with_mains_headers_and_accept_ranges(hub):
    for headers in ({}, {"Accept-Encoding": "gzip, deflate"}, {"Range": ""}):
        code, hdrs, body = get(hub, "GET", headers)
        assert code == 200 and body == hub.wav, (hub.source, headers, code)
        assert set(hdrs) == MAIN_HEADERS | {"Accept-Ranges"}, (hub.source, sorted(hdrs))
        assert hdrs["Content-Type"] == "audio/wav" and hdrs["Content-Length"] == str(len(hub.wav))
        assert hdrs["Cache-Control"] == "no-store" and hdrs["Accept-Ranges"] == "bytes"
    code, hdrs, body = get(hub, "HEAD", {})
    assert code == 200 and body == b"" and hdrs["Content-Length"] == str(len(hub.wav))


# (Range, the answer): "full" 200 with the whole clip; (lo, hi) 206 with those bytes; 416 with bytes */<length>
CASES = [
    ("bytes=0-1", (0, 1)), ("bytes=0-", "all206"), ("bytes=100-", (100, None)), ("bytes=-10", (-10, None)),
    ("bytes=-99999999", "all206"),                     # a suffix longer than the clip: all of it
    ("bytes=0-99999999", "all206"), ("BYTES=0-1", (0, 1)), ("bytes = 0-1", (0, 1)),
    ("bytes=abc", "full"), ("bytes=10-5", "full"),     # invalid: ignored
    ("bytes=0-1,5-6", "full"),                          # several ranges: the whole clip (documented choice)
    ("items=0-1", "full"), ("bytes=", "full"), ("bytes=-", "full"), ("bytes=²-", "full"), ("bytes=1e3-", "full"),
    ("bytes=" + "9" * 40 + "-", "full"), ("bytes=" + "9" * 5000 + "-", "full"), ("bytes=5-3", "full"),
    ("bytes=99999999-", 416), ("bytes=-0", 416),
]


@pytest.mark.parametrize("rng,want", CASES, ids=[c[0] for c in CASES])
def test_every_range_answer_is_200_206_or_416_never_500(hub, rng, want):
    n = len(hub.wav)
    code, hdrs, body = get(hub, "GET", {"Range": rng})
    if want == "full":
        assert code == 200 and body == hub.wav and "Content-Range" not in hdrs
    elif want == 416:
        assert code == 416 and hdrs["Content-Range"] == f"bytes */{n}" and body == b""
    else:
        lo, hi = (0, None) if want == "all206" else want
        part = hub.wav[lo:] if hi is None else hub.wav[lo:hi + 1]
        first = lo % n
        assert code == 206 and body == part, (code, len(body))
        assert hdrs["Content-Range"] == f"bytes {first}-{first + len(part) - 1}/{n}"
        assert hdrs["Accept-Ranges"] == "bytes" and hdrs["Content-Length"] == str(len(part))


def test_head_with_a_range_answers_the_parts_headers_and_no_body(hub):
    code, hdrs, body = get(hub, "HEAD", {"Range": "bytes=0-1"})
    assert code == 206 and body == b"" and hdrs["Content-Range"] == f"bytes 0-1/{len(hub.wav)}" and hdrs["Content-Length"] == "2"
    code, hdrs, body = get(hub, "HEAD", {"Range": "bytes=99999999-"})
    assert code == 416 and body == b""


def test_an_unknown_clip_is_still_404_with_or_without_a_range(hub):
    for headers in ({}, {"Range": "bytes=0-1"}):
        assert get(hub, "GET", headers, f"/api/audio/FG1-{int(time.time() * 1000)}.wav")[0] == 404
