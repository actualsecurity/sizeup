"""Live audio, P25-ready (#986): the stream cap ranked by listeners' demand (Priority beats Normal, then the kind, then
the earlier air time; a displaced stream gets "stop"), the want set's levels, who may hear a source (the clip's gate and a
hook for role-limited sources), and per-session delivery (the push carries ids and metadata, never audio). Synthetic
data only; every id and label is made up."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request

import pytest

from sizeup.cloud import liveaudio
from sizeup.cloud.access import Identity
from sizeup.cloud.liveaudio import NORMAL, PRIORITY, Relay, Want
from tests.live_fake_station import chunk, stream
from tests.test_live_audio_hub import Clock


def relay(clock=None):
    clock = clock or Clock()
    return Relay(Want(clock=clock), clock=clock, log=lambda m: None)


def post(r, sid, label, start, kind="fm", station=""):
    key = f"{'airband' if kind == 'airband' else 'fm'}:{label}"
    s = stream(sid, label, start, [chunk(0, start)], kind)
    s["key"] = key
    return r.ingest({"v": 1, "station": station, "streams": [s]}, station)


def p25(r, sid, tg, start, station=""):
    return r.ingest({"v": 1, "station": station, "streams": [{
        "sid": sid, "kind": "p25", "key": f"p25:westchester:{tg}", "source": "x", "system": "westchester",
        "channel": "x", "talkgroup": tg, "start": start, "provisional": False, "chunks": [chunk(0, start)]}]}, station)


# -- demand ----------------------------------------------------------------------------------------------------------
def test_the_want_set_keeps_each_channels_highest_level():
    w = Want(clock=Clock())
    w.heartbeat("tab-a", "who:a@x", ["fm:FG1", "tg:307"], True, priority=["fm:FG1"])
    w.heartbeat("tab-b", "who:b@x", ["fm:FG1", "tg:307", "air:Tower"], True, priority=["tg:307"])
    assert [w.level(c) for c in ("fm:FG1", "p25:westchester:307", "airband:Tower", "fm:FG2")] == [PRIORITY, PRIORITY,
                                                                                                    NORMAL, 0]
    w.heartbeat("tab-b", "who:b@x", [], True)                     # b leaves: 307 only at a's Normal
    assert w.level("p25:westchester:307") == NORMAL and w.level("airband:Tower") == 0


def test_the_cap_on_live_want_keeps_the_priority_ones_first(monkeypatch):
    monkeypatch.setattr(liveaudio, "MAX_WANT_CHANNELS", 2)
    w = Want(clock=Clock())
    w.heartbeat("tab-a", "who:a@x", ["fm:FG1", "fm:FG2", "tg:307", "tg:308"], True, priority=["tg:308"])
    assert w.signal()["channels"] == ["fm:FG1", "p25:westchester:308"]


# -- the stream cap, ranked ------------------------------------------------------------------------------------------
def test_at_the_cap_a_priority_stream_displaces_a_normal_one_which_gets_stop(monkeypatch):
    monkeypatch.setattr(liveaudio, "MAX_STREAMS", 2)
    r = relay()
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1", "fm:FG2", "tg:307"], True)
    r.want.heartbeat("tab-b", "who:b@x", ["tg:307"], True, priority=["tg:307"])
    t = 1_800_000_000.0
    post(r, "FG1-1", "FG1", t)
    post(r, "FG2-1", "FG2", t + 1)
    got = p25(r, "c1-t0", 307, t + 2)                                       # Priority (b's): room is made
    assert got["took"] == 1 and got["stop"] == ["FG2-1"]                    # the weakest: the later Normal one
    assert r.streams["FG2-1"].end == {"outcome": "lost", "clips": []} and not r.streams["FG2-1"].chunks
    assert "FG2-1" in r.refused and r.counts["displaced"] == 1
    assert post(r, "FG2-1", "FG2", t + 1)["stop"] == ["FG2-1"]             # its later chunks: stop again


def test_at_the_cap_normal_demand_ranks_by_kind_then_air_time(monkeypatch):
    monkeypatch.setattr(liveaudio, "MAX_STREAMS", 2)
    r = relay()
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1", "fm:FG2", "fm:South 2", "air:Tower"], True)
    t = 1_800_000_000.0
    post(r, "Tower-1", "Tower", t, kind="airband")
    post(r, "FG1-1", "FG1", t + 1)
    got = post(r, "South2-1", "South 2", t + 2, kind="paging")             # paging beats airband
    assert got["took"] == 1 and got["stop"] == ["Tower-1"]
    got = post(r, "FG2-1", "FG2", t + 3)                                   # FM vs FM and paging: FIFO, it waits out
    assert got["took"] == 0 and got["dropped"] == {"streams_cap": 1} and got["stop"] == ["FG2-1"]
    assert set(x.sid for x in r.streams.values() if x.end is None) == {"FG1-1", "South2-1"}


def test_a_stream_displaced_by_another_stations_gets_stop_in_its_own_next_answer(monkeypatch):
    monkeypatch.setattr(liveaudio, "MAX_STREAMS", 1)
    r = relay()
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1", "tg:307"], True, priority=["tg:307"])
    t = 1_800_000_000.0
    post(r, "FG1-1", "FG1", t, station="st-a")
    got = p25(r, "c1-t0", 307, t + 1, station="st-b")
    assert got["took"] == 1 and "stop" not in got                          # (st-b's answer: not its stream)
    assert post(r, "FG1-1", "FG1", t, station="st-a")["stop"] == ["FG1-1"]


def test_many_p25_talkgroups_at_once_fit_the_default_cap():
    r = relay()
    tgs = list(range(300, 300 + liveaudio.MAX_STREAMS))
    r.want.heartbeat("tab-a", "who:a@x", [f"tg:{tg}" for tg in tgs], True)
    t = 1_800_000_000.0
    for k, tg in enumerate(tgs):
        assert p25(r, f"c{tg}-t0", tg, t + k * 0.1)["took"] == 1
    assert liveaudio.MAX_STREAMS >= 16 and liveaudio.TOTAL_BYTES >= 16 * 1024 * 1024


# -- per session: the push carries metadata, never audio ------------------------------------------------------------
def test_the_push_carries_ids_and_metadata_only():
    r = relay()
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1"], True)
    post(r, "FG1-1", "FG1", 1_800_000_000.0)
    [s] = r.state()["streams"]
    assert set(s) <= {"sid", "kind", "source", "system", "channel", "talkgroup", "start", "provisional", "emergency",
                      "ended", "service", "ours", "closed"}
    assert "data" not in json.dumps(r.state()) and "chunks" not in json.dumps(r.state())


# -- who may hear a source ------------------------------------------------------------------------------------------
class Access:
    def identify(self, headers):
        e = headers.get("X-Test-User")
        return Identity(email=e) if e else None


@pytest.fixture
def served(tmp_path):
    from sizeup.cad.api import CadApi
    from sizeup.web.server import WebServer
    from tests.test_cad import make_cad
    from tests.test_roles import people
    cad = make_cad(tmp_path)
    people(cad)
    r = relay(Clock(time.time()))
    r.clock = r.want.clock = time.time
    ws = WebServer("127.0.0.1", 0, {}, lambda: {"time": 0}, lambda cid: None, lambda iid: False, cad=CadApi(cad),
                   access=Access(), role="hub", live=r)
    threading.Thread(target=ws.serve_forever, daemon=True).start()
    yield r, f"http://127.0.0.1:{ws.httpd.server_address[1]}"
    ws.shutdown()


def call(url, who, body=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None,
                                 method="POST" if body is not None else "GET",
                                 headers={"X-Test-User": who, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if body is not None else raw)
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_a_source_the_user_may_not_hear_is_refused_in_want_and_on_get(served):
    from tests.test_roles import CASEY, VAL
    r, base = served
    r.want.may_hear = lambda who, channel: not (channel == "p25:westchester:999"
                                                and getattr(who, "email", "") == VAL)     # (a role-limited source)
    code, got = call(base + "/api/live/want", VAL, {"id": "tab-0001", "sources": ["fm:FG1", "tg:999"]})
    assert code == 200 and got["refused"] == ["tg:999"] and got["channels"] == 1
    assert r.want.signal()["channels"] == ["fm:FG1"]
    call(base + "/api/live/want", CASEY, {"id": "tab-0002", "sources": ["tg:999"]})
    p25(r, "c999-t0", 999, time.time())
    assert call(base + "/api/live/c999-t0?wait=0", VAL)[0] == 403
    assert call(base + "/api/live/c999-t0?wait=0", CASEY)[0] == 200


def test_a_viewer_hears_live_as_they_play_clips(served):
    from tests.test_roles import VAL
    r, base = served
    code, got = call(base + "/api/live/want", VAL, {"id": "tab-0003", "sources": ["fm:FG1"], "priority": ["fm:FG1"]})
    assert code == 200 and "refused" not in got and r.want.level("fm:FG1") == PRIORITY
    post(r, "FG1-9", "FG1", time.time())
    code, raw = call(base + "/api/live/FG1-9?wait=0", VAL)
    assert code == 200 and b'"seq":0' in raw
    assert call(base + "/api/live/FG1-9?wait=0", "")[0] == 401                 # not signed in


# -- C1: live_want's priority -----------------------------------------------------------------------------------------
def test_live_want_names_the_priority_channels_and_a_change_of_level_is_a_new_rev():
    clock = Clock()
    w = Want(clock=clock)
    w.heartbeat("tab-a", "who:a@x", ["fm:FG1", "tg:307"], True)
    sig = w.signal()
    assert sig["channels"] == ["fm:FG1", "p25:westchester:307"] and "priority" not in sig
    clock.t += 0.01
    w.heartbeat("tab-b", "who:b@x", ["tg:307"], True, priority=["tg:307"])     # the same channels, a new level
    sig2 = w.signal()
    assert sig2["priority"] == ["p25:westchester:307"] and sig2["channels"] == sig["channels"] and sig2["rev"] > sig["rev"]
    from tests import contracts as c
    assert c.errors("station-live-answer", {"ok": True, "live_want": sig2}) == []


# -- C2: a closed stream ------------------------------------------------------------------------------------------------
def closed(r, sid, tg, start, n=4, station=""):
    return r.ingest({"v": 1, "station": station, "streams": [{
        "sid": sid, "kind": "p25", "key": f"p25:westchester:{tg}", "source": "x", "system": "westchester", "channel": "x",
        "talkgroup": tg, "start": start, "provisional": False, "closed": True,
        "chunks": [chunk(k, start + k * 0.25) for k in range(n)]}]}, station)


def test_a_closed_stream_is_off_the_cap_refuses_chunks_and_waits_for_its_end(monkeypatch):
    monkeypatch.setattr(liveaudio, "MAX_STREAMS", 1)
    clock = Clock()
    r = relay(clock)
    r.want.heartbeat("tab-a", "who:a@x", ["tg:307", "tg:308"], True)
    t = clock.t
    assert closed(r, "c307-t0", 307, t)["took"] == 4
    assert r.state()["streams"][0]["closed"] is True
    assert p25(r, "c308-t0", 308, t + 1)["took"] == 1                       # the closed one doesn't hold the cap
    got = r.ingest({"v": 1, "station": "", "streams": [{"sid": "c307-t0", "kind": "p25", "key": "p25:westchester:307",
                    "talkgroup": 307, "start": t, "chunks": [chunk(9, t + 3)]}]})
    assert got["dropped"] == {"after_closed": 1}
    clock.t += liveaudio.IDLE_LOST_S + 5                                     # past the idle limit: still waiting
    r.want.heartbeat("tab-a", "who:a@x", ["tg:307", "tg:308"], True)
    r.sweep()
    assert r.streams["c307-t0"].end is None
    r.ingest({"v": 1, "station": "", "streams": [{"sid": "c307-t0", "kind": "p25", "key": "p25:westchester:307",
              "talkgroup": 307, "start": t, "chunks": [],
              "end": {"outcome": "clip", "clips": [{"id": "c307-t0", "offset_s": 0.0, "dur_s": 1.0}]}}]})
    assert r.streams["c307-t0"].end["outcome"] == "clip"


def test_a_closed_stream_without_its_end_ends_lost_after_the_hold():
    clock = Clock()
    r = relay(clock)
    r.want.heartbeat("tab-a", "who:a@x", ["tg:307"], True)
    closed(r, "c307-t0", 307, clock.t)
    clock.t += liveaudio.CLOSED_HOLD_S + 1
    r.want.heartbeat("tab-a", "who:a@x", ["tg:307"], True)
    r.sweep()
    assert r.streams["c307-t0"].end == {"outcome": "lost", "clips": []}


def test_a_closed_streams_listener_hears_it_whole_then_closed_and_the_answer_ends():
    r = relay(Clock(time.time()))
    r.clock = r.want.clock = time.time
    r.want.heartbeat("tab-a", "who:a@x", ["tg:307"], True)
    closed(r, "c307-t0", 307, time.time(), n=3)
    got: list = []
    t = threading.Thread(target=lambda: got.extend(r.listen("c307-t0", 0, wait=True, max_s=10)))
    t.start()
    time.sleep(0.3)
    msgs = [json.loads(x) for x in b"".join(got).splitlines() if x.strip()]
    assert [m["seq"] for m in msgs if "seq" in m] == [0, 1, 2] and msgs[-1] == {"closed": True}
    t.join(2)
    assert not t.is_alive()                                     # the answer ends there: its listener slot is free
    r.ingest({"v": 1, "station": "", "streams": [{"sid": "c307-t0", "kind": "p25", "key": "p25:westchester:307",
              "talkgroup": 307, "start": time.time(), "chunks": [], "end": {"outcome": "dropped", "clips": []}}]})
    msgs = [json.loads(x) for x in b"".join(r.listen("c307-t0", 0, wait=True, max_s=5)).splitlines() if x.strip()]
    assert msgs[-1] == {"end": {"outcome": "dropped", "clips": []}}


def test_priority_is_always_within_channels_and_every_answer_is_the_contracts(monkeypatch):
    """#1037: live_want.priority is a subset of channels (the schema says so; it can't check it): even when the cap on
    channels cuts a Priority one. Closed streams' posts are the station's contract too."""
    from tests import contracts as c
    monkeypatch.setattr(liveaudio, "MAX_WANT_CHANNELS", 2)
    r = relay()
    r.want.heartbeat("tab-a", "who:a@x", ["tg:301", "tg:302", "tg:303", "fm:FG1"], True,
                     priority=["tg:301", "tg:302", "tg:303"])
    sig = r.want.signal()
    assert set(sig["priority"]) <= set(sig["channels"]) and len(sig["channels"]) == 2
    t = 1_800_000_000.0
    post_ = {"v": 1, "station": "", "streams": [{
        "sid": "c301-t0", "kind": "p25", "key": "p25:westchester:301", "source": "x", "system": "westchester",
        "channel": "x", "talkgroup": 301, "start": t, "provisional": False, "closed": True, "chunks": [chunk(0, t)]}]}
    assert c.errors("station-live", post_) == []
    for ans in (r.ingest(post_), p25(r, "c302-t0", 302, t), closed(r, "c303-t0", 303, t)):
        full = {**ans, "live_want": r.want.signal()}
        assert c.errors("station-live-answer", full) == [], c.errors("station-live-answer", full)
        assert c.undeclared("station-live-answer", full) == []


# -- the counters (#1027): each new event under its own reason, never "other" --------------------------------------------
def test_displaced_after_closed_closed_lost_and_denied_each_count_under_their_own_reason(monkeypatch):
    monkeypatch.setattr(liveaudio, "MAX_STREAMS", 2)
    clock = Clock()
    lines: list[str] = []
    r = Relay(Want(clock=clock), clock=clock, log=lines.append)
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1", "fm:FG2", "tg:307", "tg:308"], True)
    r.want.heartbeat("tab-b", "who:b@x", ["tg:307"], True, priority=["tg:307"])
    t = clock.t
    post(r, "FG1-1", "FG1", t, station="st-a")
    post(r, "FG2-1", "FG2", t + 1, station="st-b")
    p25(r, "c1-t0", 307, t + 2, station="st-a")                             # displaces st-b's FG2-1 (Priority)
    assert post(r, "FG2-1", "FG2", t + 1, station="st-b")["stop"] == ["FG2-1"]
    monkeypatch.setattr(liveaudio, "MAX_STREAMS", 3)                       # (room for the closed one)
    assert closed(r, "c308-t0", 308, t + 3, station="st-a")["took"] == 4
    got = r.ingest({"v": 1, "station": "st-a", "streams": [{"sid": "c308-t0", "kind": "p25", "key": "p25:westchester:308",
                    "talkgroup": 308, "start": t + 3, "chunks": [chunk(9, t + 6)]}]}, "st-a")
    assert got["dropped"] == {"after_closed": 1} and "stop" not in got   # (its end is still to come: never told to stop)
    clock.t += liveaudio.CLOSED_HOLD_S + 1
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1", "tg:307", "tg:308"], True)
    r.sweep()
    r.denied("want", 2)
    r.denied("get", station="st-a")
    tot = r.stats.totals()
    a, b, hub = tot["st-a"], tot["st-b"], tot["hub"]
    assert b["displaced"] == 1 and b["end_lost"] >= 1
    assert b["stop_displaced"] == 1 and b["drop_displaced"] == 1 and b["stop_other"] == 0 and b["drop_other"] == 0
    assert a["closed"] == 1 and a["drop_after_closed"] == 1 and a["closed_lost"] == 1 and a["drop_other"] == 0
    assert a["denied_get"] == 1 and hub["denied_want"] == 2
    assert {"displaced", "after_closed"} <= set(liveaudio.DROP_KEYS)
    line = r.live_line(3600)
    assert "stop[displaced=1]" in line and "drop[after_closed=1]" in line and "closed_lost=1" in line
    assert any("stream displaced sid=FG2-1" in x for x in lines) and any("closed stream never ended" in x for x in lines)
    assert all("who:" not in x for x in lines)


# -- #1035 review -------------------------------------------------------------------------------------------------------
def test_a_stream_closed_in_its_first_post_skips_the_cap(monkeypatch):
    monkeypatch.setattr(liveaudio, "MAX_STREAMS", 1)
    r = relay()
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1", "tg:307", "tg:308"], True)
    r.want.heartbeat("tab-b", "who:b@x", ["tg:308"], True, priority=["tg:308"])
    t = 1_800_000_000.0
    post(r, "FG1-1", "FG1", t)
    got = closed(r, "c307-t0", 307, t + 1)                                   # Normal: not refused at the cap
    assert got["took"] == 4 and "stop" not in got
    got = closed(r, "c308-t0", 308, t + 2)                                   # Priority: displaces nobody
    assert got["took"] == 4 and "stop" not in got
    assert r.streams["FG1-1"].end is None and r.counts.get("displaced", 0) == 0


def test_on_a_tie_of_level_and_kind_the_active_stream_stays_whatever_the_air_times(monkeypatch):
    """Two stations' clocks: a newcomer whose `start` is earlier (skew) never takes the place of one being heard."""
    monkeypatch.setattr(liveaudio, "MAX_STREAMS", 1)
    r = relay()
    r.want.heartbeat("tab-a", "who:a@x", ["tg:307", "tg:308"], True)
    t = 1_800_000_000.0
    p25(r, "c307-t0", 307, t, station="st-a")
    got = p25(r, "c308-t0", 308, t - 5, station="st-b")                     # earlier by its station's clock
    assert got["took"] == 0 and got["stop"] == ["c308-t0"] and got["dropped"] == {"streams_cap": 1}
    assert r.streams["c307-t0"].end is None and "stop" not in p25(r, "c307-t0", 307, t, station="st-a")


