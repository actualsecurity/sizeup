"""#1036 PR 4: the station lane's cap (8 streams with audio flowing; closed ones hold no slot) and its ranks: a wanted
key's level (Priority > Normal; an emergency ranks as Priority, only on a wanted key; an unwanted one is never
streamed), then the kind (paging > fire traffic = P25 > airband). A higher rank cuts the lowest rank's newest."""
from __future__ import annotations

import json

import pytest

from sizeup.cloud import livelane
from sizeup.cloud.client import dumps
from sizeup.cloud.livelane import LiveLane, LiveWant
from tests.test_live_audio import Clock, FakeClient, chunk

LOST = {"outcome": "lost", "clips": []}


def p25(tg, emergency=False, system="county"):
    key = f"p25:{system}:{tg}"
    return {"sid": f"20261203-120000-{system}-{tg}-t1", "kind": "p25", "key": key, "source": key, "system": system,
            "channel": f"TG {tg}", "talkgroup": tg, "start": 1764763200.0, "provisional": False, "emergency": emergency}


def analog(label, kind="fm"):
    key = f"{'airband' if kind == 'airband' else 'fm'}:{label}"
    return {"sid": f"{label}-1764763200000", "kind": kind, "key": key, "source": label,
            "system": "airband" if kind == "airband" else "fm", "channel": label, "start": 1764763200.0,
            "provisional": kind != "airband"}


def lane(clock, channels, priority=()):
    w = LiveWant(clock=clock)
    assert w.set(channels, 60, priority=priority)
    return LiveLane(lambda t: None, lambda: "st-north", w, enabled=lambda: True, log=lambda m: None, clock=clock)


def admit_all(ln, clock, metas):
    for m in metas:
        clock.t += 1                                    # (each one a later key-up: "the newest" is well defined)
        assert ln.admit(m), m["sid"]


def flowing(ln):
    return sorted(sid for sid, s in ln._streams.items() if s.end is None and s.meta.get("closed") is not True)


def cut(ln):
    return sorted(sid for sid, s in ln._streams.items() if s.cut)


# -- the want's priority -------------------------------------------------------------------------------------------------

def test_the_want_carries_priority_only_among_its_channels():
    clock = Clock(0.0)
    w = LiveWant(clock=clock)
    assert w.update({"rev": 1, "lease_s": 8, "channels": ["p25:county:101", "fm:FG1"],
                     "priority": ["p25:county:101", "fm:NOT-LISTED", 7]})
    assert w.level("p25:county:101") == livelane.PRIORITY and w.level("fm:FG1") == livelane.NORMAL
    assert w.level("fm:NOT-LISTED") == 0 and w.level("p25:county:999") == 0        # not in channels: not wanted at all
    assert w.state()["priority"] == ["p25:county:101"]
    assert w.update({"rev": 2, "lease_s": 8, "channels": ["fm:FG1"], "priority": "fm:FG1"})   # malformed: no Priority
    assert w.level("fm:FG1") == livelane.NORMAL
    assert w.update({"rev": 3, "lease_s": 8, "channels": ["fm:FG1"]})              # absent (an older hub): Normal
    assert w.level("fm:FG1") == livelane.NORMAL
    assert w.update({"rev": 4, "lease_s": 8, "channels": ["fm:FG1"], "priority": ["fm:FG1"]})
    clock.t += 8.1
    assert w.level("fm:FG1") == 0 and w.state()["priority"] == []                 # the lease ran out: nothing


# -- emergency -----------------------------------------------------------------------------------------------------------

def test_an_emergency_on_a_key_selected_at_normal_ranks_as_priority():
    clock = Clock(0.0)
    tgs = list(range(101, 110))
    ln = lane(clock, [f"p25:county:{t}" for t in tgs])                  # every one at Normal
    admit_all(ln, clock, [p25(t) for t in tgs[:8]])
    assert not ln.admit(p25(109)) and ln.counts["refused_cap"] == 1       # a Normal one at the cap: refused
    clock.t += 1
    assert ln.admit(p25(109, emergency=True))                            # the same key, an emergency: Priority
    assert cut(ln) == [p25(108)["sid"]]                                  # the newest Normal one goes
    s = ln._streams[p25(108)["sid"]]
    assert s.end == LOST and not ln.chunk(p25(108)["sid"], chunk(0))
    assert len(flowing(ln)) == livelane.MAX_STREAMS


