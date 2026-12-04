"""Contract #1037: `closed` is sent only when every chunk of the stream was sent. A stream the station cuts or whose
chunks it drops is never marked closed (its end says `lost`)."""
from __future__ import annotations

import pytest

from sizeup.cloud import livelane
from tests.test_live_audio import Clock, FakeClient, chunk, lane, meta

LOST = {"outcome": "lost", "clips": []}


def two(clock):
    ln = lane(clock, want=("fm:FG1", "fm:S2"))
    assert ln.admit(meta("FG1-1")) and ln.chunk("FG1-1", chunk(0))
    return ln


def full(monkeypatch):
    monkeypatch.setattr(livelane, "MAX_STREAMS", 1)


def test_cut_before_close_sends_lost_and_no_closed(monkeypatch):
    full(monkeypatch)
    clock = Clock(0.0)
    ln = two(clock)
    assert ln.chunk("FG1-1", chunk(1))
    assert ln.admit(meta("S2-1", "paging", "S2"))                       # a higher tier takes the cap: FG1-1 is cut
    assert not ln.close("FG1-1")                                        # its audio's end comes after: never closed
    c = FakeClient()
    assert ln.send_once(c)
    by = {s["sid"]: s for s in c.bodies[0]["streams"]}
    assert by["FG1-1"]["chunks"] == [] and by["FG1-1"]["end"] == LOST and "closed" not in by["FG1-1"]


@pytest.mark.parametrize("posted", [False, True])
def test_a_closed_stream_holds_no_slot_so_the_cap_never_cuts_it(monkeypatch, posted):
    """(#1036 PR 4) Closed before or after its closing post: the cap has room, the closed stream is untouched."""
    full(monkeypatch)
    clock = Clock(0.0)
    ln = two(clock)
    assert ln.chunk("FG1-1", chunk(1)) and ln.close("FG1-1")
    c = FakeClient()
    if posted:
        assert ln.send_once(c) and ln._streams["FG1-1"].closed_at is not None
    assert ln.admit(meta("S2-1", "paging", "S2")) and ln.counts["cut"] == 0
    assert not ln.admit(meta("S2-2", "paging", "S2"))                   # the one slot is S2-1's now
    s = ln._streams["FG1-1"]
    assert not s.cut and s.end is None and s.meta["closed"] is True
    ln.end("FG1-1", {"outcome": "clip", "clips": [{"id": "FG1-1", "offset_s": 0.0, "dur_s": 0.75}]})
    assert ln.send_once(c)
    last = {x["sid"]: x for x in c.bodies[-1]["streams"]}["FG1-1"]
    assert last["closed"] is True and last["end"]["outcome"] == "clip"            # its own end, never lost


def test_a_closed_streams_late_chunk_drop_means_no_closed():
    clock = Clock(0.0)
    ln = two(clock)
    assert ln.close("FG1-1")
    clock.t += livelane.CHUNK_MAX_AGE_S + 1                             # the chunk is too old to send
    c = FakeClient()
    assert ln.send_once(c)
    [s] = c.bodies[0]["streams"]
    assert s["chunks"] == [] and s["end"] == LOST and "closed" not in s


def test_overflow_before_close_means_no_closed():
    clock = Clock(0.0)
    ln = lane(clock)
    assert ln.admit(meta("FG1-1"))
    for i in range(livelane.STREAM_CHUNKS + 1):
        ln.chunk("FG1-1", chunk(i))
    assert not ln.close("FG1-1")
    c = FakeClient()
    assert ln.send_once(c)
    [s] = c.bodies[0]["streams"]
    assert len(s["chunks"]) == livelane.STREAM_CHUNKS and s["end"] == LOST and "closed" not in s


def test_a_hub_stop_keeps_closed_out_of_any_post():
    clock = Clock(0.0)
    ln = two(clock)
    ln.close("FG1-1")
    assert ln.stop(["FG1-1"]) == 1
    assert "closed" not in ln._streams["FG1-1"].meta
    assert not ln.send_once(FakeClient())


def test_the_normal_case_is_closed_with_its_last_chunk():
    clock = Clock(0.0)
    ln = two(clock)
    assert ln.chunk("FG1-1", chunk(1)) and ln.close("FG1-1")
    c = FakeClient()
    assert ln.send_once(c)
    [s] = c.bodies[0]["streams"]
    assert s["closed"] is True and [d["seq"] for d in s["chunks"]] == [0, 1] and "end" not in s
