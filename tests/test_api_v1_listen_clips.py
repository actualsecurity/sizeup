"""Recordings in a listen and how a channel can be heard (#1394, feature listen_clips). Real CAD, relay and row shapes;
every name and id is invented and no audio is played."""
from __future__ import annotations

import base64
import json
import threading
import time
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator

from sizeup.api.v1 import listen as listen_mod
from sizeup.api.v1 import listenclips
from sizeup.api.v1.audio import Hearing
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.switches import Switches
from sizeup.cad.api import CadApi
from sizeup.cloud import liveaudio
from sizeup.cloud.hub import HubApp
from sizeup.config import P25_JOB
from sizeup.radio.am import AmReceiver, Extra
from sizeup.radio.fm import Channel, NfmReceiver
from tests import openapi_spec as oas
from tests import test_live_audio as fm
from tests import test_livep25 as p25
from tests.test_api_v1 import serve
from tests.test_api_v1_audio import COUNTY, ROWS, add, get, v1_for
from tests.test_api_v1_listen import NoAlerts, lines
from tests.test_api_v1_listen_load import phone, resolver, until
from tests.test_api_v1_reads import DOC, seed
from tests.test_cloud import hub_cfg
from tests.test_settings import post

COUNTY_TG, OTHER_TG, FM = f"p25:{COUNTY}:65001", "p25:example:65010", "fm:Example Fire"


def row(label, state="ok", **kw):
    return {"label": label, "state": state, **kw}


def report(systems=(COUNTY, "example"), rows=None):
    rows = [row("Example Fire"), row(P25_JOB), row("Example P25", system="example")] if rows is None else rows
    lane = {"p25": {"systems": list(systems)}} if systems is not None else {}
    return {"caps": ["live_audio"], "radios": rows, "live_audio": lane}


class Wall:
    """The real clock, which seed() may move on."""

    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return time.time() + self.t


@pytest.fixture
def cad(tmp_path):
    wall = Wall()
    c, c.ids = seed(tmp_path, clock=wall)
    wall.t = 0.0                                          # (the relay's clock: the real one)
    c.audio, c.status, c.here = {}, report(), True
    c.source_rows = lambda: ROWS
    c.channel_record = lambda label: True
    c.has_clip = lambda cid: cid in c.audio
    c.station_here = lambda: c.here
    c.station_report = lambda: c.status
    c.live_relay = liveaudio.Relay(liveaudio.Want())
    c.live_relay.station_live = lambda: True
    for key in (COUNTY_TG, OTHER_TG, FM):                            # heard before, so listed
        add(c, key, "earlier-" + key.replace(":", "-"), ago=900)
    return c


def said(c, key, cid, ago=4.2, **kw):
    """A transmission of 4.2 s that was keyed `ago` seconds ago, with its audio."""
    add(c, key, cid, ago=ago, **kw)
    c.audio[cid] = b"x"
    return c.store.one("SELECT start FROM radio_traffic WHERE id = ?", (cid,))["start"]


# -- hear -------------------------------------------------------------------------------------------------------------

def how(c, channel=FM):
    return Hearing(c).of(channel)


def test_hear_is_the_first_row_of_the_table_that_fits(cad):
    assert how(cad) == ("live", None) and how(cad, COUNTY_TG) == ("live", None) and how(cad, OTHER_TG) == ("live", None)
    cad.live_relay.station_live = lambda: False
    assert how(cad) == ("after", None)
    cad.live_relay.station_live = lambda: True
    cad.status = report(systems=(COUNTY,))
    assert how(cad, OTHER_TG) == ("after", None) and how(cad, COUNTY_TG) == ("live", None)
    cad.status = report(systems=None)                               # no system streams, or an older station
    assert how(cad, COUNTY_TG) == ("after", None) and how(cad) == ("live", None)
    cad.here = False
    assert how(cad) == ("none", "station_away")
    cad.status = None                                               # nothing reported to this process yet
    assert how(cad) == (None, None)
    for bad in ({"radios": 5, "live_audio": "x"}, {"radios": [None, 5, {}], "live_audio": {"p25": []}}):
        cad.status, cad.here = bad, True
        assert how(cad) == (None, None) and how(cad, COUNTY_TG) == (None, None)