def test_an_emergency_ranks_with_priority_not_above_it():
    clock = Clock(0.0)
    tgs = list(range(201, 210))
    keys = [f"p25:county:{t}" for t in tgs]
    ln = lane(clock, keys, priority=keys[:8])
    admit_all(ln, clock, [p25(t) for t in tgs[:8]])                     # eight at Priority
    assert not ln.admit(p25(209, emergency=True))                        # an emergency at Normal = Priority: a tie
    assert cut(ln) == [] and ln.counts["refused_cap"] == 1


def test_an_unselected_emergency_is_never_streamed():
    clock = Clock(0.0)
    ln = lane(clock, ["p25:county:101"])
    assert not ln.admit(p25(999, emergency=True))                        # room on the cap, but nobody wants it
    assert ln.counts["refused_unwanted"] == 1 and p25(999)["sid"] not in ln._streams
    assert ln.last_refusal == "its key is not wanted now"                # (#1136's reason, for the capture's log line)
    assert not ln.chunk(p25(999)["sid"], chunk(0))
    keys = [f"p25:county:{t}" for t in range(101, 109)]
    ln = lane(clock, keys)
    admit_all(ln, clock, [p25(t) for t in range(101, 109)])
    assert not ln.admit(p25(999, emergency=True))                        # at the cap: it cuts nothing either
    assert cut(ln) == [] and ln.counts["refused_unwanted"] == 1 and ln.counts["refused_cap"] == 0


def test_an_emergency_whose_key_the_want_dropped_loses_its_rank():
    clock = Clock(0.0)
    keys = [f"p25:county:{t}" for t in range(101, 110)]
    ln = lane(clock, keys)
    admit_all(ln, clock, [p25(101, emergency=True)] + [p25(t) for t in range(102, 109)])
    ln.want.set(keys[1:], 60)                                            # 101 no longer wanted (its stream runs on)
    clock.t += 1
    assert ln.admit(p25(109, emergency=True))                            # a Priority one: the lowest rank goes first
    assert cut(ln) == [p25(101)["sid"]]                                  # (101: level 0 now, below every Normal)


# -- the cap of 8 and the order of cuts ----------------------------------------------------------------------------------

def test_nine_wanted_give_eight_and_priority_cuts_the_newest_normal_in_order():
    assert livelane.MAX_STREAMS == 8
    clock = Clock(0.0)
    keys = [f"p25:county:{t}" for t in range(301, 312)]
    ln = lane(clock, keys, priority=keys[8:])                            # 309-311 at Priority
    admit_all(ln, clock, [p25(t) for t in range(301, 309)])
    assert len(flowing(ln)) == 8 and ln.stats()["streams"] == 8
    for n, t in enumerate((309, 310, 311), 1):
        clock.t += 1
        assert ln.admit(p25(t))
        assert len(flowing(ln)) == 8
        assert cut(ln) == sorted(p25(x)["sid"] for x in range(308, 308 - n, -1))   # 308, then 307, then 306
    assert ln.counts["cut"] == 3


def test_level_before_kind_and_kind_within_a_level():
    clock = Clock(0.0)
    keys = ["fm:South 2", "fm:FG1", "fm:FG2", "airband:HPN", "airband:TWR"] + [f"p25:county:{t}" for t in range(401, 405)]
    ln = lane(clock, keys, priority=["airband:TWR"])
    admit_all(ln, clock, [analog("HPN", "airband"), analog("FG1"), analog("South 2", "paging")]
              + [p25(t) for t in range(401, 405)] + [analog("FG2")])
    assert len(flowing(ln)) == 8
    assert ln.admit(analog("TWR", "airband"))                            # airband at Priority beats Normal paging...
    assert cut(ln) == [analog("HPN", "airband")["sid"]]                  # ...and the lowest Normal (airband) goes, though
    # the oldest; then among the Normal fire / P25 ones (one kind tier), the newest
    ln.want.set(keys + ["p25:county:405"], 60, priority=["airband:TWR", "p25:county:405"])
    clock.t += 1
    assert ln.admit(p25(405))
    assert cut(ln) == sorted([analog("HPN", "airband")["sid"], analog("FG2")["sid"]])
    assert analog("South 2", "paging")["sid"] in flowing(ln)              # paging outranks the rest at Normal


def test_a_stream_raised_to_priority_after_it_started_is_kept():
    clock = Clock(0.0)
    keys = [f"p25:county:{t}" for t in range(501, 510)]
    ln = lane(clock, keys)
    admit_all(ln, clock, [p25(t) for t in range(501, 509)])
    ln.want.set(keys, 60, priority=["p25:county:508", "p25:county:509"])   # a listener raises 508 (the newest)
    clock.t += 1
    assert ln.admit(p25(509))
    assert cut(ln) == [p25(507)["sid"]]                                  # the newest Normal one now: 507, never 508


# -- closed streams ------------------------------------------------------------------------------------------------------