def test_pending_stops_for_another_station_are_bounded_the_oldest_going_first(monkeypatch):
    monkeypatch.setattr(liveaudio, "MAX_STREAMS", 6)
    monkeypatch.setattr(liveaudio, "MAX_STOP", 3)
    r = relay()
    tgs = list(range(300, 306))
    fgs = [f"FG{k}" for k in range(1, 7)]
    r.want.heartbeat("tab-a", "who:a@x", [f"tg:{tg}" for tg in tgs], True)
    r.want.heartbeat("tab-c", "who:c@x", [f"fm:{x}" for x in fgs], True, priority=[f"fm:{x}" for x in fgs])
    t = 1_800_000_000.0
    for k, tg in enumerate(tgs):
        p25(r, f"c{tg}-t0", tg, t + k, station="st-a")
    for k, fg in enumerate(fgs):                                            # st-b's Priority ones displace them all
        post(r, f"{fg}-1", fg, t + 10 + k, station="st-b")
    assert r.counts["displaced"] == 6
    assert r.pending_stop["st-a"] == ["c302-t0", "c301-t0", "c300-t0"]     # (displaced latest first: the 3 newest kept)


def test_at_most_max_closed_are_held_the_oldest_ending_lost(monkeypatch):
    monkeypatch.setattr(liveaudio, "MAX_CLOSED", 2)
    clock = Clock()
    r = relay(clock)
    r.want.heartbeat("tab-a", "who:a@x", ["tg:307", "tg:308", "tg:309"], True)
    for k, tg in enumerate((307, 308, 309)):
        closed(r, f"c{tg}-t0", tg, clock.t + k, station="st-a")
        clock.t += 1
    assert r.streams["c307-t0"].end == {"outcome": "lost", "clips": []}
    assert r.streams["c308-t0"].end is None and r.streams["c309-t0"].end is None
    assert r.stats.totals()["st-a"]["closed_lost"] == 1
    assert liveaudio.CLOSED_HOLD_S == 180