@pytest.mark.parametrize("state,want", [("ok", ("live", None)), ("off", ("none", "no_receiver")),
                                        ("absent", ("none", "no_receiver")), ("ambiguous", ("none", "no_receiver")),
                                        ("down", ("none", "no_receiver")), ("starting", (None, None))])
def test_a_receivers_state_decides(cad, state, want):
    cad.status = report(rows=[row("Example Fire", state), row(P25_JOB, state), row("Example P25", state, system="example")])
    assert how(cad) == how(cad, COUNTY_TG) == how(cad, OTHER_TG) == want
    cad.status = report(rows=[])
    assert how(cad) == how(cad, COUNTY_TG) == how(cad, OTHER_TG) == (None, None)


def test_hear_from_the_rows_the_receivers_really_send(cad):
    fm = NfmReceiver("rtl_fm", "1", None, Channel(453.1, "Example Fire"), lambda *a: None)
    tower = AmReceiver("rtl_fm", "2", None, Channel(118.5, "Example Tower"), lambda *a: None,
                       also=[Extra(121.8, "Example Ground", 0, 24)], multichannel=True)
    fm._absent("SDR '1' not plugged in")
    cad.status = report(rows=[fm.status()])
    assert how(cad) == ("none", "no_receiver")
    carried = tower.status()
    assert {f["label"] for f in carried["freqs"]} >= {"Example Tower"} and "elsewhere" in carried["freqs"][0]
    # one dongle carrying another channel: its row, `ok`, is that channel's receiver too
    carried.update(state="ok", freqs=[dict(carried["freqs"][0]),
                                      dict(carried["freqs"][0], label="Example Ground", elsewhere=False)])
    cad.status = report(rows=[carried])
    assert how(cad, "airband:Example Ground") == ("live", None)
    carried["freqs"][1]["elsewhere"] = True
    assert how(cad, "airband:Example Ground") == (None, None)


def test_the_list_says_it_only_with_the_feature(cad):
    cad.status = report(systems=(COUNTY,))
    for flags in ({"listen": True}, {"listen_clips": True}):
        items = json.loads(get(v1_for(cad, **flags), "/api/v1/channels")[1])["items"]
        assert not any("hear" in i or "hear_why" in i for i in items)
    v1 = v1_for(cad, listen=True, listen_clips=True)
    body = json.loads(get(v1, "/api/v1/channels")[1])
    assert not list(Draft202012Validator(oas.response_schema(DOC, "GET", "/api/v1/channels", 200)).iter_errors(body))
    heard = {i["key"]: (i.get("hear"), i.get("hear_why")) for i in body["items"]}
    assert heard[COUNTY_TG] == ("live", None) and heard[OTHER_TG] == ("after", None)
    cad.here = False
    later = json.loads(get(v1, "/api/v1/channels")[1])
    assert later["rev"] != body["rev"] and {i["hear_why"] for i in later["items"]} == {"station_away"}


# -- what a listen has had --------------------------------------------------------------------------------------------

def a_row(cid="r1", start=100.0, dur=4.0):
    return {"id": cid, "source": FM, "start": start, "stop": start + dur, "ended": start + dur, "emergency": False}


def nothing(sid):
    return False


def had(sent, sid, start, *parts, channel="c", began=None):
    """A stream that began at `began` (its first piece's time) went out in pieces of 250 ms, with these parts of air time
    in it: what lies between two of them is lost, its seqs too."""
    began = parts[0][0] if began is None and parts else start if began is None else began
    pieces = [(round((at - began) / 0.25), at, min(at + 0.25, to))
              for a, to in parts for at in (a + n * 0.25 for n in range(int((to - a) / 0.25 + 0.99)))]
    sent.stream(sid, channel, start, pieces)


