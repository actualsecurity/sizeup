"""The "slow build" log line: durations and fixed names only, a few a minute at most, nothing for a fast build.

Synthetic data only."""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

from sizeup import timing
from sizeup.push import sources as push_sources
from sizeup.timing import SlowBuilds
from sizeup.web.server import Broadcaster
from tests.test_incident_sources import Rig
from tests.test_street_only import feed_event

LINE = re.compile(r"slow build: cad up=\d+\.\ds wait=\d+\.\d build=\d+\.\d cpu=\d+\.\d top\[(?:[a-z_]+=\d+\.\d ?)*\](?: more=\d+)?")


class Clock:
    t = 100.0

    def __call__(self) -> float:
        return self.t


def test_the_line_says_the_wait_the_build_and_the_slowest_parts():
    said, clock = [], Clock()
    slow = SlowBuilds("cad", said.append, clock)
    clock.t += 8.5
    slow.note(0.04, 0.4, 0.4, {"sources": 0.4})                       # under half a second: nothing
    assert said == []
    slow.note(0.0, 8.5, 2.1, {"run_cards": 0.01, "footprints": 1.2, "sources": 5.9})
    assert said == ["slow build: cad up=8.5s wait=0.0 build=8.5 cpu=2.1 top[sources=5.9 footprints=1.2]"]
    clock.t += 5
    slow.note(0.6, 0.1, 0.1, {})                                         # a wait counts; too soon after the last: counted
    slow.note(0.6, 0.1, 0.1, {})
    assert len(said) == 1
    clock.t += SlowBuilds.EVERY_S
    slow.note(0.6, 0.1, 0.1, {})
    assert said[1:] == ["slow build: cad up=33.5s wait=0.6 build=0.1 cpu=0.1 top[] more=2"]


def test_a_real_build_names_its_parts_and_nothing_of_a_call(tmp_path, monkeypatch):
    monkeypatch.setattr(SlowBuilds, "SLOW_S", 0.0)
    rig, said, parts = Rig(tmp_path), [], []
    feed_event(rig, "A1", "9 EXAMPLE TER", ("E60",))
    slow = SlowBuilds("cad", said.append)
    note = slow.note
    monkeypatch.setattr(slow, "note", lambda w, b, c, p: (parts.append(dict(p)), note(w, b, c, dict.fromkeys(p, 1.0))))
    b = Broadcaster(rig.cad.state, reuse=True, slow=slow)
    b.publish()
    assert {"incidents", "footprints", "sources", "positions", "rest", "json"} <= set(parts[0])
    (line,) = said
    assert LINE.fullmatch(line), line
    assert timing._tl.build is None                                     # off again: a build elsewhere counts nothing


def test_a_failed_build_still_ends_its_count():
    def broken():
        raise ValueError("9 Example Ter")
    said: list = []
    slow = SlowBuilds("cad", said.append)
    slow.SLOW_S = 0.0
    Broadcaster(broken, slow=slow).publish()
    assert LINE.fullmatch(said[0]) and timing._tl.build is None


@pytest.mark.parametrize("waited", [0.1, 1.5])
def test_the_push_look_says_when_it_waited_for_the_street_lists(tmp_path, monkeypatch, waited):
    rig, clock, said = Rig(tmp_path), Clock(), []
    monkeypatch.setattr(push_sources, "time", SimpleNamespace(monotonic=clock))
    monkeypatch.setattr(rig.cad, "log", said.append)
    monkeypatch.setattr(rig.cad.sources, "load_streets", lambda: setattr(clock, "t", clock.t + waited))
    push_sources.current(rig.cad, rig.clock.t)
    assert said == (["push look: waited 1.5 s for the street lists"] if waited > 1 else [])