def test_closed_streams_never_push_out_an_active_one(monkeypatch):
    """Held full (MAX_HELD) of closed and ended streams: a new active one takes the oldest ended one's place, then the
    oldest closed one's; past TOTAL_BYTES the ended and closed ones' audio goes before an active one's."""
    monkeypatch.setattr(liveaudio, "MAX_HELD", 3)
    clock = Clock()
    r = relay(clock)
    r.want.heartbeat("tab-a", "who:a@x", ["tg:307", "tg:308", "tg:309", "tg:310", "tg:311", "tg:312"], True)
    t = clock.t
    closed(r, "c307-t0", 307, t)
    closed(r, "c308-t0", 308, t + 1)
    p25(r, "c309-t0", 309, t + 2)
    assert p25(r, "c310-t0", 310, t + 3)["took"] == 1                       # the oldest closed one makes room
    assert "c307-t0" not in r.streams and "c308-t0" in r.streams
    assert p25(r, "c311-t0", 311, t + 4)["took"] == 1                       # then the next closed one
    assert set(r.streams) == {"c309-t0", "c310-t0", "c311-t0"}
    got = p25(r, "c312-t0", 312, t + 5)                                     # all active: refused, none pushed out
    assert got["took"] == 0 and got["dropped"] == {"streams_cap": 1}
    assert set(r.streams) == {"c309-t0", "c310-t0", "c311-t0"}