def test_never_one_heard_live_and_a_partly_heard_one_from_where_live_stopped():
    sent = listenclips.Sent(0.0)
    had(sent, "s", 100.0, (100.0, 104.0))
    assert sent.from_s(a_row(), "c", nothing) is None                        # whole
    assert sent.from_s(a_row("r2", 99.7, 5.0), "c", nothing) is None          # within a second
    assert sent.from_s(a_row("r3", 100.0, 9.0), "c", nothing) == 4.0          # lost part way
    assert sent.from_s(a_row("r3", 100.0, 9.0), "c", nothing) is None         # named once
    assert sent.from_s(a_row("r4", 104.0, 3.0), "c", nothing) == 0.0          # the next one only touches it
    assert sent.from_s(a_row("r5", 96.0, 4.0), "c", nothing) == 0.0           # and the one before
    assert sent.from_s(a_row("r6"), "other", nothing) == 0.0


def test_a_row_waits_while_its_stream_is_still_sending():
    sent = listenclips.Sent(0.0)
    had(sent, "s", 100.0, (100.0, 101.0))
    going = {"s"}
    assert sent.from_s(a_row(), "c", going.__contains__) is None and not sent.ids
    had(sent, "s", 100.0, (101.0, 104.0), began=100.0)
    going.clear()
    assert sent.from_s(a_row(), "c", going.__contains__) is None and "r1" in sent.ids
    had(sent, "t", 200.0)                                                    # announced, no audio yet
    assert sent.from_s(a_row("r2", 200.0), "c", {"t"}.__contains__) is None
    assert sent.from_s(a_row("r2", 200.0), "c", nothing) == 0.0               # and none came


@pytest.mark.parametrize("parts,want", (
    ([(105, 110)], 0.0),                                        # the radio session's case: live from 5 s in
    ([(100.4, 110)], 0.0), ([(100.25, 110)], None),             # a word of its start, or a piece
    ([(100, 103), (106, 110)], 3.0), ([(100, 103), (103.5, 110)], None),    # its middle
    ([(100, 103), (106, 107), (108, 110)], 3.0),                # the first of two
    ([(105, 107)], 0.0), ([(100, 104)], 4.0), ([(100, 109.25)], None),      # both ends, the end alone, its last second
    ([(100, 110)], None)))
def test_a_part_that_was_not_sent_names_it_from_where_the_first_one_begins(parts, want):
    sent = listenclips.Sent(0.0)
    had(sent, "s", 100.0, *parts, began=100.0)
    assert sent.from_s(a_row(dur=10.0), "c", nothing) == want
    assert sent.from_s(a_row(dur=10.0), "c", nothing) is None                 # once


def test_a_start_that_was_only_silence_is_not_missed():
    for silent, want in ((4.9, None), (2.0, 2.0)):
        sent = listenclips.Sent(0.0)
        sent.stream("s", "c", 100.0, [(0, 105.0, 110.0)], silent=silent)
        assert sent.from_s(a_row(dur=10.0), "c", nothing) == want


def test_the_silence_a_stream_says_it_left_out_is_not_missed():
    chunks = [(n, b"", 0, 0.25, 103.0 + n * 0.25) for n in range(28)]        # 100 to 110, live from 3 s in
    for quiet, want in (({"quiet_s": 3.0}, None), ({"quiet_s": 1.0}, 1.0), ({"quiet_s": 0.0}, 0.0), ({}, 0.0)):
        st = SimpleNamespace(sid="s", channel="c", start=100.0, until=110.0, first_at=103.0, chunks=chunks, **quiet)
        sent = listenclips.Sent(0.0)
        sent.follow(st, len(chunks))
        assert sent.from_s(a_row(dur=10.0), "c", nothing) == want, quiet


