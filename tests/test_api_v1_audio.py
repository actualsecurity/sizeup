"""Radio recordings on /api/v1 (#564, sizeup/api/v1/audio.py): the channels a person may play, a channel's newest
transmissions, a clip's audio, and the rules that refuse one. Everything is invented."""
from __future__ import annotations

import io
import json
import socket
import struct
import threading
import time
import urllib.request
import wave

import numpy as np
import pytest
from jsonschema import Draft202012Validator

from sizeup import sourcekeys
from sizeup.api.v1 import audio, limits as v1_limits
from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import DOWNLOADS_PER_DEVICE, Limits
from sizeup.api.v1.switches import Switches
from sizeup.cad.api import CadApi
from sizeup.cloud.hub import HubApp
from sizeup.cloud import liveaudio
from tests import openapi_spec as oas
from tests.test_api_v1 import serve
from tests.test_cloud import hub_cfg
from tests.test_api_v1_reads import DOC, TICK, hdr, resolver, seed
from tests.test_settings import post

COUNTY = sourcekeys.COUNTY


def tg(n, system=COUNTY, **kw):
    return {"source": f"p25:{system}:{n}", "tg": n, "system": system, "name": f"Example Talkgroup {n}",
            "group": "Example County Fire", "service": "fire", "record": True, "encrypted": False, "tier": "record", **kw}


# (channel key, the station's row or None, the hub's Record for an FM channel)
PLAYABLE = ("fm:Example Fire", f"p25:{COUNTY}:65001", "p25:example:65010")
REFUSED = {"encrypted": f"p25:{COUNTY}:65002", "record off": f"p25:{COUNTY}:65003", "tier off": "p25:example:65004",
           "activity only": "p25:example:65005", "not listed": f"p25:{COUNTY}:65006", "record off, FM": "fm:Example Off",
           "record off, no tier": f"p25:{COUNTY}:65007"}      # a county talkgroup on the hub: only Record says no
ROWS = [tg(65001), tg(65002, encrypted=True), tg(65003, record=False, tier="off"), tg(65004, "example", tier="off"),
        tg(65005, "example", tier="activity"), tg(65007, record=False, tier=None), tg(65010, "example")]


