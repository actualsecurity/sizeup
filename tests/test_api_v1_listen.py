"""Live listening for the app (#564, sizeup/api/v1/listen.py) over the console's live relay: phones get the room the
consoles leave on the station and never change what a console hears or asks for. No audio is played."""
from __future__ import annotations

import base64
import itertools
import json
import threading
import time

import pytest

from sizeup.api.v1 import listen as listen_mod
from sizeup.api.v1.principal import Principal
from sizeup.cloud import liveaudio
from sizeup.cloud.livelane import MAX_STREAMS


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def want_of(clock=None, **kw):
    return liveaudio.Want(clock=clock or Clock(), **kw)


def console(want, channels, lid="c1", priority=()):
    want.heartbeat(lid, "person@example.org", list(channels), True, priority=list(priority))


def chans(n, start=100):
    return [f"tg:{start + i}" for i in range(n)]


def test_the_cap_is_the_stations_own():
    assert liveaudio.STATION_STREAMS == MAX_STREAMS


def test_any_number_of_phones_never_change_what_the_consoles_ask_for():
    want = want_of()
    mine = chans(5, 300)
    console(want, mine, priority=mine[:1])
    before = (want.channels(), want.signal().get("priority"), {c: want.level(c) for c in mine})
    for i in range(200):
        want.phone(f"p{i}", chans(20, 1000 + i % 7) + mine, first=chans(2, 1000))
    assert {c: want.level(c) for c in mine} == before[2]
    assert want.signal().get("priority") == before[1]
    assert want.channels() - want.phone_only() == before[0]
    assert len(want.channels()) == MAX_STREAMS


@pytest.mark.parametrize("n", [0, 3, MAX_STREAMS - 1, MAX_STREAMS, MAX_STREAMS + 3])
def test_phones_get_only_the_room_the_consoles_leave(n):
    want = want_of()
    console(want, chans(n, 300))
    want.phone("p", chans(10))
    room = max(0, MAX_STREAMS - n)
    assert len(want.phone_only()) == room
    assert len(want.waiting(chans(10))) == 10 - room
    assert not any(c.startswith("tg:3") for c in want.waiting(chans(3, 300)))      # a console's is never waiting


def test_ours_then_the_most_listeners_then_the_longest_streaming_and_no_flipping():
    clock = Clock()
    want = want_of(clock)
    console(want, chans(MAX_STREAMS - 2, 300))
    want.phone("a", ["tg:2", "tg:3"], lease_s=60)
    assert want.phone_only() == {"tg:2", "tg:3"}
    clock.t += 1
    console(want, chans(MAX_STREAMS - 2, 300))
    want.phone("b", ["tg:1"], lease_s=60)                    # as many listeners, newer: waits, whatever its name
    assert want.waiting(["tg:1"]) == ["tg:1"]
    want.phone("c", ["tg:1"], lease_s=60)                    # now the most listeners
    assert "tg:1" in want.phone_only()
    want.phone("d", ["tg:9"], first=["tg:9"], lease_s=60)    # our dispatch: before any count
    assert {"tg:9", "tg:1"} == want.phone_only()


def test_a_phone_that_goes_quiet_stops_counting():
    clock = Clock()
    want = want_of(clock)
    want.phone("p", ["tg:1"])
    assert want.channels() == {"tg:1"}
    clock.t += liveaudio.PHONE_LEASE_S + liveaudio.WANT_GRACE_S + 1
    assert want.channels() == set()


def test_record_off_is_never_asked_for_a_phone():
    want = want_of(record_ok=lambda k: False)
    want.phone("p", ["tg:1"])
    assert want.channels() == set() and want.phone_only() == set()


# -- the listen's answer ----------------------------------------------------------------------------------------------

class Cad:
    def __init__(self, relay):
        self.live_relay, self.station_here = relay, lambda: True


class NoAlerts:
    def __init__(self):
        self.calls, self.log = [], lambda m: None

    def incidents_all(self):
        return [((0, i), {"id": str(i), "status": "active", "created_at": 5.0}) for i in self.calls]

    def alarms_all(self):
        return []

    def incoming_pages(self):
        return None