def test_times_that_jump_with_no_piece_missing_are_a_pause_and_jitter_is_nothing():
    sent = listenclips.Sent(0.0)
    sent.stream("s", "c", 100.0, [(0, 99.8, 100.05), (1, 100.05, 100.3), (2, 103.0, 103.25), (3, 103.24, 103.5)])
    assert sent.spans["s"].parts == [[99.8, 103.5]]                          # (FM, back within its window)
    assert sent.from_s(a_row(dur=3.5), "c", nothing) is None
    pieces = [(n, 200.0 + n * 0.1795 + (n % 3) * 0.004, 200.18 + n * 0.1795) for n in range(50) if n not in (7, 20, 33)]
    sent.stream("p", "c", 200.0, pieces)                                     # (P25: a datagram lost here and there)
    assert len(sent.spans["p"].parts) == 1 and sent.from_s(a_row("r2", 200.0, 9.0), "c", nothing) is None


def test_a_cut_stream_offered_again_is_the_same_transmission_and_the_next_one_is_not():
    sent = listenclips.Sent(0.0)
    had(sent, "s", 100.0, (100.0, 102.0))
    had(sent, "s.2", 100.0, (105.0, 110.0))
    assert sent.from_s(a_row(dur=10.0), "c", nothing) == 2.0
    had(sent, "a", 200.0, (200.0, 203.0))                                    # a whole call's clip: two transmissions,
    had(sent, "b", 206.0, (206.0, 210.0))                                    # nobody talking between them
    assert sent.from_s(a_row("r2", 200.0, 10.0), "c", nothing) is None
    had(sent, "d", 306.0, (306.0, 310.0))                                    # the first of two never came live
    assert sent.from_s(a_row("r3", 300.0, 10.0), "c", nothing) == 0.0
    had(sent, "e", 400.0, (400.0, 403.0))
    had(sent, "f", 404.0, (407.0, 410.0))                                    # the second came late
    assert sent.from_s(a_row("r4", 400.0, 10.0), "c", nothing) == 4.0


# (with the pieces the station's own code makes)

def sent_of(start, docs):
    sent = listenclips.Sent(0.0)
    sent.stream("s", "c", start, [(d["seq"], d["t0"], d["t0"] + d["ms"] / 1000) for d in docs])
    return sent


def named(sent, start, stop):
    return sent.from_s(a_row(start=start, dur=stop - start), "c", nothing)


def test_fm_heard_whole_is_never_named_also_over_a_fade():
    r = fm.Rig()
    r.feed(fm.TX)
    [seg], [meta], [got] = r.segs, r.sink.admits, r.sink.chunks.values()
    docs = [d for _, d in got]
    assert named(sent_of(meta["start"], docs), seg.start, seg.end) is None
    assert named(sent_of(meta["start"], docs[8:]), seg.start, seg.end) == 0.0
    r = fm.Rig("South 2", "paging", hang_s=1.5, continue_s=3.0)              # one page, its carrier gone for 2.2 s
    page = fm.keyed(fm.np.concatenate([fm.tone(349.1, 1.0), fm.tone(311.1, 3.0), fm.voice(2.0)]))
    r.feed(fm.np.concatenate([fm.hiss(3.0), page, fm.hiss(2.2), fm.keyed(fm.voice(2.0)), fm.hiss(2.0)]))
    [meta], [got] = r.sink.admits, r.sink.chunks.values()
    assert len(r.segs) == 2
    assert named(sent_of(meta["start"], [d for _, d in got]), r.segs[0].start, r.segs[1].end) is None


@pytest.mark.parametrize("lost,want", (((), None), ((9,), None), ((9, 10, 11, 12, 13), 1.62), ((0, 1, 2), 0.0)))
def test_p25_datagrams_lost_on_the_way(lost, want):
    chunks = []
    sink = SimpleNamespace(admit=lambda meta: True, chunk=lambda sid, doc: chunks.append(doc) or True)
    rx = p25.LiveP25("/nonexistent", p25.SYSTEMS, lambda s, tg: True, lambda s, tg: "", log=lambda m: None)
    rx.sink, rx.want = sink, SimpleNamespace(wants=lambda key: True)
    for n, dg in enumerate([None, *p25.blocks(p25.A_HI | 1, p25.voice(48000))]):
        if n - 1 not in lost:
            rx.feed(p25.d_start() if dg is None else dg)
    start = p25.T0_MS / 1000
    assert named(sent_of(start, chunks), start, start + 6.0) == want