def test_closed_streams_hold_no_slot_and_are_never_cut():
    clock = Clock(0.0)
    keys = [f"p25:county:{t}" for t in range(601, 612)]
    ln = lane(clock, keys, priority=["p25:county:611"])
    admit_all(ln, clock, [p25(t) for t in range(601, 609)])
    assert ln.chunk(p25(608)["sid"], chunk(0)) and ln.close(p25(608)["sid"])   # the newest one's audio is over
    assert ln.close(p25(607)["sid"])
    c = FakeClient()
    assert ln.send_once(c)                                               # (their closing post, before chunks age out)
    assert all(x["closed"] is True for x in c.bodies[0]["streams"])
    st = ln.stats()
    assert st["streams"] == 6 and st["closed"] == 2
    admit_all(ln, clock, [p25(609), p25(610)])                          # two free slots: no cut
    assert cut(ln) == [] and len(flowing(ln)) == 8
    clock.t += 1
    assert ln.admit(p25(611))                                            # Priority: the newest flowing Normal goes
    assert cut(ln) == [p25(610)["sid"]]
    for sid in (p25(607)["sid"], p25(608)["sid"]):                       # the closed ones are untouched
        s = ln._streams[sid]
        assert not s.cut and s.end is None and s.meta["closed"] is True
    assert ln.send_once(c)
    by = {s["sid"]: s for s in c.bodies[-1]["streams"]}
    assert by[p25(610)["sid"]]["end"] == LOST and set(by) == {p25(610)["sid"]}
    assert "closed" not in by[p25(610)["sid"]]                           # (#1063: a cut stream is never closed)


def test_a_closed_stream_that_ended_holds_nothing():
    clock = Clock(0.0)
    keys = [f"p25:county:{t}" for t in range(701, 710)]
    ln = lane(clock, keys)
    admit_all(ln, clock, [p25(t) for t in range(701, 709)])
    assert ln.close(p25(701)["sid"])
    ln.end(p25(701)["sid"], {"outcome": "clip", "clips": [{"id": p25(701)["sid"], "offset_s": 0.0, "dur_s": 1.0}]})
    assert ln.admit(p25(709)) and ln.stats()["streams"] == 8 and ln.stats()["closed"] == 0
    assert not ln.admit({**p25(709), "sid": "20261203-120001-county-709-t2"})     # full again: refused


# -- the analog kinds, as before -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("held, new, takes", [
    ("fm", "paging", True), ("airband", "fm", True), ("airband", "paging", True),
    ("fm", "fm", False), ("paging", "fm", False), ("fm", "airband", False), ("paging", "paging", False),
    ("fm", "p25", False), ("p25", "fm", False), ("airband", "p25", True), ("p25", "paging", True),
])
def test_at_normal_the_kind_tiers_are_as_before(held, new, takes):
    clock = Clock(0.0)
    olds = [p25(800 + i) if held == "p25" else analog(f"C{i}", held) for i in range(8)]
    newm = p25(899) if new == "p25" else analog("NEW", new)
    ln = lane(clock, [m["key"] for m in olds] + [newm["key"]])
    admit_all(ln, clock, olds)
    clock.t += 1
    assert ln.admit(newm) is takes
    assert cut(ln) == ([olds[-1]["sid"]] if takes else [])
    assert ln.counts["refused_cap"] == (0 if takes else 1)


# -- the contract --------------------------------------------------------------------------------------------------------

def test_the_want_with_priority_from_the_contract_and_a_real_post_validate():
    from tests import contracts as k
    answer = dict(k.vectors("station-live-answer", "valid"))["with-priority.json"]
    assert k.errors("station-live-answer", answer) == []
    clock = Clock(0.0)
    w = LiveWant(clock=clock)
    assert w.update(answer["live_want"])
    [pkey] = answer["live_want"]["priority"]
    assert w.level(pkey) == livelane.PRIORITY
    ln = LiveLane(lambda t: None, lambda: "st-north", w, enabled=lambda: True, log=lambda m: None, clock=clock)
    ln.want.set(list(answer["live_want"]["channels"]) + ["p25:county:101"], 8, priority=[pkey])
    assert ln.admit(p25(101, emergency=True)) and ln.chunk(p25(101)["sid"], chunk(0)) and ln.close(p25(101)["sid"])
    c = FakeClient()
    assert ln.send_once(c)
    [body] = c.bodies
    assert body["streams"][0]["emergency"] is True and body["streams"][0]["closed"] is True
    assert k.errors("station-live", body) == [] and k.undeclared("station-live", body) == []
    post = dict(k.vectors("station-state", "valid"))["with-status-plain.json"]
    post["status"]["live_audio"] = json.loads(json.dumps(ln.stats()))
    assert {"refused_unwanted", "closed"} <= set(post["status"]["live_audio"])
    assert k.errors("station-state", post) == [] and k.undeclared("station-state", post) == []