def test_past_total_bytes_closed_audio_goes_before_active_audio(monkeypatch):
    clock = Clock()
    r = relay(clock)
    r.want.heartbeat("tab-a", "who:a@x", ["tg:307", "tg:308"], True)
    t = clock.t
    p25(r, "c307-t0", 307, t - 100)                                         # the active one is the older
    closed(r, "c308-t0", 308, t, n=8)
    monkeypatch.setattr(liveaudio, "TOTAL_BYTES", r.total - 1)
    with r.cond:
        r._trim_total()
    assert len(r.streams["c307-t0"].chunks) == 1 and len(r.streams["c308-t0"].chunks) == 7


def emergency(r, sid, tg, start, station=""):
    return r.ingest({"v": 1, "station": station, "streams": [{
        "sid": sid, "kind": "p25", "key": f"p25:westchester:{tg}", "source": "x", "system": "westchester",
        "channel": "x", "talkgroup": tg, "start": start, "provisional": False, "emergency": True,
        "chunks": [chunk(0, start)]}]}, station)


def test_an_emergency_on_a_wanted_channel_ranks_as_priority_at_the_cap(monkeypatch):
    """The admin: "emergency = priority when its on a talkgroup freq or channel we are listening to". At Normal it
    displaces a Normal stream; against a Priority one it ties, and the active one stays."""
    monkeypatch.setattr(liveaudio, "MAX_STREAMS", 1)
    r = relay()
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1", "tg:307", "tg:308"], True)
    t = 1_800_000_000.0
    post(r, "FG1-1", "FG1", t)
    got = emergency(r, "c307-t0", 307, t + 1)                               # Normal-wanted, emergency: room is made
    assert got["took"] == 1 and got["stop"] == ["FG1-1"]
    r2 = relay()
    r2.want.heartbeat("tab-a", "who:a@x", ["fm:FG1", "tg:307"], True, priority=["fm:FG1"])
    post(r2, "FG1-1", "FG1", t)
    got = emergency(r2, "c307-t0", 307, t - 5)                              # vs Priority: a tie, the active one stays
    assert got["took"] == 0 and got["stop"] == ["c307-t0"] and r2.streams["FG1-1"].end is None
    r3 = relay()                                                            # (without the flag: Normal, refused)
    r3.want.heartbeat("tab-a", "who:a@x", ["fm:FG1", "tg:307"], True)
    post(r3, "FG1-1", "FG1", t)
    assert p25(r3, "c307-t0", 307, t + 1)["took"] == 0