def test_only_the_recording_that_has_the_missing_part_is_named():
    sent = listenclips.Sent(0.0)
    had(sent, "s", 100.0, (105.0, 110.0))                                    # one stream, cut into two recordings
    assert sent.from_s(a_row("r1", 100.0, 4.8), "c", nothing) == 0.0
    assert sent.from_s(a_row("r2", 105.0, 5.0), "c", nothing) is None


def test_the_parts_of_a_stream_are_bounded():
    sent = listenclips.Sent(0.0)
    had(sent, "s", 100.0, *((100.0 + n * 2, 101.0 + n * 2) for n in range(100)))
    assert len(sent.spans["s"].parts) == listenclips.MAX_PARTS and sent.spans["s"].until == 299.0
    assert sent.from_s(a_row(dur=199.0), "c", nothing) == 1.0


def test_what_a_listen_remembers_is_bounded_and_forgetting_never_repeats():
    sent = listenclips.Sent(0.0)
    for n in range(listenclips.MAX_SPANS + 50):
        had(sent, f"s{n}", 1000.0 + n * 10, (1000.0 + n * 10, 1004.0 + n * 10))
    assert len(sent.spans) == listenclips.MAX_SPANS and sent.forgot == 1004.0 + 49 * 10
    assert sent.from_s(a_row("old", 1000.0), "c", nothing) is None
    sent.from_s(a_row("new", 9000.0), "c", nothing)
    sent.prune(20000.0, 0.0, nothing)
    assert not sent.spans and not sent.ids


# -- the listen -------------------------------------------------------------------------------------------------------

class Rig:
    def __init__(self, cad):
        self.cad, self.t, self.reads = cad, 100.0, NoAlerts()
        self.listens = listen_mod.Listens(memory=lambda: None, mono=lambda: self.t, clock=cad.clock)

    def open(self, keys=(FM,), device="d1", clips=True, **query):
        query.setdefault("recordings", ["true"])
        who = Principal(device, f"{device}@example.org")
        got = self.listens.open(self.reads, self.cad, {"channel": list(keys), **query}, who, lambda: True,
                                {"listen_clips": clips}, "GET")
        if got[0] != 200:
            return got
        it = iter(got[1])
        next(it)
        return it

    def next(self, it) -> list:
        """What the listen says a moment later (a quiet line when nothing is due)."""
        self.t += listen_mod.QUIET_LINE_S + 0.1
        self.keep_all()
        return lines(next(it))

    def keep_all(self):
        for x in list(self.listens._open.values()):
            self.listens.keep(self.cad, x.id, x.principal)

    def recordings(self, it) -> list:
        return [x for x in self.next(it) if x["type"] == "recording"]

    def ingest(self, sid, label, start, secs, end=None, closed=False, only=lambda q: True):
        """only: the seqs that reach the hub."""
        chunks = [{"seq": q, "t0": start + q * 0.25, "ms": 250, "codec": "mulaw8k",
                   "data": base64.b64encode(b"\xff" * 2000).decode()} for q in range(int(secs * 4)) if only(q)]
        d = {"sid": sid, "key": f"fm:{label}", "start": start, "kind": "fm", "chunks": chunks}
        if end:
            d["end"] = {"outcome": end, "clips": []}
        if closed:
            d["closed"] = True
        self.cad.live_relay.ingest({"streams": [d]}, "station")