# -- the uplink at 8 streams (the numbers in livelane's docstring) -------------------------------------------------------

@pytest.mark.parametrize("kind, block_ms", [("fm", 250), ("p25", 180)])
def test_eight_pcm16_streams_fit_the_post_timeouts(kind, block_ms):
    """Measured, not assumed: the bytes on the wire with 8 streams of 16-bit PCM, steady and at the worst."""
    clock = Clock(0.0)
    metas = [p25(900 + i) if kind == "p25" else analog(f"C{i}") for i in range(8)]
    ln = lane(clock, [m["key"] for m in metas])
    admit_all(ln, clock, metas)
    clock.t = 0.0
    sizes = []

    class Wire:
        def request(self, method, path, body=None, timeout=None, **kw):
            assert timeout == livelane.POST_TIMEOUT_S
            sizes.append(len(dumps(body)))
            return {"ok": True}

    n, due, seq, span = block_ms * 8, 0.0, 0, 20.0
    while clock.t < span:
        while due <= clock.t:
            for m in metas:
                ln.chunk(m["sid"], {"seq": seq, "t0": 1764763200.0 + due, "ms": block_ms, "codec": "pcm16_8k",
                                    "data": bytes(2 * n)})
            seq, due = seq + 1, due + block_ms / 1000
        ln.send_once(Wire())
        clock.t += livelane.POST_EVERY_S
    load = sum(sizes) / span                                             # bytes a second on the wire
    assert 170_000 < load < 190_000                                      # ~180 KB/s (~1.45 Mbit/s)
    assert 40_000 < sum(sizes) / len(sizes) < 50_000                     # ~45 KB a POST
    for m in metas:                                                      # the worst POST: every queue full (a 2 s stall)
        for q in range(livelane.STREAM_CHUNKS):
            ln.chunk(m["sid"], {"seq": 10_000 + q, "t0": 1764763300.0 + q, "ms": block_ms, "codec": "pcm16_8k",
                                "data": bytes(2 * n)})
    body, _ends = ln._body(clock())
    worst = len(dumps(body))
    assert worst < 360_000
    rtt = 0.1
    # SLOW_POST_S trips where the uplink no longer carries the load: B < L / (1 - R) (a POST settles at R / (1 - L/B))
    trips_below = load / (1 - rtt / livelane.SLOW_POST_S)
    assert trips_below < 210_000
    # ...and on an uplink just over that, the worst POST still finishes inside the timeout (= the chunks' max age)
    assert worst / trips_below + rtt < livelane.POST_TIMEOUT_S == livelane.CHUNK_MAX_AGE_S


# -- a slow closing POST never pauses the lane until the closed stream's end ---------------------------------------------

def test_a_slow_closing_post_then_a_closed_stream_waiting_for_its_end_lets_a_priority_stream_in():
    clock = Clock(0.0)
    keys = ["p25:county:101", "p25:county:102"]
    ln = lane(clock, keys, priority=["p25:county:102"])
    assert ln.admit(p25(101)) and ln.chunk(p25(101)["sid"], chunk(0)) and ln.close(p25(101)["sid"])
    assert ln.send_once(FakeClient(clock, slow_s=livelane.SLOW_POST_S + 0.5))       # the closing POST, slow
    assert ln._streams[p25(101)["sid"]].closed_at is not None and ln._slow          # posted: waiting for its end
    clock.t += 1
    assert ln.admit(p25(102)), ln.last_refusal                                       # nothing left to post: no pause
    assert ln.counts["refused_paused"] == 0 and not ln.paused()


def test_the_pause_holds_while_a_post_is_still_to_come():
    clock = Clock(0.0)
    keys = ["p25:county:101", "p25:county:102", "p25:county:103"]
    ln = lane(clock, keys)
    assert ln.admit(p25(101)) and ln.chunk(p25(101)["sid"], chunk(0))
    assert ln.send_once(FakeClient(clock, slow_s=livelane.SLOW_POST_S + 0.5))
    assert not ln.admit(p25(102)) and ln.last_refusal == "a slow uplink: new streams paused"   # 101 still flowing
    assert ln.close(p25(101)["sid"])
    assert not ln.admit(p25(102))                                                    # its `closed` not yet posted
    assert ln.stop([p25(101)["sid"]]) == 1                                           # the hub stopped it: silent
    assert ln.admit(p25(103))                                                        # a silent one holds no pause