def test_an_emergency_on_a_channel_nobody_wants_is_refused_as_unwanted():
    r = relay()
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1"], True)
    got = emergency(r, "c307-t0", 307, 1_800_000_000.0, station="st-a")
    assert got["took"] == 0 and got["dropped"] == {"unwanted": 1} and got["stop"] == ["c307-t0"]
    assert "c307-t0" not in r.streams
    tot = r.stats.totals()["st-a"]
    assert tot["drop_unwanted"] == 1 and tot["stop_unwanted"] == 1 and tot["created"] == 0


def test_held_full_an_ended_stream_makes_room_before_a_closed_one(monkeypatch):
    monkeypatch.setattr(liveaudio, "MAX_HELD", 3)
    clock = Clock()
    r = relay(clock)
    r.want.heartbeat("tab-a", "who:a@x", ["tg:307", "tg:308", "tg:309", "tg:310"], True)
    t = clock.t
    closed(r, "c307-t0", 307, t)                                            # the oldest: closed
    p25(r, "c308-t0", 308, t + 1)
    r.ingest({"v": 1, "station": "", "streams": [{"sid": "c308-t0", "kind": "p25", "key": "p25:westchester:308",
              "talkgroup": 308, "start": t + 1, "chunks": [],
              "end": {"outcome": "clip", "clips": [{"id": "c308-t0", "offset_s": 0.0, "dur_s": 1.0}]}}]})
    p25(r, "c309-t0", 309, t + 2)
    assert p25(r, "c310-t0", 310, t + 3)["took"] == 1
    assert set(r.streams) == {"c307-t0", "c309-t0", "c310-t0"} and r.streams["c307-t0"].end is None


