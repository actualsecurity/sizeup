"""Contract #1037: `closed` is sent only when every chunk of the stream was sent. A stream the station cuts or whose
chunks it drops is never marked closed (its end says `lost`)."""
from __future__ import annotations

from sizeup.cloud import livelane
from tests.test_live_audio import Clock, FakeClient, chunk, lane, meta

LOST = {"outcome": "lost", "clips": []}


def two(clock):
    ln = lane(clock, want=("fm:FG1", "paging:S2"))
    assert ln.admit(meta("FG1-1")) and ln.chunk("FG1-1", chunk(0))
    return ln


def full(monkeypatch):
    monkeypatch.setattr(livelane, "MAX_STREAMS", 1)


def test_cut_after_close_before_the_post_sends_lost_and_no_closed(monkeypatch):
    full(monkeypatch)
    clock = Clock(0.0)
    ln = two(clock)
    assert ln.chunk("FG1-1", chunk(1)) and ln.close("FG1-1")
    assert ln.admit(meta("S2-1", "paging", "S2"))                       # a higher tier takes the cap: FG1-1 is cut
    c = FakeClient()
    assert ln.send_once(c)
    by = {s["sid"]: s for s in c.bodies[0]["streams"]}
    assert by["FG1-1"]["chunks"] == [] and by["FG1-1"]["end"] == LOST and "closed" not in by["FG1-1"]


def test_cut_after_the_closing_post_keeps_the_closed_already_sent(monkeypatch):
    full(monkeypatch)
    clock = Clock(0.0)
    ln = two(clock)
    assert ln.close("FG1-1")
    c = FakeClient()
    assert ln.send_once(c) and c.bodies[0]["streams"][0]["closed"] is True and ln._streams["FG1-1"].closed_at is not None
    assert ln.admit(meta("S2-1", "paging", "S2"))
    assert ln.send_once(c)
    by = {s["sid"]: s for s in c.bodies[1]["streams"]}
    assert by["FG1-1"]["end"] == LOST and by["FG1-1"]["closed"] is True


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