class Rig:
    def __init__(self, monkeypatch, memory=lambda: None):
        self.relay = liveaudio.Relay(liveaudio.Want())
        self.relay.station_live = lambda: True
        self.cad, self.reads = Cad(self.relay), NoAlerts()
        self.t = 100.0
        self.listens = listen_mod.Listens(memory=memory, mono=lambda: self.t)
        self.allowed = {"fm:FG1": "FG1", "fm:FG2": "FG2"}
        monkeypatch.setattr(self.listens, "_heard", lambda cad, x: {
            liveaudio.channel_of_source(k): {"key": k, "name": self.allowed[k], "first": False}
            for k in x.asked if k in self.allowed})
        self.good = True

    def open(self, device="d1", email="a@example.org", keys=("fm:FG1",), method="GET", **query):
        return self.listens.open(self.reads, self.cad, {"channel": list(keys), **query},
                                 Principal(device, email), lambda: self.good, {}, method)

    def ingest(self, sid, channel, seq=0, end=None):
        assert self.relay.want.channels()
        d = {"sid": sid, "key": channel, "start": time.time(), "kind": "fm"}
        d["chunks"] = [{"seq": seq, "t0": seq * 0.25, "ms": 250, "codec": "mulaw8k",
                        "data": base64.b64encode(b"\xff" * 2000).decode()}]
        if end:
            d["end"] = {"outcome": end, "clips": []}
        return self.relay.ingest({"streams": [d]}, "station")


def lines(chunk):
    return [json.loads(x) for x in chunk.split(b"\n") if x]


def test_a_listen_sends_its_first_line_then_the_transmission(monkeypatch):
    rig = Rig(monkeypatch)
    status, body, ctype, headers = rig.open(keys=("fm:FG1", "fm:SECRET"))
    assert status == 200 and ctype == "application/x-ndjson" and headers["Cache-Control"] == "no-store"
    it = iter(body)
    first = lines(next(it))[0]
    assert first["type"] == "listen" and first["channels"] == ["fm:FG1"] and first["refused"] == ["fm:SECRET"]
    assert first["waiting"] == [] and first["live_available"] is True
    channel = liveaudio.channel_of_source("fm:FG1")
    rig.ingest("s1", channel, end="dropped")
    got = lines(next(it))
    assert [g["type"] for g in got][0] == "stream" and got[0]["channel"] == "fm:FG1", got
    assert "audio" in [g["type"] for g in got] and got[-1]["type"] == "end"
    assert all(g["sid"] == "s1" for g in got)


def test_a_quiet_start_is_said_on_the_stream_line_and_only_then(monkeypatch):
    from jsonschema import Draft202012Validator
    from tests import openapi_spec as oas
    rig = Rig(monkeypatch)
    it = iter(rig.open()[1])
    next(it)
    chunk = {"seq": 0, "t0": 1002.5, "ms": 250, "codec": "mulaw8k", "data": base64.b64encode(b"\xff" * 2000).decode()}
    schema = oas.bundle({"$ref": "schemas/ListenLine.yaml"}, oas.SPEC_DIR / "openapi.yaml")
    for sid, more in (("s1", {"quiet_s": 2.5}), ("s2", {})):
        rig.relay.ingest({"streams": [{"sid": sid, "key": liveaudio.channel_of_source("fm:FG1"), "start": 1000.0, "kind": "fm",
                                       "chunks": [chunk], **more}]}, "station")
        got = next(x for x in lines(next(it)) if x["type"] == "stream")
        assert got["at"] == 1000.0 and {k: v for k, v in got.items() if k == "quiet_s"} == more
        assert not list(Draft202012Validator(schema).iter_errors(got))


def test_keep_renews_end_closes_and_a_lapse_closes(monkeypatch):
    rig = Rig(monkeypatch)
    body = rig.open()[1]
    it, lid = iter(body), None
    lid = lines(next(it))[0]["listen_id"]
    who = Principal("d1", "a@example.org")
    rig.t += 8
    assert rig.listens.keep(rig.cad, lid, who)[0] == 200
    assert rig.listens.keep(rig.cad, lid, Principal("other", "a@example.org"))[0] == 404
    assert rig.listens.end(rig.cad, lid, who) == (200, {"ended": True})
    assert lines(next(it)) == [{"type": "close", "reason": "ended"}]
    assert rig.listens.keep(rig.cad, lid, who)[0] == 404 and rig.listens.count() == 0
    it = iter(rig.open()[1])
    next(it)
    rig.t += listen_mod.LEASE_S + 1
    assert lines(next(it)) == [{"type": "close", "reason": "lapsed"}]