@pytest.mark.parametrize("how", ["station", "hold"])
def test_a_get_after_a_closed_stream_ended_lost_hears_it_whole_then_closed(how):
    """#1045 review R1: closed, then lost (the station's lost end, or the hub's hold ran out); a GET that starts only then
    (a queued player) gets every chunk and {"closed": true}, never {"end": lost} (a gap: its clip's last 0.5 s again)."""
    clock = Clock()
    r = relay(clock)
    r.want.heartbeat("tab-a", "who:a@x", ["tg:307"], True)
    closed(r, "c307-t0", 307, clock.t, n=3)
    if how == "station":
        r.ingest({"v": 1, "station": "", "streams": [{"sid": "c307-t0", "kind": "p25", "key": "p25:westchester:307",
                  "talkgroup": 307, "start": clock.t, "chunks": [], "end": {"outcome": "lost", "clips": []}}]})
    else:
        clock.t += liveaudio.CLOSED_HOLD_S + 1
        r.want.heartbeat("tab-a", "who:a@x", ["tg:307"], True)
        r.sweep()
    assert r.streams["c307-t0"].end == {"outcome": "lost", "clips": []}
    msgs = [json.loads(x) for x in b"".join(r.listen("c307-t0", 0, wait=True, max_s=2)).splitlines() if x.strip()]
    assert [m["seq"] for m in msgs if "seq" in m] == [0, 1, 2]
    assert msgs[-1] == {"closed": True} and not any("end" in m for m in msgs), msgs


