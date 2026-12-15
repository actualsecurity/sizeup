"""Live audio from the key-up (#986), the hub's side (sizeup/cloud/liveaudio.py, its routes in sizeup/cloud/hub.py and
sizeup/web/server.py): demand first (no listener wanting a channel: no want signal, its chunks dropped, nothing
relayed), the want signal (in every answer, its rev only going up, even across a new hub process), the ring's bounds
and cleanup, Record off never relayed, the stream endpoint's gate (401 / 403 / 429) and that live chunks never reach a
store, a row or speech-to-text. Synthetic tones only; every id and label is made up."""

from __future__ import annotations

import base64
import json
import threading
import time
import urllib.error
import urllib.request

import pytest

from sizeup.cloud import liveaudio
from sizeup.cloud.access import Identity
from sizeup.cloud.liveaudio import Relay, Want
from tests.live_fake_station import chunk, stream


class Clock:
    def __init__(self, t: float = 1_800_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def relay(clock=None, record_ok=lambda k: True) -> Relay:
    clock = clock or Clock()
    return Relay(Want(record_ok=record_ok, clock=clock), clock=clock, log=lambda m: None)


def body(sid="FG1-1800000000000", label="FG1", start=1_800_000_000.0, seqs=(0,), end=None, kind="fm"):
    return {"v": 1, "station": "", "streams": [stream(sid, label, start, [chunk(s, start + s * 0.25) for s in seqs], kind, end=end)]}


# -- demand --------------------------------------------------------------------------------------------------------
def test_no_listener_no_signal_and_every_chunk_is_dropped():
    r = relay()
    assert r.want.signal()["channels"] == []
    got = r.ingest(body(seqs=range(4)))
    assert got["took"] == 0 and got["dropped"] == {"unwanted": 4}
    assert r.streams == {} and r.total == 0 and r.state()["streams"] == []


def test_a_listener_wanting_another_channel_relays_nothing_of_this_one():
    r = relay()
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG2", "air:Tower"], True)
    assert r.want.signal()["channels"] == ["airband:Tower", "fm:FG2"]
    assert r.ingest(body(seqs=range(3)))["dropped"] == {"unwanted": 3}
    assert r.streams == {}


def test_a_wanted_channel_is_relayed_and_the_set_is_the_stations_keys():
    r = relay()
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1", "p25:westchester:307", "tg:1111", "nonsense", 7], True)
    assert r.want.signal()["channels"] == ["fm:FG1", "p25:westchester:1111", "p25:westchester:307"]
    got = r.ingest(body(seqs=range(3)))
    assert got["took"] == 3 and not got["dropped"]
    [s] = r.state()["streams"]
    assert s["sid"] == "FG1-1800000000000" and s["source"] == "fm:FG1" and s["system"] == "analog" and s["ended"] is None


def test_another_systems_channel_is_wanted_only_by_a_reader_who_may_hear_it():
    r = relay()
    r.want.heartbeat("tab-a", "ip:1", ["p25:metro:3333", "fm:FG1"], False)
    assert r.want.signal()["channels"] == ["fm:FG1"]
    r.want.heartbeat("tab-b", "who:b@x", ["p25:metro:3333"], True)
    assert r.want.signal()["channels"] == ["fm:FG1", "p25:metro:3333"]


def test_the_last_listener_leaving_clears_the_signal_at_once_or_within_its_lease():
    clock = Clock()
    r = relay(clock)
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1"], True)
    r.want.heartbeat("tab-b", "who:b@x", ["fm:FG1"], True)
    rev = r.want.signal()["rev"]
    r.want.heartbeat("tab-a", "who:a@x", [], True)            # Listen off in one tab: the other still wants it
    assert r.want.signal() == {"rev": rev, "lease_s": liveaudio.LEASE_S, "channels": ["fm:FG1"]}
    clock.t += liveaudio.LISTENER_LEASE_S - 1                  # the other tab closed: no more heartbeats
    assert r.want.signal()["channels"] == ["fm:FG1"]
    clock.t += 1.01
    sig = r.want.signal()
    assert sig["channels"] == [] and sig["rev"] > rev


def test_a_stream_whose_last_listener_left_ends_and_its_ring_goes():
    clock = Clock()
    r = relay(clock)
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1"], True)
    r.ingest(body(seqs=range(4)))
    assert r.total > 0
    r.want.heartbeat("tab-a", "who:a@x", [], True)
    r.ingest(body(seqs=[4]))                                   # within the grace: still taken
    clock.t += liveaudio.WANT_GRACE_S + 0.1
    r.sweep()
    st = r.streams["FG1-1800000000000"]
    assert st.end == {"outcome": "lost", "clips": []} and not st.chunks and r.total == 0
    assert r.ingest(body(seqs=[5]))["dropped"] in ({"unwanted": 1}, {"after_end": 1}, {"refused": 1})


def test_rev_only_goes_up_even_from_a_new_hub_process_with_a_fresh_counter():
    clock = Clock()
    old = Want(clock=clock)
    for k in range(5):                                         # many changes within one millisecond
        old.heartbeat("tab-a", "who:a@x", ["fm:FG1"] if k % 2 == 0 else [], True)
    last = old.signal()["rev"]
    assert last >= int(clock.t * 1000)                         # an epoch in ms, not a count from zero
    clock.t += 1.0                                             # a handover: the next leader seconds later ...
    new = Want(clock=clock)                                    # ... with a counter from 0
    assert new.signal()["rev"] > last
    new.heartbeat("tab-a", "who:a@x", ["fm:FG1"], True)
    assert new.signal()["rev"] > last
    # and within one process, every change is a new, higher rev even inside one millisecond
    revs = []
    for k in range(4):
        new.heartbeat("tab-a", "who:a@x", ["fm:FG2"] if k % 2 else ["fm:FG1"], True)
        revs.append(new.signal()["rev"])
    assert revs == sorted(set(revs))


def test_made_up_channels_never_reach_live_want_and_the_union_is_capped(monkeypatch):
    have = {"fm:FG1", "airband:HPN Tower", "p25:westchester:307"}
    r = Relay(Want(known=lambda c: c in have, clock=Clock()), log=lambda m: None)
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1", "fm:Nowhere", "air:HPN Tower", "fm:HPN Tower", "tg:307", "tg:99999",
                                          "p25:other:1", "fm:" + "x" * 30], True)
    assert r.want.signal()["channels"] == ["airband:HPN Tower", "fm:FG1", "p25:westchester:307"]
    monkeypatch.setattr(liveaudio, "MAX_WANT_CHANNELS", 2)
    many = Want(clock=Clock())
    many.heartbeat("tab-a", "who:a@x", [f"fm:C{k}" for k in range(10)], True)
    assert len(many.signal()["channels"]) == 2