def test_signed_out_or_deactivated_ends_it_and_its_demand(monkeypatch):
    rig = Rig(monkeypatch)
    it = iter(rig.open()[1])
    next(it)
    rig.good = False
    rig.t += listen_mod.CHECK_S + 0.1
    assert lines(next(it)) == [{"type": "close", "reason": "revoked"}]
    assert not rig.relay.want._phones


def test_limits_a_newer_listen_of_the_phone_and_a_busy_hub(monkeypatch):
    pct = [0.0]
    rig = Rig(monkeypatch, memory=lambda: pct[0])
    old = iter(rig.open()[1])
    next(old)
    rig.open()                                                  # the same phone again: it supersedes
    assert rig.listens.count() == 1 and lines(next(old)) == [{"type": "close", "reason": "superseded"}]
    rig.open("d2")
    assert rig.open("d3")[0] == 429                             # two a person
    for i in range(listen_mod.TOTAL - 2):
        assert rig.open(f"x{i}", f"p{i}@example.org")[0] == 200
    assert rig.open("y", "y@example.org")[0] == 429
    assert rig.open("d1")[0] == 200                             # one already counted may still reopen
    rig2 = Rig(monkeypatch, memory=lambda: 90.0)
    assert rig2.open()[0] == 503 and rig2.listens.count() == 0


def test_head_and_nothing_allowed_open_nothing(monkeypatch):
    rig = Rig(monkeypatch)
    assert rig.open(method="HEAD")[1] == b""
    assert rig.open(keys=("fm:SECRET",))[0] == 404
    assert rig.listens.count() == 0 and not rig.relay.want._phones


def test_a_new_call_is_one_alert_line(monkeypatch):
    rig = Rig(monkeypatch)
    rig.reads.calls = [1]                                       # already open: not news
    it = iter(rig.open()[1])
    next(it)
    rig.reads.calls = [1, 2]
    rig.t += 3
    got = lines(next(it))
    assert [(g["kind"], g["id"]) for g in got if g["type"] == "alert"] == [("dispatch", "2")]


def test_phones_streams_are_not_in_the_consoles_push_and_rank_below_it(monkeypatch):
    rig = Rig(monkeypatch)
    rig.open(keys=("fm:FG2",))
    rig.relay.want.heartbeat("c", "person@example.org", ["fm:FG1"], True)
    a, b = (liveaudio.channel_of_source(k) for k in ("fm:FG1", "fm:FG2"))
    rig.ingest("s1", a)
    rig.ingest("s2", b)
    assert [s["channel"] for s in rig.relay.state()["streams"]] == ["FG1"]
    st = rig.relay.streams
    assert rig.relay._rank(b, "fm", 0.0) < rig.relay._rank(a, "fm", 0.0) and set(st) == {"s1", "s2"}


def test_a_listen_opening_while_another_reads_the_alerts_waits_for_the_finished_read():
    listens, reads = listen_mod.Listens(), NoAlerts()
    reading, finish = threading.Event(), threading.Event()

    def slow():
        reading.set()
        assert finish.wait(5)
        return [((0, 1), {"id": "1", "status": "active", "created_at": 5.0})]
    reads.incidents_all = slow
    who, got = Principal("d1", "a@example.org"), {}

    def ask(name, wait):
        got[name] = listens._sounding(reads, who, {}, wait=wait)
    first = threading.Thread(target=ask, args=("first", True))
    first.start()
    assert reading.wait(5)
    ask("in the loop", False)                                   # never held up, and never told half a read
    second = threading.Thread(target=ask, args=("second", True))
    second.start()
    second.join(0.2)
    assert second.is_alive() and got == {"in the loop": []}
    finish.set()
    first.join(5)
    second.join(5)
    assert got["first"] == got["second"] == [("dispatch", "1", 5.0)]


def test_a_long_backlog_is_written_in_pieces_of_at_most_64_kb(monkeypatch):
    rig = Rig(monkeypatch)
    channel = liveaudio.channel_of_source("fm:FG1")
    rig.relay.want.phone("earlier", [channel])
    for seq in range(240):                                      # a minute of one transmission
        rig.ingest("s1", channel, seq=seq)
    it = iter(rig.open()[1])
    next(it)
    pieces, got = [], []
    while len([x for x in got if x["type"] == "audio"]) < 240:
        pieces.append(next(it))
        got += lines(pieces[-1])
    assert len(pieces) > 5 and max(len(p) for p in pieces) <= listen_mod.PIECE_BYTES
    assert [x["seq"] for x in got if x["type"] == "audio"] == list(range(240))