def test_a_channel_that_cant_stream_is_named_as_recordings_and_takes_no_room(cad):
    cad.status = report(systems=())
    rig = Rig(cad)
    it = rig.open(keys=(COUNTY_TG, FM))
    assert cad.live_relay.want.channels() == {FM}                  # the talkgroup isn't asked of the station
    said(cad, COUNTY_TG, "c1", ago=4.2)
    got = rig.recordings(it)
    assert [(g["channel"], g["id"], g["from_s"], g["dur_s"]) for g in got] == [(COUNTY_TG, "c1", 0.0, 4.2)]
    schema = oas.bundle({"$ref": "schemas/ListenLine.yaml"}, oas.SPEC_DIR / "openapi.yaml")
    assert not list(Draft202012Validator(schema).iter_errors(got[0]))
    assert rig.recordings(it) == []                                 # once


def test_only_a_listen_that_asks_with_the_feature_gets_any(cad):
    said_ids = []
    for n, kw in enumerate(({"clips": False}, {"recordings": []}, {"recordings": ["false"]})):
        rig = Rig(cad)
        it = rig.open(device=f"d{n}", **kw)
        said(cad, FM, f"f{n}", ago=4.2)
        said_ids += rig.recordings(it)
        assert rig.listens.fresh.reads == 0                          # nobody asked: the log isn't read
    assert said_ids == []
    for bad in ({"recordings": ["yes"]}, {"since": ["now"]}):
        with pytest.raises(Exception, match="recordings|since"):
            Rig(cad).open(**bad)


def test_heard_live_is_never_named_however_late_its_clip(cad):
    rig = Rig(cad)
    it = rig.open()
    start = cad.clock() - 4.2
    rig.ingest("s1", "Example Fire", start, 4.0, closed=True)        # its audio over, no clip named, no end yet
    assert "audio" in [x["type"] for x in rig.next(it)]
    said(cad, FM, "c1", start=start, end=start + 4.2)            # its clip, a whole call later: the same air time
    assert rig.recordings(it) == []
    rig.ingest("s1", "Example Fire", start, 0, end="lost")
    said(cad, FM, "c1-again", start=start, end=start + 4.2)
    assert rig.recordings(it) == []


def test_what_lands_while_the_listen_waits_is_not_named_and_sent_too(cad, monkeypatch):
    rig = Rig(cad)
    it = rig.open()
    rig.next(it)
    start, relay, landed = cad.clock() - 4.2, cad.live_relay, []
    cad.comms.on_row = None                                    # the read's row (one handed in wakes the wait anyway)
    said(cad, FM, "c1", start=start, end=start + 4.2)          # the row is read before the wait ...

    def wait(timeout=None):                                    # ... and its stream lands during it
        if not landed:
            landed.append(True)
            rig.ingest("s1", "Example Fire", start, 4.0, closed=True)
        return True
    monkeypatch.setattr(relay.cond, "wait", wait)
    got = rig.next(it) + rig.next(it)
    assert landed and "audio" in [x["type"] for x in got]
    assert not [x for x in got if x["type"] == "recording"]


def test_a_lost_stream_is_named_from_where_it_stopped(cad):
    rig = Rig(cad)
    it = rig.open()
    start = cad.clock() - 4.2
    rig.ingest("s1", "Example Fire", start, 1.0, end="lost")
    rig.next(it)
    said(cad, FM, "c1", start=start, end=start + 4.2)
    got = rig.recordings(it)
    assert [g["id"] for g in got] == ["c1"] and got[0]["from_s"] == pytest.approx(1.0, abs=0.01)


@pytest.mark.parametrize("only,want", ((lambda q: q >= 16, 0.0), (lambda q: not 8 <= q < 20, 2.0), (lambda q: q != 8, None)))
def test_a_stream_that_started_late_or_has_a_gap_is_named_over_the_listen(cad, only, want):
    rig = Rig(cad)
    it = rig.open()
    start = cad.clock() - 10.0
    rig.ingest("s1", "Example Fire", start, 10.0, only=only)
    assert "audio" in [x["type"] for x in rig.next(it)]
    said(cad, FM, "c1", start=start, end=start + 10.0)
    assert rig.recordings(it) == []                                          # it may still go on
    rig.ingest("s1", "Example Fire", start, 0, end="lost")
    got = rig.recordings(it) + rig.recordings(it)
    assert [g["from_s"] for g in got] == ([] if want is None else [pytest.approx(want, abs=0.01)])