def test_one_persons_tab_never_takes_anothers_place():
    """The listeners are keyed by (person, tab id): the same id from another person is another listener."""
    clock = Clock()
    w = Want(clock=clock)
    w.heartbeat("tab-same", "who:a@x", ["fm:FG1"], True)
    w.heartbeat("tab-same", "who:b@x", ["fm:FG2"], True)
    assert w.signal()["channels"] == ["fm:FG1", "fm:FG2"]
    w.heartbeat("tab-same", "who:b@x", [], True)                 # b stops: a's stays
    assert w.signal()["channels"] == ["fm:FG1"] and w.listeners() == 1


def test_a_heartbeat_overtaken_by_a_later_one_of_its_tab_changes_nothing():
    """A closing tab's [] handled before its last beat, still in flight (two keepalive POSTs, out of order): the late beat
    never puts the tab back in the set for a lease. One without a seq (an older page) is taken as before."""
    clock = Clock()
    w = Want(clock=clock)
    w.heartbeat("tab-0001", "who:a@x", ["fm:FG1"], True, seq=1)
    w.heartbeat("tab-0001", "who:a@x", [], True, seq=3)                       # the tab closed
    assert w.heartbeat("tab-0001", "who:a@x", ["fm:FG1"], True, seq=2) == frozenset()     # its beat before, late
    assert w.signal()["channels"] == [] and w.listeners() == 0
    w.heartbeat("tab-0002", "who:a@x", ["fm:FG1", "fm:FG2"], True, seq=5)
    assert w.heartbeat("tab-0002", "who:a@x", ["fm:FG1"], True, seq=4) == frozenset({"fm:FG1", "fm:FG2"})
    assert w.heartbeat("tab-0002", "who:a@x", ["fm:FG1"], True, seq=5) == frozenset({"fm:FG1", "fm:FG2"})   # (a repeat)
    w.heartbeat("tab-0002", "who:a@x", ["fm:FG2"], True, seq=6)
    assert w.signal()["channels"] == ["fm:FG2"]
    w.heartbeat("tab-0001", "who:b@x", ["fm:FG1"], True, seq=1)               # another person's tab of the same id
    w.heartbeat("tab-0003", "who:a@x", ["fm:FG3"], True)                      # no seq
    assert w.signal()["channels"] == ["fm:FG1", "fm:FG2", "fm:FG3"]


def test_the_hub_drops_a_want_heartbeat_overtaken_by_its_tabs_release(hub):
    _post(hub.url, "/api/live/want", {"id": "tab-0009", "seq": 1, "sources": ["fm:FG1"]})
    _post(hub.url, "/api/live/want", {"id": "tab-0009", "seq": 3, "sources": []})
    code, got = _post(hub.url, "/api/live/want", {"id": "tab-0009", "seq": 2, "sources": ["fm:FG1"]})
    assert code == 200 and got["channels"] == 0
    code, st = _post(hub.url, "/api/station/state", {"at": time.time(), "talking": [], "paging": []})
    assert code == 200 and st["live_want"]["channels"] == []


def test_the_hub_asks_only_for_channels_it_has(hub):
    _post(hub.url, "/api/live/want", {"id": "tab-0001", "sources": ["fm:FG1", "fm:Nowhere", "air:FG1", "tg:99999",
                                                                   "fm:South 2"]})
    code, st = _post(hub.url, "/api/station/state", {"at": time.time(), "talking": [], "paging": []})
    assert code == 200 and st["live_want"]["channels"] == ["fm:FG1", "fm:South 2"]


def test_record_off_is_never_wanted_nor_relayed_even_when_the_station_sends_it():
    off = {"FG1"}
    r = relay(record_ok=lambda k: k not in off)
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1", "fm:FG2"], True)
    assert r.want.signal()["channels"] == ["fm:FG2"]
    got = r.ingest(body(seqs=range(3)))
    assert got["dropped"] == {"record_off": 3} and r.streams == {}
    assert r.ingest(body(seqs=[3]))["stop"] == ["FG1-1800000000000"]      # refused at its start: stays refused
    off.clear()                                                # on again: a new stream is relayed ...
    r.want.channels()
    assert r.ingest(body(sid="FG1-1800000009000", seqs=[0]))["took"] == 1
    off.add("FG1")                                             # ... and off mid-stream: the ring goes at once
    got = r.ingest(body(sid="FG1-1800000009000", seqs=[1]))
    assert got["dropped"] == {"record_off": 1} and got["stop"] == ["FG1-1800000009000"]
    assert r.streams == {} and r.total == 0
    assert r.counts["record_off"] == 5


# -- the ring ------------------------------------------------------------------------------------------------------
def test_the_ring_keeps_at_most_its_seconds_and_the_total_cap(monkeypatch):
    r = relay()
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1", "fm:FG2", "fm:FG3"], True)
    monkeypatch.setattr(liveaudio, "RING_S", 2.0)
    r.ingest(body(seqs=range(12)))
    st = r.streams["FG1-1800000000000"]
    assert st.secs <= 2.0 and st.first_seq == 4 and st.next_seq == 12
    one = st.bytes
    monkeypatch.setattr(liveaudio, "TOTAL_BYTES", int(one * 1.5))
    r.ingest(body(sid="FG2-1800000001000", label="FG2", start=1_800_000_001.0, seqs=range(8)))
    assert r.total <= liveaudio.TOTAL_BYTES
    assert r.streams["FG1-1800000000000"].secs < 2.0           # the older stream's audio went first


def test_a_stream_without_chunks_ends_lost_and_an_ended_one_is_freed_after_its_keep(monkeypatch):
    monkeypatch.setattr(liveaudio, "END_KEEP_S", 30.0)       # (longer than the idle limit here, to see both ends)
    clock = Clock()
    r = relay(clock)
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1", "fm:FG2"], True)
    r.ingest(body(seqs=[0, 1]))
    r.ingest(body(sid="FG2-1800000000500", label="FG2", seqs=[0], end={"outcome": "clip", "clips": [
        {"id": "FG2-1800000000500", "offset_s": 0, "dur_s": 0.25}]}))
    clock.t += liveaudio.IDLE_LOST_S + 0.5
    for k in range(3):                                         # the listener still there (its heartbeat)
        r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1", "fm:FG2"], True)
    ends = {s["sid"]: s["ended"] for s in r.state()["streams"]}
    assert ends == {"FG1-1800000000000": {"outcome": "lost", "clips": []},
                    "FG2-1800000000500": {"outcome": "clip", "clips": [{"id": "FG2-1800000000500", "offset_s": 0.0, "dur_s": 0.25}]}}
    clock.t += liveaudio.END_KEEP_S + 1
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1", "fm:FG2"], True)
    assert r.state()["streams"] == [] and r.total == 0