class TreeCad(Cad):
    """The CAD as far as what may be heard goes."""

    def __init__(self, relay):
        super().__init__(relay)
        self.built, self.record = 0, {"FG1": True, "FG2": True}

    def comms_sources(self, q):
        self.built += 1
        return {"sources": [{"key": f"fm:{n}", "name": n, "ours": True, "service": "fire"} for n in ("FG1", "FG2")]}

    def source_rows(self):
        return []

    def channel_record(self, name):
        return self.record.get(name, False)


def test_listens_share_the_channel_tree_and_record_off_still_stops_at_once():
    relay, t = liveaudio.Relay(liveaudio.Want()), [100.0]
    relay.station_live = lambda: True
    cad, listens = TreeCad(relay), listen_mod.Listens(memory=lambda: None, mono=lambda: t[0])
    ids = []
    for n in range(3):
        who = Principal(f"d{n}", f"p{n}@example.org")
        body = listens.open(NoAlerts(), cad, {"channel": ["fm:FG1", "fm:FG2"]}, who, lambda: True, {}, "GET")[1]
        ids.append((next(iter(body)), who))
    first = [(lines(chunk)[0]["listen_id"], who) for chunk, who in ids]
    for lid, who in first:
        assert listens.keep(cad, lid, who)[1]["channels"] == ["fm:FG1", "fm:FG2"]
    assert cad.built == 1
    cad.record["FG2"] = False                                   # within the tree's two seconds
    assert listens.keep(cad, *first[0])[1]["channels"] == ["fm:FG1"] and cad.built == 1
    t[0] += listen_mod.TREE_S
    listens.keep(cad, *first[1])
    assert cad.built == 2


def backlog(monkeypatch, **kw):
    """A listen about to send a minute of one transmission on FG1, in several pieces; its first piece taken."""
    rig = Rig(monkeypatch)
    channel = liveaudio.channel_of_source("fm:FG1")
    rig.relay.want.phone("earlier", [channel, liveaudio.channel_of_source("fm:FG2")])
    for seq in range(240):
        rig.ingest("s1", channel, seq=seq)
    body = rig.open(**kw)[1]
    it = iter(body)
    lid = lines(next(it))[0]["listen_id"]
    assert [x["type"] for x in lines(next(it))][:2] == ["stream", "audio"]
    return rig, body, it, lid


def sign_out(rig, body, lid):
    rig.good = False


def end_it(rig, body, lid):
    rig.listens.end(rig.cad, lid, Principal("d1", "a@example.org"))


def open_again(rig, body, lid):
    rig.open()


def drain(rig, body, lid):
    body.stop = lambda: True


def lapse(rig, body, lid):
    rig.t += listen_mod.LEASE_S + 1


@pytest.mark.parametrize("stop,reason", [(sign_out, "revoked"), (end_it, "ended"), (open_again, "superseded"),
                                         (drain, "handover"), (lapse, "lapsed")])
def test_a_stop_part_way_through_a_backlog_sends_only_the_closing_line(monkeypatch, stop, reason):
    rig, body, it, lid = backlog(monkeypatch)
    stop(rig, body, lid)
    assert [lines(chunk) for chunk in itertools.islice(it, 3)] == [[{"type": "close", "reason": reason}]]
    if reason == "revoked":
        assert lid not in rig.relay.want._phones


def test_record_turned_off_part_way_through_a_backlog_sends_no_more_of_that_channel(monkeypatch):
    rig, body, it, lid = backlog(monkeypatch, keys=("fm:FG1", "fm:FG2"))
    monkeypatch.setattr(rig.relay.want, "record_ok", lambda key: key != "FG1")
    rig.t += listen_mod.QUIET_LINE_S + 0.5                               # nothing left to send: a quiet line
    rest = lines(next(it))
    assert not [x for x in rest if x.get("type") in ("audio", "stream", "end")], rest[:3]


def test_a_channel_taken_off_the_listen_part_way_through_a_backlog_sends_no_more_of_it(monkeypatch):
    rig, body, it, lid = backlog(monkeypatch, keys=("fm:FG1", "fm:FG2"))
    del rig.allowed["fm:FG1"]
    assert rig.listens.keep(rig.cad, lid, Principal("d1", "a@example.org"))[0] == 200
    rig.t += listen_mod.QUIET_LINE_S + 0.5
    rest = lines(next(it))
    assert not [x for x in rest if x.get("type") == "audio"], rest[:3]