def test_a_stream_that_was_never_closed_still_ends_lost():
    clock = Clock()
    r = relay(clock)
    r.want.heartbeat("tab-a", "who:a@x", ["tg:308"], True)
    p25(r, "c308-t0", 308, clock.t)
    r.ingest({"v": 1, "station": "", "streams": [{"sid": "c308-t0", "kind": "p25", "key": "p25:westchester:308",
              "talkgroup": 308, "start": clock.t, "chunks": [], "end": {"outcome": "lost", "clips": []}}]})
    msgs = [json.loads(x) for x in b"".join(r.listen("c308-t0", 0, wait=True, max_s=2)).splitlines() if x.strip()]
    assert msgs[-1] == {"end": {"outcome": "lost", "clips": []}}


def test_the_contracts_talkgroup_is_taken_and_passed_through_to_the_push():
    """#1045's station-live `talkgroup` (optional, integer >= 0): its valid vector, made a P25 stream, is the contract's
    and the hub takes it, the push's row carrying the talkgroup; the invalid vector is refused by the contract."""
    from tests import contracts as c
    vecs = dict(c.vectors("station-live", "valid"))
    body = json.loads(json.dumps(vecs["talkgroup-p25.json"]))
    s = body["streams"][0]
    s.update({"kind": "p25", "key": "p25:westchester:101", "system": "westchester", "channel": "PD Main",
              "sid": "c101-t0", "provisional": False})
    assert s["talkgroup"] == 101 and c.errors("station-live", body) == []
    assert c.errors("station-live", dict(c.vectors("station-live", "invalid"))["talkgroup-not-integer.json"])
    clock = Clock(s["start"])
    r = relay(clock)
    r.want.heartbeat("tab-a", "who:a@x", ["p25:westchester:101"], True)
    got = r.ingest(body)
    assert got["took"] == 1, got
    row = next(x for x in r.state()["streams"] if x["sid"] == "c101-t0")
    assert row["talkgroup"] == 101 and row["system"] == "westchester"