def test_duplicates_late_ends_and_bad_chunks_are_counted_not_taken():
    r = relay()
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1"], True)
    r.ingest(body(seqs=[0, 1]))
    bad = body(seqs=[1, 2])
    bad["streams"][0]["chunks"].append({"seq": 3, "t0": 1.0, "ms": 250, "codec": "opus", "data": "AAAA"})
    bad["streams"][0]["chunks"].append({"seq": 4, "t0": 1.0, "ms": 250, "codec": "mulaw8k", "data": "!!"})
    got = r.ingest(bad)
    assert got["took"] == 1 and got["dropped"] == {"duplicate": 1, "codec": 1, "bad": 1}
    end = {"outcome": "dropped", "clips": [{"id": "x", "offset_s": 0, "dur_s": 1}]}
    r.ingest(body(seqs=[], end=end))
    r.ingest(body(seqs=[], end={"outcome": "clip", "clips": []}))          # sent again: the first one stands
    assert r.streams["FG1-1800000000000"].end == {"outcome": "dropped", "clips": []}
    assert r.ingest(body(seqs=[5]))["dropped"] == {"after_end": 1}


def test_listen_streams_from_a_seq_then_the_end_and_wait_0_answers_what_there_is():
    r = relay()
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1"], True)
    r.ingest(body(seqs=range(3)))
    lines = b"".join(r.listen("FG1-1800000000000", 1, wait=False)).splitlines()
    head, *chunks = [json.loads(x) for x in lines if x]
    assert head["sid"] == "FG1-1800000000000" and head["first"] == 0
    assert [c["seq"] for c in chunks] == [1, 2]
    got: list[bytes] = []
    t = threading.Thread(target=lambda: got.extend(r.listen("FG1-1800000000000", 0, wait=True, max_s=10)))
    t.start()
    time.sleep(0.2)
    r.ingest(body(seqs=[3], end={"outcome": "clip", "clips": [{"id": "FG1-1800000000000", "offset_s": 0, "dur_s": 1}]}))
    t.join(5)
    assert not t.is_alive()
    msgs = [json.loads(x) for x in b"".join(got).splitlines() if x.strip()]
    assert [m["seq"] for m in msgs if "seq" in m] == [0, 1, 2, 3]
    assert msgs[-1] == {"end": {"outcome": "clip", "clips": [{"id": "FG1-1800000000000", "offset_s": 0.0, "dur_s": 1.0}]}}
    assert [json.loads(x) for x in b"".join(r.listen("gone-1", 0, wait=True)).splitlines() if x][-1] == \
        {"end": {"outcome": "lost", "clips": []}}


def test_listener_caps_per_person_and_in_all(monkeypatch):
    r = relay()
    assert r.admit("who:a@x") and r.admit("who:a@x") and not r.admit("who:a@x")
    r.release("who:a@x")
    assert r.admit("who:a@x")
    monkeypatch.setattr(liveaudio, "MAX_LISTENERS", 4)
    assert r.admit("who:b@x") and r.admit("who:c@x") and not r.admit("who:d@x")
    assert r.counts["listeners_cap"] == 2


# -- the routes on a real hub ----------------------------------------------------------------------------------------
@pytest.fixture
def hub(tmp_path):
    from tests.test_cloud import HubRun, hub_cfg
    h = HubRun(hub_cfg(tmp_path))
    yield h
    h.close()