def test_a_phone_that_reopens_has_what_it_had_before(cad):
    rig = Rig(cad)
    it = rig.open()                                                          # (or the relay takes no stream of it)
    start = cad.clock() - 10.0
    rig.ingest("s1", "Example Fire", start, 6.0)
    rig.next(it)
    st = cad.live_relay.streams["s1"]
    for trimmed, have, want in ((0, 0, []), (0, 20, []), (12, 20, []), (12, 0, [0.0]), (20, 8, [0.0])):
        while st.first_seq < trimmed:                                        # (the ring keeps only the newest)
            cad.live_relay._pop(st)
        sent = listenclips.Sent(0.0)
        sent.follow(st, sum(c[0] >= have for c in st.chunks), have)
        got = sent.from_s(a_row(f"r{trimmed}", start, 6.0), st.channel, nothing)
        assert ([] if got is None else [got]) == want, (trimmed, have)


def test_nothing_old_nothing_from_before_and_since_on_reopen(cad):
    said(cad, FM, "old", ago=90)
    said(cad, FM, "before", ago=20)
    rig = Rig(cad)
    it = rig.open()
    add(cad, FM, "silent", ago=4.2)                                    # no audio yet
    assert rig.recordings(it) == []
    cad.audio["silent"] = b"x"
    assert [g["id"] for g in rig.recordings(it)] == ["silent"]        # once it has it
    again = rig.open(since=[f"{cad.clock() - 3600:.3f}"])
    assert [g["id"] for g in rig.recordings(again)] == ["before", "silent"]


def test_record_off_and_another_channel_are_not_named(cad):
    rig = Rig(cad)
    it = rig.open()
    said(cad, COUNTY_TG, "other", ago=4.2)
    said(cad, FM, "off", ago=4.2)
    cad.channel_record = lambda label: False
    assert not [x for x in rig.next(it) if x["type"] == "recording"]


def test_the_stations_clock_is_set_right_by_its_skew(cad):
    cad.station_skew = lambda: 600.0                                  # the station is ten minutes behind
    rig = Rig(cad)
    it = rig.open()
    said(cad, FM, "c1", ago=604.2)
    assert [g["id"] for g in rig.recordings(it)] == ["c1"]


def test_the_log_is_read_once_for_all_listens(cad):
    rig = Rig(cad)
    its = [rig.open(device=f"d{n}") for n in range(20)]
    for i in range(30):
        said(cad, FM, f"c{i}", ago=4.2)
    rig.t += listenclips.READ_S + 0.1
    before = rig.listens.fresh.reads
    got = [lines(next(it)) for it in its]
    assert rig.listens.fresh.reads == before + 1
    assert all(len([x for x in g if x["type"] == "recording"]) == 30 for g in got)
    assert all(len(x.sent.ids) == 30 for x in rig.listens._open.values())
    plan = cad.store.q("EXPLAIN QUERY PLAN SELECT t.id FROM radio_traffic t WHERE t.start > 0 ORDER BY t.start DESC LIMIT 5")
    assert "radio_traffic_start" in str(plan)


def test_listen_clips_needs_listen():
    from sizeup import config
    with pytest.raises(config.ConfigError):
        config._mobile({"mobile": {"features": ["auth", "media", "listen_clips"]}}, "hub")
    config._mobile({"mobile": {"features": ["auth", "media", "listen", "listen_clips"]}}, "hub")


# -- over real sockets ------------------------------------------------------------------------------------------------