def wav(samples: int = 8000) -> bytes:
    f = io.BytesIO()
    with wave.open(f, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(((np.arange(samples) * 977) % 65536 - 32768).astype("<i2").tobytes())
    return f.getvalue()


WAV = wav()


def cid_of(key: str) -> str:
    return "clip-" + key.replace(":", "-")


def add(c, key, cid, iid=None, ago=30, text="On scene, smoke showing", **kw):
    kind, _, rest = key.partition(":")
    t = {"id": cid, "start": c.clock() - ago, "end": c.clock() - ago + 4.2, "unit": "E99", "text": text, **kw}
    if kind == "p25":
        system, n = rest.split(":")
        t.update(source=f"Example Talkgroup {n}", talkgroup=int(n), system="" if system == COUNTY else system)
    else:
        t.update(source=rest, talkgroup=None)
    c.record_traffic(t)
    if iid is not None:
        c.store.db.execute("INSERT OR IGNORE INTO radio_links (traffic_id, incident_id, why) VALUES (?, ?, 'manual')",
                           (cid, iid))


@pytest.fixture
def cad(tmp_path):
    c, c.ids = seed(tmp_path)
    c.audio = {}
    for key in (*PLAYABLE, *REFUSED.values()):
        add(c, key, cid_of(key), c.ids[0])
        c.audio[cid_of(key)] = WAV
    c.source_rows = lambda: ROWS
    c.channel_record = lambda label: label != "Example Off"
    c.clip_audio = c.audio.get
    c.has_clip = lambda cid: cid in c.audio
    c.station_here = lambda: True
    return c


def v1_for(cad, limits=None, **flags):
    return V1(switches=Switches(lambda: True, lambda: {"reads": True, "media": True, **flags}), resolver=resolver,
              cad=cad, limits=limits or Limits(clock=lambda: 0.0 + next(TICK)))


def get(v1, path, query="", who="val", **h):
    """(status, the body's bytes, headers); a download is read to its end and closed."""
    status, body, _, headers = v1.respond("GET", path, query, {**(hdr(who) if who else {}), **h})
    if not isinstance(body, bytes):
        try:
            body = b"".join(body)
        finally:
            res_close = getattr(body, "close", None)
    return status, body, headers


def fetch(v1, cid, query="", **h):
    status, body, _, headers = v1.respond("GET", f"/api/v1/clips/{cid}/audio", query,
                                          {**hdr("val"), **{k.replace("_", "-"): v for k, v in h.items()}})
    if isinstance(body, bytes):
        return status, body, headers
    try:
        got = b"".join(body)
        assert len(got) == len(body)                         # the Content-Length the server sends
        return status, got, headers
    finally:
        body.close()


def conforms(obj, path, status=200):
    errs = list(Draft202012Validator(oas.response_schema(DOC, "GET", path, status)).iter_errors(obj))
    assert not errs, [e.message for e in errs][:3]


# -- the rules ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("why", sorted(REFUSED))
def test_a_refused_channel_is_not_listed_and_its_clip_is_no_clip_even_by_id(cad, why):
    v1, key = v1_for(cad), REFUSED[why]
    listed = [c["key"] for c in json.loads(get(v1, "/api/v1/channels")[1])["items"]]
    assert key not in listed
    for query in ("", "format=mulaw"):
        status, body, _ = fetch(v1, cid_of(key), query)
        assert status == 404 and json.loads(body)["error"]["code"] == "not_found"
    status, body, _ = get(v1, f"/api/v1/channels/{key.replace(' ', '%20')}/recordings")
    assert status == 404 and json.loads(body)["error"]["code"] == "no_channel"
    rows = {r["id"]: r for r in json.loads(get(v1, f"/api/v1/incidents/{cad.ids[0]}")[1])["radio"]}
    row = rows[cid_of(key)]
    assert (row["has_audio"], row["channel_key"]) == (False, None)
    assert v1.limits.downloads() == 0


@pytest.mark.parametrize("who", ["val", "jordan", "casey"])
def test_what_may_be_played_is_listed_and_played_for_every_role(cad, who):
    v1 = v1_for(cad)
    status, body, _ = get(v1, "/api/v1/channels", who=who)
    body = json.loads(body)
    assert status == 200
    conforms(body, "/api/v1/channels")
    assert sorted(c["key"] for c in body["items"]) == sorted(PLAYABLE)
    assert body["live_available"] is False and not any(c["live"] for c in body["items"])
    for key in PLAYABLE:
        assert get(v1, f"/api/v1/clips/{cid_of(key)}/audio", who=who)[:2] == (200, WAV)


def test_the_hubs_switches_are_read_at_each_request(cad):
    v1 = v1_for(cad)
    cid = cid_of("fm:Example Fire")
    assert fetch(v1, cid)[0] == 200
    cad.channel_record = lambda label: False
    assert fetch(v1, cid)[0] == 404

    def broken(label):
        raise OSError("settings")
    cad.channel_record = broken
    assert fetch(v1, cid)[0] == 404                             # a switch that can't be read is off
    cad.source_rows = lambda: []                                # no station report: no talkgroup is played
    assert fetch(v1, cid_of(f"p25:{COUNTY}:65001"))[0] == 404


@pytest.mark.parametrize("cid", ["nothing", "..", "a..b", "clip-fm-Example%20Fire.src", "%2e%2e%2fsecret"])
def test_only_a_row_of_the_radio_log_is_a_clip(cad, cid):
    cad.audio[cid] = WAV                                        # there in the store (a dispatch voice, an STT input)
    assert fetch(v1_for(cad), cid)[0] == 404


def test_an_id_with_a_space_is_percent_decoded(cad):
    add(cad, "fm:Example Fire", "Example Fire-1767225650", cad.ids[0])
    cad.audio["Example Fire-1767225650"] = WAV
    assert fetch(v1_for(cad), "Example%20Fire-1767225650")[:2] == (200, WAV)


def test_who_and_the_media_flag(cad):
    path = f"/api/v1/clips/{cid_of('fm:Example Fire')}/audio"
    paths = (path, "/api/v1/channels", "/api/v1/channels/fm:Example%20Fire/recordings")
    for p in paths:
        assert get(v1_for(cad), p, who=None)[0] == 401
        assert get(v1_for(cad, media=False), p)[0] == 404
        off = V1(switches=Switches(lambda: True), resolver=resolver, cad=cad)       # as the hub is built today
        assert get(off, p)[0] == 404
    val = cad.store.one("SELECT id FROM operators WHERE email = 'val@example.org'")["id"]
    post(cad, "users", action="deactivate", id=val)
    for p in paths:
        status, body, _ = get(v1_for(cad), p)
        assert status == 403, body


# -- what a row says ----------------------------------------------------------------------------------------------

def test_a_calls_rows_carry_their_length_channel_and_a_pages_voice(cad):
    add(cad, "fm:Example Page", "page-1", cad.ids[0], ago=5, voice_at=3.5)
    rows = {r["id"]: r for r in json.loads(get(v1_for(cad), f"/api/v1/incidents/{cad.ids[0]}")[1])["radio"]}
    r = rows[cid_of("fm:Example Fire")]
    assert (r["duration_s"], r["channel_key"], r["voice_at_s"], r["has_audio"]) == (4.2, "fm:Example Fire", None, True)
    assert rows["page-1"]["voice_at_s"] == 3.5 and rows["page-1"]["has_audio"] is False      # (no audio kept)


def test_recordings_are_one_channels_newest_first_after_since(cad):
    for n, ago in enumerate((300, 200, 100)):
        add(cad, "fm:Example Fire", f"more-{n}", ago=ago)
    v1, path = v1_for(cad), "/api/v1/channels/fm:Example%20Fire/recordings"
    status, body, headers = get(v1, path)
    body = json.loads(body)
    assert status == 200
    conforms(body, "/api/v1/channels/{key}/recordings")
    assert [r["id"] for r in body["items"]] == [cid_of("fm:Example Fire"), "more-2", "more-1", "more-0"]
    assert [r["id"] for r in json.loads(get(v1, path, "limit=2")[1])["items"]] == [cid_of("fm:Example Fire"), "more-2"]
    since = cad.clock() - 150
    assert [r["id"] for r in json.loads(get(v1, path, f"since={since:.3f}")[1])["items"]][-1] == "more-2"
    assert get(v1, path, "since=nan")[0] == 400 and get(v1, path, "limit=0")[0] == 400
    assert get(v1, path, **{"If-None-Match": headers["ETag"]})[0] == 304


def test_busy_is_who_is_on_the_air_and_unknown_with_the_station_away(cad):
    cad.live = lambda: [{"channel": "Example Fire"}]
    busy = lambda: {c["key"]: c["busy"] for c in json.loads(get(v1_for(cad), "/api/v1/channels")[1])["items"]}
    assert busy()["fm:Example Fire"] is True and busy()[f"p25:{COUNTY}:65001"] is False
    cad.station_here = lambda: False
    assert set(busy().values()) == {None}


# -- the audio ----------------------------------------------------------------------------------------------------

def test_the_whole_clip_ranges_and_the_etag(cad):
    v1, cid = v1_for(cad), cid_of("fm:Example Fire")
    status, body, h = fetch(v1, cid)
    assert (status, body, h["Accept-Ranges"], h["Cache-Control"]) == (200, WAV, "bytes", "private, max-age=86400")
    for rng, lo, hi in (("bytes=0-1", 0, 1), ("bytes=100-", 100, len(WAV) - 1), ("bytes=-10", len(WAV) - 10, len(WAV) - 1)):
        status, part, rh = fetch(v1, cid, Range=rng)
        assert (status, part, rh["Content-Range"]) == (206, WAV[lo:hi + 1], f"bytes {lo}-{hi}/{len(WAV)}"), rng
    status, body, rh = fetch(v1, cid, Range=f"bytes={len(WAV)}-")
    assert (status, body, rh["Content-Range"]) == (416, b"", f"bytes */{len(WAV)}")
    assert fetch(v1, cid, Range="bytes=2-3", If_Range=h["ETag"])[0] == 206
    assert fetch(v1, cid, Range="bytes=2-3", If_Range='"other"')[:2] == (200, WAV)
    assert fetch(v1, cid, If_None_Match=h["ETag"])[:2] == (304, b"")
    assert fetch(v1, cid, "format=mp3")[0] == 400
    assert v1.limits.downloads() == 0


@pytest.mark.parametrize("samples", [8000, 8001, 100_001])
def test_mulaw_is_half_bit_exact_seekable_and_stored_nowhere(cad, samples):
    v1, cid = v1_for(cad), cid_of("fm:Example Fire")
    cad.audio[cid] = src = wav(samples)
    kept = dict(cad.audio)
    status, body, h = fetch(v1, cid, "format=mulaw")
    assert status == 200 and h["ETag"] != fetch(v1, cid)[2]["ETag"]
    assert body[:4] == b"RIFF" and struct.unpack("<I", body[4:8])[0] == len(body) - 8
    assert struct.unpack("<HHI", body[20:28]) == (7, 1, 8000)                   # G.711 mu-law, mono, 8 kHz
    at = body.index(b"data") + 8
    assert struct.unpack("<I", body[at - 4:at])[0] == samples and len(body) == at + samples + (samples & 1)
    assert len(body) < len(src) // 2 + 64
    line = json.dumps({"codec": "pcm16_8k", "data": __import__("base64").b64encode(src[44:]).decode()},
                      separators=(",", ":")).encode() + b"\n"
    live = __import__("base64").b64decode(json.loads(liveaudio.to_mulaw(line))["data"])
    assert body[at:at + samples] == live
    for lo, hi in ((0, 9), (at - 3, at + 3), (at + 1001, len(body) - 1), (len(body) - 1, len(body) - 1)):
        assert fetch(v1, cid, "format=mulaw", Range=f"bytes={lo}-{hi}")[1] == body[lo:hi + 1], (lo, hi)
    assert cad.audio == kept


def test_a_download_holds_no_request_slot_and_has_its_own_cap(cad):
    v1 = v1_for(cad, limits=Limits(max_requests=1, clock=lambda: 0.0 + next(TICK)))
    cid = cid_of("fm:Example Fire")
    ask = lambda: v1.respond("GET", f"/api/v1/clips/{cid}/audio", "", hdr("val"))
    held = [ask() for _ in range(DOWNLOADS_PER_DEVICE)]                 # none sent yet: slow phones
    assert [r[0] for r in held] == [200] * DOWNLOADS_PER_DEVICE
    assert get(v1, "/api/v1/channels")[0] == 200                        # the one request slot is free
    status, body, _, headers = ask()
    assert status == 503 and json.loads(body)["error"]["code"] == "busy" and headers["Retry-After"] == "2"
    held[0][1].close()
    held[0][1].close()                                                  # twice: freed once
    again = ask()
    assert again[0] == 200 and v1.limits.downloads() == DOWNLOADS_PER_DEVICE
    for r in (*held[1:], again):
        r[1].close()
    assert v1.limits.downloads() == 0


def test_a_store_that_cannot_be_read_is_a_503_and_frees_the_slot(cad):
    def down(cid):
        raise OSError("s3")
    cad.clip_audio = down
    v1 = v1_for(cad)
    status, body, _ = fetch(v1, cid_of("fm:Example Fire"))
    assert status == 503 and json.loads(body)["error"]["code"] == "unavailable" and v1.limits.downloads() == 0


def test_a_download_stops_for_a_deploy_and_after_its_time(cad):
    cad.audio[cid_of("fm:Example Fire")] = wav(100_000)
    for cut in ("stop", "deadline"):
        v1 = v1_for(cad)
        body = v1.respond("GET", f"/api/v1/clips/{cid_of('fm:Example Fire')}/audio", "", hdr("val"))[1]
        pieces = iter(body)
        assert len(next(pieces)) == audio.PIECE
        if cut == "stop":
            body.stop = lambda: True
        else:
            body.deadline = 0.0
        with pytest.raises(TimeoutError):
            next(pieces)
        body.close()
        assert v1.limits.downloads() == 0


def test_over_http_a_clip_comes_whole_and_in_ranges_and_a_phone_that_leaves_frees_its_slot(cad):
    cid = cid_of("fm:Example Fire")
    cad.audio[cid] = big = wav(2_000_000)                                # 4 MB: more than the sockets buffer
    srv, url = serve(role="hub", mobile=Switches(lambda: True, lambda: {"media": True}), mobile_resolver=resolver,
                     cad=CadApi(cad))
    try:
        def call(**h):
            req = urllib.request.Request(f"{url}/api/v1/clips/{cid.replace(chr(32), chr(37) + str(20))}/audio", headers={**hdr("val"), **h})
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, dict(r.headers), r.read()
        status, headers, body = call()
        assert (status, body, headers["Content-Type"]) == (200, big, "audio/wav") and "Content-Encoding" not in headers
        assert call(Range="bytes=5-14")[::2] == (206, big[5:15])
        host, port = url[7:].split(":")
        for _ in range(DOWNLOADS_PER_DEVICE + 2):                        # each gone part way: none keeps its slot
            for attempt in range(100):
                s = socket.create_connection((host, int(port)))
                s.sendall(f"GET /api/v1/clips/{cid.replace(' ', '%20')}/audio HTTP/1.1\r\nHost: x\r\n"
                          "Authorization: Bearer tok-val\r\n\r\n".encode())
                head = s.recv(1000)
                s.close()
                if head.startswith(b"HTTP/1.1 200"):
                    break
                time.sleep(0.1)
            assert head.startswith(b"HTTP/1.1 200"), head[:60]
    finally:
        srv.shutdown()


def test_the_hub_sends_at_most_64_downloads_at_once():
    lim = Limits()
    devices = [f"d{n}" for n in range(16)]
    assert all(lim.open_download(d) for d in devices for _ in range(DOWNLOADS_PER_DEVICE))
    assert lim.downloads() == 64 and not lim.open_download("one-more")
    lim.close_download("d0")
    assert lim.open_download("one-more")


def test_a_hung_store_blocks_neither_the_other_reads_nor_a_clip_the_hub_has(cad):
    """Three fetches hang; 40 phones ask for a clip in memory while other reads go on."""
    hung, here = cid_of("fm:Example Fire"), cid_of(f"p25:{COUNTY}:65001")
    reading, go = threading.Semaphore(0), threading.Event()

    def fetched(cid):
        if cid == hung:
            reading.release()
            go.wait(20)
        return WAV
    cad.clip_audio = fetched
    cad.clip_local = lambda cid: WAV if cid == here else None
    v1 = v1_for(cad)
    got, clips, reads = [], [], []
    held = [threading.Thread(target=lambda: got.append(fetch(v1, hung)[0])) for _ in range(v1_limits.STORE_READS)]

    def phone(n):
        status, body, _, _ = v1.respond("GET", f"/api/v1/clips/{here}/audio", "", hdr("val"))
        if not isinstance(body, bytes):
            body.close()
        clips.append(status)
    try:
        for t in held:
            t.start()
        assert all(reading.acquire(timeout=5) for _ in held)
        asked = time.monotonic()
        status, body, headers = fetch(v1, hung)              # a fourth fetch: told at once
        assert status == 503 and json.loads(body)["error"]["code"] == "busy" and headers["Retry-After"] == "2"
        assert time.monotonic() - asked < 0.5
        phones = [threading.Thread(target=phone, args=(n,)) for n in range(40)]
        for t in phones:
            t.start()
        reads = [get(v1, "/api/v1/channels")[0] for _ in range(10)]
        for t in phones:
            t.join(20)
        assert reads == [200] * 10
        # (one device for them all here: 4 downloads at once is its cap, so each closes at once)
        assert clips.count(200) >= 1 and len(clips) == 40
        assert [fetch(v1, here)[0] for _ in range(40)] == [200] * 40
    finally:
        go.set()
        for t in held:
            t.join(10)
    assert got == [200] * len(held) and v1.limits.downloads() == 0 and fetch(v1, hung)[0] == 200


def started(v1, cid):
    """A download with its first piece read: (the body, the rest of it)."""
    status, body, _, _ = v1.respond("GET", f"/api/v1/clips/{cid}/audio", "", hdr("val"))
    assert status == 200
    pieces = iter(body)
    next(pieces)
    return body, pieces


@pytest.mark.parametrize("off", ["record", "media"])
def test_a_download_is_cut_when_its_channel_or_the_switch_goes_off(cad, monkeypatch, off):
    monkeypatch.setattr(audio, "RECHECK_S", 0.0)
    cid = cid_of("fm:Example Fire")
    cad.audio[cid] = wav(100_000)
    flags = {"reads": True, "media": True}
    v1 = V1(switches=Switches(lambda: True, lambda: flags), resolver=resolver, cad=cad,
            limits=Limits(clock=lambda: 0.0 + next(TICK)))
    body, pieces = started(v1, cid)
    next(pieces)                                             # nothing changed: it goes on
    if off == "record":
        cad.channel_record = lambda label: False
    else:
        flags["media"] = False
    with pytest.raises(TimeoutError):
        next(pieces)
    body.close()
    assert v1.limits.downloads() == 0


@pytest.mark.parametrize("key", ["fm:No Such Channel", "air:Example Fire", "fm:", "other:Example Fire"])
def test_a_label_that_is_no_channel_has_no_recordings(cad, key):
    status, body, _ = get(v1_for(cad), f"/api/v1/channels/{key.replace(' ', '%20')}/recordings")
    assert status == 404 and json.loads(body)["error"]["code"] in ("no_channel", "not_found")


def test_a_channel_with_nothing_new_is_an_empty_list(cad):
    status, body, _ = get(v1_for(cad), "/api/v1/channels/fm:Example%20Fire/recordings", f"since={cad.clock() + 1:.3f}")
    assert status == 200 and json.loads(body)["items"] == []


# -- a phone that stops reading, over a real socket ---------------------------------------------------------------

BIG = wav(2_000_000)                                                  # 4 MB: more than the sockets buffer


@pytest.fixture
def stalled(cad, monkeypatch):
    """A server, and a phone that asked for BIG and has read only the first bytes: (the server, its socket, the bytes,
    an event set when the download's body is closed)."""
    cad.audio[cid_of("fm:Example Fire")] = BIG
    closed, old = threading.Event(), audio.Download.close

    def close(self):
        old(self)
        closed.set()
    monkeypatch.setattr(audio.Download, "close", close)
    srv, url = serve(role="hub", mobile=Switches(lambda: True, lambda: {"media": True}), mobile_resolver=resolver,
                     cad=CadApi(cad))
    s = socket.socket()

    def ask():
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        s.settimeout(20)
        s.connect(("127.0.0.1", srv.httpd.server_address[1]))
        path = f"/api/v1/clips/{cid_of('fm:Example Fire').replace(' ', '%20')}/audio"
        s.sendall(f"GET {path} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer tok-val\r\n\r\n".encode())
        first = s.recv(1000)
        assert first.startswith(b"HTTP/1.1 200")
        return first
    try:
        yield srv, s, ask, closed
    finally:
        s.close()
        srv.shutdown()


def rest_of(s) -> int:
    n = 0
    try:
        while (b := s.recv(65536)):
            n += len(b)
    except OSError:
        pass
    return n


def test_a_stalled_download_is_not_in_flight_for_a_deploy(stalled):
    srv, _, ask, closed = stalled
    ask()
    assert srv.gate.wait_idle(2) and not closed.is_set()


def test_a_draining_server_cuts_a_download_part_way(stalled):
    srv, s, ask, closed = stalled
    first = ask()
    srv.gate.draining.set()
    assert len(first) + rest_of(s) < len(BIG) and closed.wait(5)


def test_a_download_has_its_own_long_write_timeout(stalled, monkeypatch):
    assert audio.Download.write_timeout >= 60
    monkeypatch.setattr(audio.Download, "write_timeout", 0.3)       # the server sets it on the socket: a phone that
    _, _, ask, closed = stalled                                     # takes nothing is dropped after it
    ask()
    assert closed.wait(8)


# -- the hub's wiring ---------------------------------------------------------------------------------------------

def test_the_hub_serves_its_store_by_its_own_switches(tmp_path):
    app = HubApp(hub_cfg(tmp_path), log=lambda m: None)
    c = app.cad
    app.audio.put("hub-clip", WAV, channel="Example Fire", at=c.clock())
    add(c, "fm:Example Fire", "hub-clip")
    v1 = v1_for(c)
    post(c, "users", action="add", name="Val", email="val@example.org", role="viewer")
    assert fetch(v1, "hub-clip")[:2] == (200, WAV)
    assert c.station_here() is False                                      # no station has posted
    app.channel_pref = lambda key: {"record": False}
    assert fetch(v1, "hub-clip")[0] == 404

    def down(aid, strict=False):
        assert strict
        raise OSError("s3")
    app.channel_pref = lambda key: {"record": True}
    app.audio.get = down
    assert fetch(v1, "hub-clip")[0] == 200                               # in memory: the store is not asked
    app.cad.clip_local = lambda cid: None
    assert fetch(v1, "hub-clip")[0] == 503


@pytest.mark.parametrize("switch", [lambda app: app.set_talkgroup(65001, record=False),
                                    lambda app: app.set_talkgroup_group("Example County Fire", record=False)],
                         ids=["one talkgroup", "its group"])
def test_after_a_restart_with_the_station_away_the_kept_rows_decide_and_off_holds(tmp_path, switch):
    """#1248: the rows the hub kept are what says a talkgroup may be played."""
    start = lambda: HubApp(hub_cfg(tmp_path), log=lambda m: None)         # noqa: E731
    key, cid, other = f"p25:{COUNTY}:65001", "kept-clip", f"p25:example:65010"
    app = start()
    app.hub._state(json.dumps({"at": 0, "status": {"id": "st", "talkgroups": [
        tg(65001), tg(65010, "example", group="Example Works")]}}).encode())
    for k, c in ((key, cid), (other, "other-clip")):
        app.audio.put(c, WAV, channel="Example", at=app.cad.clock())
        add(app.cad, k, c)

    def heard(app, k, c):
        v1 = v1_for(app.cad)
        listed = [x["key"] for x in json.loads(get(v1, "/api/v1/channels")[1])["items"]]
        return (k in listed, get(v1, f"/api/v1/channels/{k}/recordings")[0], fetch(v1, c)[0])

    app = start()
    assert not app.hub.connected() and not app.hub.talkgroups_reported
    assert heard(app, key, cid) == heard(app, other, "other-clip") == (True, 200, 200)
    assert "back" in switch(app)
    assert heard(app, key, cid) == (False, 404, 404)
    again = start()
    assert heard(again, key, cid) == (False, 404, 404) and heard(again, other, "other-clip") == (True, 200, 200)
