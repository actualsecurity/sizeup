"""Why a live stream ended lost: the `reason=` field of the "stream end" log line and the end_lost_<reason> counters,
one test per reason. Synthetic ids only."""

from __future__ import annotations

import pytest

from sizeup.cloud import liveaudio
from sizeup.cloud.liveaudio import Relay, Want
from tests.test_live_audio_hub import Clock, body
from tests.test_live_p25_ready import closed, p25, post


def make():
    clock = Clock()
    lines: list[str] = []
    return clock, lines, Relay(Want(clock=clock), clock=clock, log=lines.append)


def end_lines(lines):
    return [x for x in lines if "stream end" in x]


def check(r, lines, reason, n=1):
    ends = end_lines(lines)
    assert len(ends) == n and all("outcome=lost" in x and x.rstrip().endswith(f"reason={reason}") for x in ends), ends
    assert r.counts[f"end_lost_{reason}"] == n and r.counts["end_lost"] == n
    tot = r.stats.totals()
    assert sum(t[f"end_lost_{reason}"] for t in tot.values()) == n
    assert f"lost[{reason}={n}]" in r.live_line(3600)
    other = [k for k in liveaudio.LOST_WHY if k != reason]
    assert all(sum(t[f"end_lost_{k}"] for t in tot.values()) == 0 for k in other)


def test_unwanted():
    clock, lines, r = make()
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1"], True)
    r.ingest(body(seqs=[0, 1]))
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG2"], True)       # FG1 left the set ...
    clock.t += liveaudio.WANT_GRACE_S + 1                        # ... longer than the grace
    r.sweep()
    check(r, lines, "unwanted")


def test_idle():
    clock, lines, r = make()
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1"], True)
    r.ingest(body(seqs=[0, 1]))
    clock.t += liveaudio.IDLE_LOST_S + 0.5
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1"], True)
    r.sweep()
    check(r, lines, "idle")


def test_cap_displaced(monkeypatch):
    monkeypatch.setattr(liveaudio, "MAX_STREAMS", 1)
    clock, lines, r = make()
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1", "tg:307"], True)
    r.want.heartbeat("tab-b", "who:b@x", ["tg:307"], True, priority=["tg:307"])
    t = clock.t
    post(r, "FG1-1", "FG1", t)
    p25(r, "c1-t0", 307, t + 1)
    check(r, lines, "cap")


def test_cap_closed_held_full(monkeypatch):
    monkeypatch.setattr(liveaudio, "MAX_CLOSED", 1)
    clock, lines, r = make()
    r.want.heartbeat("tab-a", "who:a@x", ["tg:307", "tg:308"], True)
    t = clock.t
    closed(r, "c307-t0", 307, t)
    closed(r, "c308-t0", 308, t + 1)                              # a second closed one: the oldest goes
    check(r, lines, "cap")


def test_closed_hold():
    clock, lines, r = make()
    r.want.heartbeat("tab-a", "who:a@x", ["tg:307"], True)
    closed(r, "c307-t0", 307, clock.t)
    clock.t += liveaudio.CLOSED_HOLD_S + 1
    r.want.heartbeat("tab-a", "who:a@x", ["tg:307"], True)
    r.sweep()
    check(r, lines, "closed_hold")


def test_station_and_other_outcomes_carry_no_reason():
    clock, lines, r = make()
    r.want.heartbeat("tab-a", "who:a@x", ["fm:FG1", "fm:FG2"], True)
    r.ingest(body(seqs=[0], end={"outcome": "lost", "clips": []}))
    check(r, lines, "station")
    r.ingest(body(sid="FG2-1800000000500", label="FG2", seqs=[0], end={"outcome": "dropped", "clips": []}))
    assert "reason=" not in end_lines(lines)[-1] and r.counts["end_lost"] == 1