def _post(url, path, payload, token=None, headers=None):
    from tests.test_cloud import TOKEN
    req = urllib.request.Request(url + path, method="POST", data=json.dumps(payload).encode(), headers={
        "Content-Type": "application/json", "Authorization": f"Bearer {token or TOKEN}", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_the_bodies_here_and_the_hubs_answers_are_the_contracts():
    """The station's lane (#1008) and this hub speak contracts/schemas/station-live and station-live-answer: the fake
    station's bodies validate, and so does every answer, live_want included (also in the state and events answers)."""
    from tests import contracts as c
    sid = "South2-1800000000000"
    for b in (body(sid=sid, label="South 2", seqs=[0, 1]),
              body(sid=sid, label="South 2", seqs=[], end={"outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 2.0}]}),
              body(sid=sid, label="South 2", seqs=[], end={"outcome": "dropped", "clips": []})):
        b["streams"][0]["kind"] = "paging"
        assert c.errors("station-live", b) == [], c.errors("station-live", b)
    r = relay()
    r.want.heartbeat("tab-a", "who:a@x", ["fm:South 2"], True)
    ans = {**r.ingest(body(sid=sid, label="South 2", seqs=[0])), "live_want": r.want.signal()}
    assert c.errors("station-live-answer", ans) == [] and ans["live_want"]["channels"] == ["fm:South 2"]
    for name in ("station-state-answer", "station-events-answer"):
        base = dict(c.vectors(name, "valid"))["answer.json"]
        assert c.errors(name, {**base, "live_want": ans["live_want"]}) == []
        assert c.errors(name, {**base, "live_want": {"rev": "7", "lease_s": 8, "channels": []}}) != []


def test_the_hub_advertises_the_cap_and_live_want_in_every_answer(hub):
    code, st = _post(hub.url, "/api/station/state", {"at": time.time(), "talking": [], "paging": []})
    assert code == 200 and "live_audio" in st["caps"]
    assert st["live_want"]["channels"] == [] and st["live_want"]["lease_s"] == liveaudio.LEASE_S
    code, ev = _post(hub.url, "/api/station/events", {"epoch": "e1", "station": "", "events": []})
    assert code == 200 and ev["live_want"]["channels"] == []
    code, lv = _post(hub.url, "/api/station/live", body(seqs=[0]))
    assert code == 200 and lv["dropped"] == {"unwanted": 1} and lv["live_want"]["channels"] == []
    from tests import contracts as c
    assert c.errors("station-live-answer", lv) == [] and c.errors("station-state-answer", st) == []
    assert c.errors("station-events-answer", ev) == []
    code, _ = _post(hub.url, "/api/live/want", {"id": "tab-0001", "sources": ["fm:FG1"]})
    assert code == 200
    code, st2 = _post(hub.url, "/api/station/state", {"at": time.time(), "talking": [], "paging": []})
    assert st2["live_want"]["channels"] == ["fm:FG1"] and st2["live_want"]["rev"] > st["live_want"]["rev"]


def test_the_hub_without_live_audio_answers_as_before(tmp_path, monkeypatch):
    monkeypatch.setenv("SIZEUP_LIVE_AUDIO", "0")
    from tests.test_cloud import HubRun, hub_cfg
    h = HubRun(hub_cfg(tmp_path))
    try:
        code, st = _post(h.url, "/api/station/state", {"at": time.time(), "talking": [], "paging": []})
        assert code == 200 and "live_audio" not in st["caps"] and "live_want" not in st
        assert _post(h.url, "/api/station/live", body(seqs=[0]))[0] == 404
        assert "live_audio" not in h.app.cad.state()
    finally:
        h.close()


def test_live_chunks_never_reach_a_store_a_row_or_speech_to_text(hub, monkeypatch):
    app = hub.app
    touched = []
    for name in ("_transcribed", "_segment", "transcribe_now", "_page_heard"):
        if hasattr(app, name):
            monkeypatch.setattr(app, name, lambda *a, _n=name, **k: touched.append(_n))
    monkeypatch.setattr(app.audio, "put", lambda *a, **k: touched.append("audio.put"))
    rows0 = app.cad.store.one("SELECT COUNT(*) AS n FROM radio_traffic")["n"]
    _post(hub.url, "/api/station/state", {"at": time.time(), "status": {"caps": ["live_audio"]}, "talking": [], "paging": []})
    _post(hub.url, "/api/live/want", {"id": "tab-0001", "sources": ["fm:FG1"]})
    sid = f"FG1-{int(time.time() * 1000)}"
    code, got = _post(hub.url, "/api/station/live", body(sid=sid, start=time.time(), seqs=range(8), end={
        "outcome": "clip", "clips": [{"id": sid, "offset_s": 0.2, "dur_s": 1.8}]}))
    assert code == 200 and got["took"] == 8
    live = app.cad.state()["live_audio"]
    assert live["on"] is True and [s["sid"] for s in live["streams"]] == [sid]
    assert live["streams"][0]["service"] == "fire" and live["streams"][0]["ours"] == 1
    assert touched == []
    assert app.cad.store.one("SELECT COUNT(*) AS n FROM radio_traffic")["n"] == rows0
    assert app.clip(sid) is None                               # never a row's audio: /api/audio has nothing
    try:
        urllib.request.urlopen(hub.url + f"/api/audio/{sid}.wav", timeout=5)
        raise AssertionError("a live stream is never a clip")
    except urllib.error.HTTPError as e:
        assert e.code == 404
    raw = urllib.request.urlopen(hub.url + f"/api/live/{sid}?wait=0", timeout=5).read()
    msgs = [json.loads(x) for x in raw.splitlines() if x.strip()]
    assert [m["seq"] for m in msgs if "seq" in m] == list(range(8)) and msgs[-1]["end"]["outcome"] == "clip"


def test_record_off_on_the_hub_drops_a_wanted_channel(hub):
    app = hub.app
    _post(hub.url, "/api/live/want", {"id": "tab-0001", "sources": ["fm:FG1"]})
    app.cad.settings.replace_channels({"FG1": {"record": False}}, "test")
    app.channels_changed()
    code, st = _post(hub.url, "/api/station/state", {"at": time.time(), "talking": [], "paging": []})
    assert st["live_want"]["channels"] == []
    code, got = _post(hub.url, "/api/station/live", body(seqs=range(2), start=time.time()))
    assert got["dropped"] == {"record_off": 2} and app.hub.relay.streams == {}


def test_the_hub_logs_a_talkgroups_listed_name_and_an_fm_label(hub):
    """The wanted-set log line names a P25 channel by the station's listed name (else label, else the key) and an
    fm channel by its label, through the hub's own resolver."""
    hb, lines = hub.app.hub, []
    hb.relay.log = lines.append
    hb.talkgroups = [{"source": "p25:mrrs:9", "system": "mrrs", "tg": 9, "name": "Dispatch A"},
                     {"source": "p25:mrrs:10", "system": "mrrs", "tg": 10, "label": "Tac B"},
                     {"source": "p25:mrrs:11", "system": "mrrs", "tg": 11}]
    hb.relay.want.heartbeat("tab-1", "who:a@x", ["p25:mrrs:9", "p25:mrrs:10", "p25:mrrs:11"], True)
    assert "live: wanted set 0 -> 3 (+Tac B, +p25:mrrs:11, +Dispatch A)" in lines, lines
    assert hb._live_name("fm:FG1") == "FG1" and hb._live_name("p25:other:1") == "p25:other:1"


def test_the_listener_id_in_the_debug_read_differs_across_boots():
    ids = []
    for _ in range(2):
        w = Want()
        w.heartbeat("tab-1", "who:a@x", ["fm:FG1"], True)
        ids.append(w.contributions()[0]["listener"])
    assert ids[0] != ids[1]


# -- the stream endpoint's gate ----------------------------------------------------------------------------------------
class Access:
    def identify(self, headers):
        e = headers.get("X-Test-User")
        return Identity(email=e) if e else None


@pytest.fixture
def site():
    from sizeup.web.server import WebServer
    r = relay(Clock(time.time()))
    r.clock = r.want.clock = time.time
    servers = []

    def make(access):
        ws = WebServer("127.0.0.1", 0, {}, lambda: {"time": 0}, lambda cid: None, access=access,
                       role="hub", live=r)
        threading.Thread(target=ws.serve_forever, daemon=True).start()
        servers.append(ws)
        return f"http://127.0.0.1:{ws.httpd.server_address[1]}"
    yield r, make
    for ws in servers:
        ws.shutdown()


def _get(url, who=None, timeout=5):
    req = urllib.request.Request(url, headers={"X-Test-User": who} if who else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_the_stream_needs_access_and_the_source(site):
    r, make = site
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1", "p25:metro:3333"], True)
    now = time.time()
    r.ingest(body(sid="FG1-1", start=now, seqs=[0], end={"outcome": "lost", "clips": []}))
    r.ingest({"streams": [{"sid": "p25:metro:3333:1", "kind": "p25", "key": "p25:metro:3333", "system": "metro",
                           "talkgroup": 3333, "start": now, "chunks": [chunk(0, now)],
                           "end": {"outcome": "lost", "clips": []}}]})
    hubbed = make(Access())
    assert _get(hubbed + "/api/live/FG1-1")[0] == 401                  # no Access token
    code, raw = _get(hubbed + "/api/live/FG1-1?wait=0", who="a@example.com")
    assert code == 200 and b'"seq":0' in raw
    assert _get(hubbed + "/api/live/p25%3Ametro%3A3333%3A1?wait=0", who="a@example.com")[0] == 200
    assert _get(hubbed + "/api/live/nope-1", who="a@example.com")[0] == 404
    bare = make(None)                                                  # nobody verified: not another system's
    assert _get(bare + "/api/live/p25%3Ametro%3A3333%3A1?wait=0")[0] == 403
    assert _get(bare + "/api/live/FG1-1?wait=0")[0] == 200
    want = urllib.request.Request(hubbed + "/api/live/want", method="POST", data=b'{"id":"tab-0002","sources":[]}')
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(want, timeout=5)
    assert e.value.code == 401


def test_a_third_live_get_from_one_person_is_refused_and_the_slots_come_back(site):
    r, make = site
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1"], True)
    r.ingest(body(sid="FG1-2", start=time.time(), seqs=[0]))
    url = make(Access())
    opened = []
    for _ in range(2):                                                 # two open (waiting) streams
        req = urllib.request.Request(url + "/api/live/FG1-2", headers={"X-Test-User": "a@example.com"})
        opened.append(urllib.request.urlopen(req, timeout=10))
        opened[-1].readline()
    assert _get(url + "/api/live/FG1-2?wait=0", who="a@example.com")[0] == 429
    assert _get(url + "/api/live/FG1-2?wait=0", who="b@example.com")[0] == 200
    r.ingest(body(sid="FG1-2", seqs=[], end={"outcome": "dropped", "clips": []}))
    for o in opened:
        rest = o.read()
        assert b'"outcome":"dropped"' in rest
        o.close()
    deadline = time.time() + 3
    while time.time() < deadline and r.listening:
        time.sleep(0.05)
    assert r.listening == {}


def test_memory_stays_bounded_and_every_ring_is_freed_after_its_end():
    """The hub's memory is tight: at most MAX_STREAMS at once and TOTAL_BYTES in all, and an ended stream's ring goes
    whole END_KEEP_S later (nothing of a stream is left once it is freed)."""
    clock = Clock()
    r = relay(clock)
    labels = [f"C{k}" for k in range(liveaudio.MAX_STREAMS + 3)]
    r.want.heartbeat("tab-a", "who:a@x", [f"fm:{x}" for x in labels], True)
    dropped = {}
    for k, x in enumerate(labels):
        got = r.ingest(body(sid=f"{x}-1800000000000", label=x, seqs=range(40)))
        for why, n in got["dropped"].items():
            dropped[why] = dropped.get(why, 0) + n
    assert len(r.streams) == liveaudio.MAX_STREAMS and dropped == {"streams_cap": 3 * 40}
    assert r.total <= liveaudio.TOTAL_BYTES and r.total == sum(s.bytes for s in r.streams.values())
    for x in labels[:liveaudio.MAX_STREAMS]:
        r.ingest(body(sid=f"{x}-1800000000000", label=x, seqs=[], end={"outcome": "clip", "clips": []}))
    clock.t += liveaudio.END_KEEP_S + 0.5
    r.want.heartbeat("tab-a", "who:a@x", [f"fm:{x}" for x in labels], True)
    r.sweep()
    assert r.streams == {} and r.total == 0


# -- a busy fireground (#1006 / #1008 review) ------------------------------------------------------------------------
def test_a_busy_fireground_gets_every_stream_the_hold_never_blocks_a_new_one():
    """8 short exchanges in 8 s, then a 5 s transmission: the ended streams in their END_KEEP_S hold don't count toward
    MAX_STREAMS, so the last one is taken from its first chunk."""
    clock = Clock()
    r = relay(clock)
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1"], True)
    for k in range(8):
        sid = f"FG1-{1800000000000 + k * 1000}"
        got = r.ingest(body(sid=sid, start=clock.t, seqs=range(3), end={"outcome": "clip", "clips": [
            {"id": sid, "offset_s": 0.0, "dur_s": 0.7}]}))
        assert got["took"] == 3 and "stop" not in got, (k, got)
        clock.t += 1.0
    assert len(r.streams) == 8 and all(st.end for st in r.streams.values())
    sid = "FG1-1800000008000"
    got = r.ingest(body(sid=sid, start=clock.t, seqs=[0, 1]))
    assert got["took"] == 2 and "stop" not in got
    for k in range(2, 20):
        assert r.ingest(body(sid=sid, start=clock.t, seqs=[k]))["took"] == 1
    assert r.streams[sid].first_seq == 0 and r.counts.get("streams_cap", 0) == 0


def test_a_refused_sid_gets_stop_and_is_never_created_mid_way(monkeypatch):
    """A stream refused at its start (here: the cap of active streams) is named in the answer's "stop" and stays refused:
    a later chunk never creates it with its start missing, even once there is room."""
    monkeypatch.setattr(liveaudio, "MAX_STREAMS", 2)
    clock = Clock()
    r = relay(clock)
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1", "fm:FG2", "fm:South 2"], True)
    r.ingest(body(sid="FG1-1", seqs=[0]))
    r.ingest(body(sid="FG2-1", label="FG2", seqs=[0]))
    got = r.ingest(body(sid="South2-1", label="South 2", seqs=[0], kind="fm"))   # (as FM: no stronger than those taking the cap)
    assert got["took"] == 0 and got["dropped"] == {"streams_cap": 1} and got["stop"] == ["South2-1"]
    r.ingest(body(sid="FG1-1", seqs=[], end={"outcome": "dropped", "clips": []}))     # room now
    for seq in range(1, 15):
        got = r.ingest(body(sid="South2-1", label="South 2", seqs=[seq], kind="fm"))
        assert got["took"] == 0 and got["stop"] == ["South2-1"]
    assert "South2-1" not in r.streams
    clock.t += liveaudio.REFUSED_KEEP_S + 1                    # (a sid is never reused; the set only forgets)
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1", "fm:FG2", "fm:South 2"], True)
    r.ingest(body(sid="South2-1", label="South 2", seqs=[15], kind="fm"))
    assert "South2-1" not in r.refused or "South2-1" in r.streams
    # unwanted at its start: "stop" too, and the answer validates against the station's contract
    from tests import contracts as c
    got = r.ingest(body(sid="FG3-1", label="FG3", seqs=[0]))
    assert got["stop"] == ["FG3-1"] and c.errors("station-live-answer", {**got, "live_want": r.want.signal()}) == []


def test_the_refused_set_and_the_held_streams_stay_bounded(monkeypatch):
    clock = Clock()
    r = relay(clock)
    for k in range(liveaudio.MAX_REFUSED + 50):
        r.ingest(body(sid=f"FG1-{k}", seqs=[0]))                # nobody wants it: each refused
    assert len(r.refused) == liveaudio.MAX_REFUSED
    got = r.ingest({"v": 1, "station": "", "streams": [body(sid=f"FG1-x{k}", seqs=[0])["streams"][0] for k in range(80)]})
    assert len(got["stop"]) <= liveaudio.MAX_STOP


def test_every_live_answer_validates_against_the_stations_contract(monkeypatch):
    """Whatever happens to a post (taken, refused at its start, refused again, the cap, Record off, a bad sid, many
    refused at once), the answer with its live_want is contracts/schemas/station-live-answer's, "stop" included: at
    most 64 sids of at most 80 characters, each once."""
    from tests import contracts as c
    monkeypatch.setattr(liveaudio, "MAX_STREAMS", 2)
    off = set()
    r = relay(record_ok=lambda k: k not in off)
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1", "fm:FG2", "fm:South 2", "fm:FG4"], True)
    long = "F" * 80
    posts = [body(sid="FG1-1", seqs=[0]), body(sid="FG2-1", label="FG2", seqs=[0]),
             body(sid="South2-1", label="South 2", seqs=[0], kind="fm"),          # the cap: stop
             body(sid="South2-1", label="South 2", seqs=[1, 2], kind="fm"),       # again: stop, once
             body(sid="FG3-1", label="FG3", seqs=[0]),                                # unwanted: stop
             body(sid=long, label="FG4", seqs=[0]),                                   # 80 characters: a sid
             body(sid=long + "1", label="FG4", seqs=[0]),                             # 81: refused as bad
             {"v": 1, "station": "", "streams": [body(sid=f"FG3-{k}", label="FG3", seqs=[0])["streams"][0]
                                                  for k in range(32)] * 3}]
    answers = [r.ingest(b) for b in posts]
    off.add("FG1")
    answers.append(r.ingest(body(sid="FG1-1", seqs=[1])))                           # Record off mid-way: stop
    for a in answers:
        a = {**a, "live_want": r.want.signal()}
        assert c.errors("station-live-answer", a) == [], (a, c.errors("station-live-answer", a))
        stop = a.get("stop", [])
        assert len(stop) == len(set(stop)) <= 64 and all(0 < len(x) <= 80 for x in stop)
    assert answers[2]["stop"] == ["South2-1"] and answers[3]["stop"] == ["South2-1"]
    assert answers[5]["took"] == 0 or answers[5]["took"] == 1
    assert answers[6]["dropped"] == {"bad": 1} and "stop" not in answers[6]
    assert answers[-1]["stop"] == ["FG1-1"]


def test_a_stream_ended_here_tells_the_station_to_stop_and_a_swept_sid_never_comes_back():
    """An uplink stall: no chunk for IDLE_LOST_S, the hub ends the stream lost; the station's later chunks are named in
    "stop" (never uploaded for nothing). Once swept, the sid stays refused: a late chunk never makes it again mid-way."""
    clock = Clock()
    r = relay(clock)
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1"], True)
    sid = "FG1-1800000000000"
    r.ingest(body(sid=sid, seqs=[0, 1]))
    clock.t += liveaudio.IDLE_LOST_S + 0.5
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1"], True)
    r.sweep()
    assert r.streams[sid].end == {"outcome": "lost", "clips": []}
    got = r.ingest(body(sid=sid, seqs=[2, 3]))
    assert got["dropped"] == {"after_end": 2} and got["stop"] == [sid]
    clock.t += liveaudio.END_KEEP_S + 1
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1"], True)
    r.sweep()
    assert sid not in r.streams and sid in r.refused
    got = r.ingest(body(sid=sid, seqs=[4]))
    assert got["took"] == 0 and got["stop"] == [sid] and sid not in r.streams


def test_the_cap_on_live_want_keeps_fm_and_airband_before_p25(monkeypatch):
    monkeypatch.setattr(liveaudio, "MAX_WANT_CHANNELS", 2)
    w = Want(clock=Clock())
    w.heartbeat("tab-a", "who:a@x", ["tg:1", "tg:2", "air:Tower", "fm:FG1"], True)
    assert w.signal()["channels"] == ["airband:Tower", "fm:FG1"]


# -- 16-bit PCM (2026-12-02: live in the clip's own format, 8 kHz int16; mu-law still taken for a release) -----------
def pbody(seqs=(0,), sid="FG1-1800000000000", label="FG1", start=1_800_000_000.0):
    return {"v": 1, "station": "", "streams": [stream(sid, label, start, [chunk(s, start + s * 0.25, codec="pcm16_8k")
                                                                          for s in seqs], "fm")]}


def test_a_pcm16_chunk_is_relayed_with_its_codec_and_mulaw_still_is():
    r = relay()
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1", "fm:FG2"], True)
    got = r.ingest(pbody(seqs=range(3)))
    assert got["took"] == 3 and not got["dropped"]
    lines = [json.loads(x) for x in b"".join(r.listen("FG1-1800000000000", 0, wait=False, codecs=frozenset({"pcm16_8k"})))
             .splitlines() if x.strip()]
    chunks = [x for x in lines if "seq" in x]
    assert [c["codec"] for c in chunks] == ["pcm16_8k"] * 3 and len(base64.b64decode(chunks[0]["data"])) == 4000
    assert r.ingest(body(sid="FG2-1800000000000", label="FG2", seqs=[0]))["took"] == 1      # mu-law: as before
    [mu] = [json.loads(x) for x in b"".join(r.listen("FG2-1800000000000", 0, wait=False)).splitlines() if b'"seq"' in x]
    assert mu["codec"] == "mulaw8k"


def test_a_pcm16_chunk_too_big_for_its_ms_or_an_unknown_codec_is_dropped():
    r = relay()
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1"], True)
    b = pbody(seqs=[0, 1, 2, 3])
    b["streams"][0]["chunks"][1]["data"] = base64.b64encode(bytes(5100)).decode()     # > 250 ms x 16 B x 1.25
    b["streams"][0]["chunks"][2]["codec"] = "pcm16_16k"
    b["streams"][0]["chunks"][3]["data"] = base64.b64encode(bytes(3999)).decode()     # half a sample
    got = r.ingest(b)
    assert got["took"] == 1 and got["dropped"] == {"bad": 2, "codec": 1}


def test_the_ring_keeps_two_minutes_of_pcm16_and_sixteen_streams_fit_the_total():
    """RING_S of pcm16_8k fits RING_BYTES (it is twice mu-law's size), and 16 active streams of 90 s fit TOTAL_BYTES."""
    r = relay()
    labels = [f"FG{k}" for k in range(16)]
    r.want.heartbeat("tab-a", "who:a@x", [f"fm:{x}" for x in labels[:8]], True)
    r.want.heartbeat("tab-b", "who:b@x", [f"fm:{x}" for x in labels[8:]], True)
    one = r.ingest(pbody(seqs=range(int(liveaudio.RING_S * 4))))
    assert one["took"] == liveaudio.RING_S * 4
    st = r.streams["FG1-1800000000000"]
    assert st.first_seq == 0 and st.secs == pytest.approx(liveaudio.RING_S)        # never trimmed by its bytes
    r2 = relay()
    r2.want.heartbeat("tab-a", "who:a@x", [f"fm:{x}" for x in labels[:8]], True)
    r2.want.heartbeat("tab-b", "who:b@x", [f"fm:{x}" for x in labels[8:]], True)
    for k, x in enumerate(labels):
        r2.ingest(pbody(seqs=range(90 * 4), sid=f"{x}-18000000{k:05d}", label=x))
    assert all(s.first_seq == 0 and s.secs == pytest.approx(90.0) for s in r2.streams.values())
    assert len(r2.streams) == 16 and r2.total <= liveaudio.TOTAL_BYTES


def test_a_post_twice_a_full_one_of_pcm16_fits_the_body_limit():
    """The station batches every stream's new chunks in one POST: 16 streams x 8 chunks of pcm16_8k, twice over."""
    start = 1_800_000_000.0
    full = {"v": 1, "station": "st", "streams": [stream(f"FG{k}-1800000000000", f"FG{k}", start,
                                                        [chunk(s, start + s * 0.25, codec="pcm16_8k") for s in range(8)], "fm")
                                                 for k in range(16)]}
    assert 2 * len(json.dumps(full).encode()) <= liveaudio.MAX_BODY


def test_the_hub_advertises_live_pcm16_only_with_its_relay(hub):
    code, st = _post(hub.url, "/api/station/state", {"at": time.time(), "talking": [], "paging": []})
    assert code == 200 and {"live_audio", "live_pcm16"} <= set(st["caps"])


# -- how the streams played in the players (the heartbeat's qos) --------------------------------------------------
def test_the_players_qos_is_counted_per_station_and_in_the_live_line():
    r = relay()
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1"], True)
    b = pbody(seqs=[0])
    b["station"] = "south"
    r.ingest(b, station="south")
    for sid in ("FG1-1800000000000", "gone-1", "x-1"):
        r.fetched("who:a@x", sid)
    taken = r.player_qos([{"sid": "FG1-1800000000000", "u": 2, "gap_ms": 520, "sg": 1, "bad": 1, "sp_ms": 700,
                           "lead0_ms": 400, "lead_ms": 800, "s": 9.5},
                          {"sid": "gone-1", "u": 0, "gap_ms": 0, "sg": 0, "sp_ms": 200},
                          {"sid": "bad sid!", "u": 1}, "nonsense", {"sid": "x-1", "u": -4, "gap_ms": True}], "who:a@x")
    assert taken == 3
    w = r.stats.window(300)
    assert {k: w["south"][k] for k in ("q_streams", "q_underruns", "q_gap_ms", "q_seq_gaps", "q_spread_ms", "q_spread_over",
                                       "q_lead0_ms", "q_bad")} \
        == {"q_streams": 1, "q_underruns": 2, "q_gap_ms": 520, "q_seq_gaps": 1, "q_spread_ms": 700, "q_spread_over": 1,
            "q_lead0_ms": 400, "q_bad": 1}
    assert w["hub"]["q_streams"] == 2 and w["hub"]["q_underruns"] == 0          # its ring gone: under the hub
    line = r.live_line(300)
    assert "south[" in line and ("player[streams=1 underruns=2 gap=0.5s missing=1 spread_avg=700ms spread>600ms=1 "
                                 "lead0_avg=400ms unreadable=1]") in line
    assert r.player_qos(None, "who:a@x") == 0


def test_qos_counts_only_streams_the_person_opened_once_each_and_each_number_bounded():
    r = relay()
    sids = [f"FG1-{k}" for k in range(50)]
    for sid in sids:
        r.fetched("who:a@x", sid)
    assert r.player_qos([{"sid": "FG1-49", "u": 1}], "who:b@x") == 0              # another person's stream
    assert r.player_qos([{"sid": "FG1-0", "u": 1}], "who:a@x") == 0               # long gone from the remembered ones
    assert r.player_qos([{"sid": "FG1-49", "u": 5_000_000, "gap_ms": 9e9, "sp_ms": 1e300}], "who:a@x") == 1
    assert r.player_qos([{"sid": "FG1-49", "u": 1}], "who:a@x") == 0              # counted once
    t = r.stats.window(300)["hub"]
    assert (t["q_streams"], t["q_underruns"], t["q_gap_ms"]) == (1, liveaudio.QOS_VALUE_MAX, liveaudio.QOS_VALUE_MAX)
    assert t["q_spread_ms"] == 0                                                  # (not a number it takes)
    assert r.player_qos([{"sid": s, "u": 1} for s in sids[-31:-1]], "who:a@x") == liveaudio.QOS_MAX      # 30 sent


def test_the_want_heartbeat_carries_the_qos_of_a_stream_this_person_opened(site):
    r, make = site
    base = make(None)
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1"], True)
    r.ingest(body(sid="FG1-1", start=time.time(), seqs=[0], end={"outcome": "lost", "clips": []}))
    q = {"id": "tab-0003", "sources": [], "qos": [{"sid": "FG1-1", "u": 1, "gap_ms": 300, "sg": 0, "sp_ms": 650}]}

    def want():
        req = urllib.request.Request(base + "/api/live/want", method="POST", data=json.dumps(q).encode())
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200
    want()
    assert "hub" not in r.stats.window(300) or r.stats.window(300)["hub"]["q_streams"] == 0     # never opened here
    assert _get(base + "/api/live/FG1-1?wait=0")[0] == 200
    want()
    assert r.stats.window(300)["hub"]["q_underruns"] == 1


# -- a tab still on the player before this (2026-12-02 review): it plays every chunk as mu-law --------------------------
def test_a_get_without_codecs_gets_a_pcm16_stream_as_mulaw_and_one_with_them_gets_pcm16(site):
    import numpy as np

    from sizeup.radio.liveaudio import mulaw_decode, mulaw_encode
    r, make = site
    base = make(None)
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1"], True)
    r.ingest(pbody(seqs=[0, 1], sid="FG1-1", start=time.time()))
    r.ingest(body(seqs=[2], sid="FG1-1", start=time.time()))                     # (a mu-law chunk: as it is)
    r.ingest({"v": 1, "station": "", "streams": [stream("FG1-1", "FG1", time.time(), [], "fm", end={"outcome": "lost", "clips": []})]})

    def chunks(url):
        code, raw = _get(url)
        assert code == 200
        return [json.loads(x) for x in raw.splitlines() if b'"seq"' in x]
    old = chunks(base + "/api/live/FG1-1?from=0&wait=0")
    new = chunks(base + "/api/live/FG1-1?from=0&wait=0&codecs=pcm16_8k")
    assert [c["codec"] for c in old] == ["mulaw8k"] * 3 and [c["codec"] for c in new] == ["pcm16_8k", "pcm16_8k", "mulaw8k"]
    assert [c["seq"] for c in old] == [0, 1, 2] and old[2] == new[2]
    for o, n in zip(old[:2], new[:2]):
        pcm = np.frombuffer(base64.b64decode(n["data"]), "<i2")
        mu = base64.b64decode(o["data"])
        assert len(mu) == len(pcm) == 2000
        assert mu == mulaw_encode(pcm / 32767.0)                                  # bit-exact with the station's encoder
        assert np.max(np.abs(mulaw_decode(mu) * 32768 - pcm)) < 0.04 * 6000       # the same tone
    assert chunks(base + "/api/live/FG1-1?from=0&wait=0&codecs=nonsense")[0]["codec"] == "mulaw8k"


def test_a_mulaw_chunk_is_sized_at_8_bytes_a_ms():
    r = relay()
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1"], True)
    b = body(seqs=[0, 1])
    b["streams"][0]["chunks"][1]["data"] = base64.b64encode(bytes(2600)).decode()     # > 250 ms x 8 B x 1.25 + 16
    assert r.ingest(b)["dropped"] == {"bad": 1}
    b = body(seqs=[1])
    b["streams"][0]["chunks"][0]["data"] = base64.b64encode(bytes(2516)).decode()     # at the bound
    assert r.ingest(b)["took"] == 1


def test_to_mulaw_is_the_stations_encoder_for_every_int16_value():
    """Every one of the 65 536 int16 values, full scale and the 32635 clip included: the hub's transcode is the station's
    mulaw_encode, byte for byte."""
    import numpy as np

    from sizeup.radio.liveaudio import mulaw_encode
    pcm = np.arange(-32768, 32768, dtype=np.int32)
    line = json.dumps({"seq": 0, "t0": 1.0, "ms": 250, "codec": "pcm16_8k",
                       "data": base64.b64encode(pcm.astype("<i2").tobytes()).decode()}, separators=(",", ":")).encode() + b"\n"
    got = json.loads(liveaudio.to_mulaw(line))
    assert got["codec"] == "mulaw8k" and base64.b64decode(got["data"]) == mulaw_encode(pcm / 32767.0)
    assert liveaudio.to_mulaw(line.replace(b"pcm16_8k", b"mulaw8k")) == line.replace(b"pcm16_8k", b"mulaw8k")


def test_clean_end_keeps_a_negative_clip_offset_within_its_bound():
    clean = lambda off, dur: Relay._clean_end({"outcome": "clip", "clips": [{"id": "FG1-1800000000000", "offset_s": off, "dur_s": dur}]})["clips"]  # noqa: E731
    assert clean(-0.2, 3.0)[0]["offset_s"] == -0.2     # a P25 clip's joined key-up: relayed unchanged
    assert clean(-1.0, 30.0)[0]["offset_s"] == -1.0   # the most a key-up may precede
    assert clean(-1.5, 30.0) == [] and clean(-9.0, 30.0) == []   # speech the stream never carried: dropped, plays
    assert clean(-0.3, 0.3) == []                      # ended before the stream began
    assert clean(-900.0, 3.0) == []
    assert clean(1.0, 0) == [] and clean(1.0, -1.0) == []   # no length: dropped, never marked heard
    for bad in (float("nan"), float("inf"), float("-inf"), None, "1"):
        assert clean(bad, 3.0) == [] and clean(0.0, bad) == []


def test_a_stream_a_player_gave_up_is_counted_by_why_and_in_the_live_line():
    """#1051: a stuck stream a player's watchdog ended (its GET quiet, its end known but its audio not done, gone from
    the push) is counted, so a stuck-then-rescued stream shows in the logs: gaveup=N(get=.. end=.. gone=..)."""
    r = relay()
    for k, why in enumerate(("get", "get", "end", "gone", "nonsense")):
        r.fetched("who:a@x", f"FG1-{k}")
    assert r.player_qos([{"sid": "FG1-0", "u": 0, "gu": 1, "why": "get"}, {"sid": "FG1-1", "gu": 1, "why": "get"},
                         {"sid": "FG1-2", "gu": 1, "why": "end"}, {"sid": "FG1-3", "gu": 1, "why": "gone"},
                         {"sid": "FG1-4", "gu": 1, "why": "nonsense"}], "who:a@x") == 5
    r.fetched("who:a@x", "FG1-9")
    r.player_qos([{"sid": "FG1-9", "u": 0}], "who:a@x")                         # played out: no give-up
    t = r.stats.window(300)["hub"]
    assert (t["q_streams"], t["q_gaveup"], t["q_gu_get"], t["q_gu_end"], t["q_gu_gone"]) == (6, 5, 2, 1, 1)
    assert "gaveup=5(get=2 end=1 gone=1)]" in r.live_line(300)
    r2 = relay()
    r2.fetched("who:a@x", "FG1-0")
    r2.player_qos([{"sid": "FG1-0", "u": 0}], "who:a@x")
    assert "gaveup" not in r2.live_line(300)


def test_the_header_and_the_first_chunks_are_read_at_one_moment_so_a_trim_between_is_no_seq_gap():
    """#1192: the header's `first` and the first chunks sent are read under one lock. Before, a ring trimmed between
    the header and the first batch gave the player a seq gap (first 0, then seq 2): a false hole, its clip played again
    from there. A trim after both were read is the next batch's (nothing more is sent of it)."""
    r = relay()
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1"], True)
    sid = "FG1-1800000000000"
    r.ingest(body(seqs=range(6)))
    gen = r.listen(sid, 0, wait=False)
    head = json.loads(next(gen))
    with r.cond:                                       # trimmed now: two chunks off the ring's front
        r._pop(r.streams[sid])
        r._pop(r.streams[sid])
    seqs = [json.loads(x)["seq"] for x in b"".join(gen).splitlines() if b'"seq"' in x]
    assert seqs and seqs[0] == head["first"], (head, seqs)
    assert seqs == list(range(head["first"], 6))
    # read after a trim: the header says where the ring now starts, the chunks follow it with no gap
    head2, *rest = [json.loads(x) for x in b"".join(r.listen(sid, 0, wait=False)).splitlines() if x]
    assert head2["first"] == 2 and [c["seq"] for c in rest] == [2, 3, 4, 5]