@pytest.mark.parametrize("how", ["freed", "trimmed"])
def test_a_closed_stream_whose_ring_went_answers_lost_not_closed(how, monkeypatch):
    """#1056 review: closed, then its ring went (nobody wanted the channel past the grace: the sweep ended it lost and
    freed it; or the total cap trimmed it) before a GET from seq 4 (a paused player resuming): its audio is not all
    there, so the answer is the lost end (a gap: its clip from where live stopped), never "closed"."""
    clock = Clock()
    r = relay(clock)
    r.want.heartbeat("tab-a", "who:a@x", ["tg:307"], True)
    closed(r, "c307-t0", 307, clock.t, n=8)
    if how == "freed":
        r.want.heartbeat("tab-a", "who:a@x", [], True)            # the only listener paused
        clock.t += liveaudio.WANT_GRACE_S + 1
        r.sweep()
        assert not r.streams["c307-t0"].chunks
    else:
        monkeypatch.setattr(liveaudio, "TOTAL_BYTES", 0)
        with r.cond:
            r._trim_total()
        assert not r.streams["c307-t0"].chunks
        r.ingest({"v": 1, "station": "", "streams": [{"sid": "c307-t0", "kind": "p25", "key": "p25:westchester:307",
                  "talkgroup": 307, "start": clock.t, "chunks": [], "end": {"outcome": "lost", "clips": []}}]})
    assert r.streams["c307-t0"].end == {"outcome": "lost", "clips": []}
    msgs = [json.loads(x) for x in b"".join(r.listen("c307-t0", 4, wait=True, max_s=2)).splitlines() if x.strip()]
    assert msgs[-1] == {"end": {"outcome": "lost", "clips": []}} and {"closed": True} not in msgs, msgs


def test_a_closed_then_lost_stream_trimmed_only_before_the_gets_seq_is_still_whole(monkeypatch):
    """Its front trimmed (seq 0-3 gone), a GET from seq 4 still gets all it asked for: closed."""
    clock = Clock()
    r = relay(clock)
    r.want.heartbeat("tab-a", "who:a@x", ["tg:307"], True)
    closed(r, "c307-t0", 307, clock.t, n=8)
    with r.cond:
        for _ in range(4):
            r._pop(r.streams["c307-t0"])
    r.ingest({"v": 1, "station": "", "streams": [{"sid": "c307-t0", "kind": "p25", "key": "p25:westchester:307",
              "talkgroup": 307, "start": clock.t, "chunks": [], "end": {"outcome": "lost", "clips": []}}]})
    msgs = [json.loads(x) for x in b"".join(r.listen("c307-t0", 4, wait=True, max_s=2)).splitlines() if x.strip()]
    assert [m["seq"] for m in msgs if "seq" in m] == [4, 5, 6, 7] and msgs[-1] == {"closed": True}
    msgs = [json.loads(x) for x in b"".join(r.listen("c307-t0", 0, wait=True, max_s=2)).splitlines() if x.strip()]
    assert msgs[-1] == {"end": {"outcome": "lost", "clips": []}}       # from 0: its front is gone, a gap


def test_a_closed_stream_trimmed_before_its_end_answers_lost_not_closed(monkeypatch):
    """#1056 review: closed, its end still pending, its ring trimmed to nothing: a fresh GET gets the lost end (its clip
    from where live stopped), never "closed" (the clip taken as heard, the transmission never played)."""
    clock = Clock()
    r = relay(clock)
    r.want.heartbeat("tab-a", "who:a@x", ["tg:307"], True)
    closed(r, "c307-t0", 307, clock.t, n=8)
    monkeypatch.setattr(liveaudio, "TOTAL_BYTES", 0)
    with r.cond:
        r._trim_total()
    st = r.streams["c307-t0"]
    assert not st.chunks and st.closed and st.end is None
    msgs = [json.loads(x) for x in b"".join(r.listen("c307-t0", 4, wait=True, max_s=2)).splitlines() if x.strip()]
    assert msgs[-1] == {"end": {"outcome": "lost", "clips": []}} and {"closed": True} not in msgs, msgs