def test_many_listens_with_recordings_get_each_once_and_leave_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(listen_mod, "LEASE_S", 4.0)
    app = HubApp(hub_cfg(tmp_path), log=lambda m: None)
    cad, relay = app.cad, app.hub.relay
    for n in range(12):
        post(cad, "users", action="add", name=f"Phone {n}", email=f"phone{n}@example.org", role="viewer")
    add(cad, FM, "before", ago=200)
    monkeypatch.setattr(relay, "station_live", lambda: False)          # nothing can be told live
    cad.has_clip = lambda cid: True
    srv, url = serve(role="hub", cad=CadApi(cad), live=relay, mobile_resolver=resolver,
                     mobile=Switches(lambda: True, lambda: {"media": True, "listen": True, "listen_clips": True}))
    socks, threads_before = [], threading.active_count()
    try:
        port = srv.httpd.server_address[1]
        socks = [phone(port, n) for n in range(12)]                     # asked without `recordings`: none
        for s in socks:
            until(s, b'"type":"listen"')
        asking = []
        for n in range(12):
            s = phone(port, n, query="&recordings=true")
            until(s, b'"type":"listen"')
            asking.append(s)
        socks += asking
        for i in range(5):
            add(cad, FM, f"new-{i}", ago=4.2)
        for s in asking:
            got = until(s, b"new-4")
            assert [got.count(f'"new-{i}"'.encode()) for i in range(5)] == [1] * 5 and b'"before"' not in got
        listens = srv.httpd.RequestHandlerClass.v1.reads.listens
        for s in socks:
            s.close()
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


def test_a_row_is_named_as_it_is_written_without_another_read(cad):
    rig = Rig(cad)
    it = rig.open()
    assert rig.recordings(it) == []
    reads = rig.listens.fresh.reads
    rig.listens.fresh.mono = lambda: rig.t                      # the read is not due again
    rig.listens.fresh._at = rig.t + 1e6
    said(cad, FM, "now", ago=4.2)
    said(cad, FM, "silent", ago=2.0)
    del cad.audio["silent"]                                     # no audio: never named
    assert [g["id"] for g in rig.recordings(it)] == ["now"]
    assert rig.listens.fresh.reads == reads and rig.recordings(it) == []


def test_a_waiting_listen_is_woken_by_the_row(cad):
    rig = Rig(cad)
    it = rig.open()
    got = []

    def listen():
        for chunk in it:
            got.extend((time.monotonic(), x) for x in lines(chunk) if x["type"] == "recording")
            if got:
                return
    reader = threading.Thread(target=listen, daemon=True)
    reader.start()
    time.sleep(0.3)                                             # waiting on the relay, up to a second
    began = time.monotonic()
    cad.audio["woken"] = b"x"
    add(cad, FM, "woken", ago=4.2)
    reader.join(5)
    assert got and got[0][1]["id"] == "woken" and got[0][0] - began < 0.4


def test_one_keyed_a_moment_ago_waits_for_its_stream_to_have_had_time(cad):
    rig = Rig(cad)
    it = rig.open()
    rig.listens.fresh.mono = lambda: rig.t
    rig.recordings(it)
    rig.listens.fresh._at = rig.t + 1e6                        # no read
    cad.audio["brief"] = b"x"
    add(cad, FM, "brief", start=cad.clock() - 0.5, end=cad.clock())
    assert rig.recordings(it) == []
    cad.clock.t += 1.5
    assert [g["id"] for g in rig.recordings(it)] == ["brief"]


def test_a_recording_names_who_talked_when_its_row_does(cad):
    rig = Rig(cad)
    it = rig.open()
    said(cad, FM, "named", ago=4.2)
    assert [g["unit"] for g in rig.recordings(it)] == ["E99"]
    said(cad, FM, "nobody", ago=2.0, unit="")
    got = rig.recordings(it)
    assert [g["id"] for g in got] == ["nobody"] and "unit" not in got[0]


def test_a_row_handed_in_says_who_talked_too(cad):
    rig = Rig(cad)
    it = rig.open()
    rig.recordings(it)
    rig.listens.fresh.mono = lambda: rig.t
    rig.listens.fresh._at = rig.t + 1e6                        # no read
    said(cad, FM, "handed", ago=4.2)
    assert [(g["id"], g["unit"]) for g in rig.recordings(it)] == [("handed", "E99")]
