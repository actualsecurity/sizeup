"""A new or changed call is on the hub's screens at once, not on the next round: the county feed's (the station's event
batch pushes when it is applied) and a radio page's read on the hub (Amazon Transcribe, a GPU worker: no batch).

The round is set an hour apart, so a push that arrives was asked for. Invented streets and units; 127.0.0.1 only."""

from __future__ import annotations

import json
import threading
import time

import pytest

from sizeup.app import AwsJob
from sizeup.radio.page import Page
from sizeup.radio.tones import ToneEvent
from sizeup.web.server import Broadcaster
from tests.test_cloud import TOKEN, HubRun, call, hub_cfg

PAGE_TEXT = "Port Chester Fire Department, respond to 412 Sample Road for an activated fire alarm. Time out 1431."
HANG_S = 20.0             # only what a broken run waits before it fails


def pushed(b: Broadcaster, want) -> bool:
    """True once a push of b's satisfies want(state). The round is an hour, so only a poke brings one."""
    with b._cond:
        return b._cond.wait_for(lambda: want({k: json.loads(v) for k, (v, _) in b._sections.items()}), HANG_S)


class Parked(threading.Event):
    """A Broadcaster's wake that says when its thread is waiting with nothing asked: a push after that was poked."""

    def __init__(self):
        super().__init__()
        self.parked = threading.Event()

    def set(self):
        self.parked.clear()
        super().set()

    def wait(self, timeout=None):
        if not self.is_set():
            self.parked.set()
        return super().wait(timeout)


class Rig:
    def __init__(self, tmp_path):
        self.run, self.seq = HubRun(hub_cfg(tmp_path)), 0
        self.app, self.cad_push = self.run.app, self.run.server.cad_broadcaster
        self.cad_push.first()
        self.wakes = []
        for b in (self.run.server.broadcaster, self.cad_push):
            b.period_s = 3600.0
            b._wake = Parked()                    # (its thread is in a wait of 1 s at most: the next is the long one)
            self.wakes.append(b._wake)
        self.quiet()

    def quiet(self) -> None:
        """Every push asked for so far is made: what comes next is what the test sets off."""
        for w in self.wakes:
            assert w.parked.wait(HANG_S)

    def post(self, *events) -> int:
        batch = []
        for kind, data in events:
            self.seq += 1
            batch.append({"seq": self.seq, "at": time.time(), "type": kind, "data": data, "audio": None})
        code, body = call(self.run.url + "/api/station/events", "POST", {"epoch": "e1", "events": batch}, token=TOKEN,
                          timeout=HANG_S)
        assert code == 200 and body["applied"] == len(batch), (code, body)
        return body["acked"]


@pytest.fixture()
def rig(tmp_path):
    r = Rig(tmp_path)
    yield r
    r.run.close()


def feed(n: int = 1, units=("E60",), address="12 Sample Street"):
    now = time.time()
    event = {"source": "county", "event_id": str(n), "type": "FIRE", "location": address, "units": list(units),
             "times": {"dispatched": now}, "unit_times": {}, "comments": [], "closed": False, "aliases": [], "extra": {}}
    return "source_event", {"source": "county", "label": "County feed", "rank": 1, "seen_at": now, "first_seen": now,
                            "event": event}


def remarks(state) -> str:
    return " ".join(str(i.get("remarks")) for i in state.get("incidents", []))


def test_a_county_feed_call_and_its_change_are_pushed_at_once(rig):
    rig.post(feed(units=("E60",)))
    assert pushed(rig.cad_push, lambda s: "units E60" in remarks(s))
    rig.post(feed(units=("E60", "L31")))
    assert pushed(rig.cad_push, lambda s: "L31" in json.dumps(s["incidents"]))


def test_a_batch_of_feed_events_asks_for_one_push(rig, monkeypatch):
    asked = []
    monkeypatch.setattr(rig.app.live, "on_change", lambda: asked.append(1))
    rig.post(*[feed(n, address=f"{n} Sample Street") for n in range(1, 21)])
    assert asked == [1]


def test_the_batch_is_answered_while_a_push_build_hangs(rig, monkeypatch):
    building, release = threading.Event(), threading.Event()
    real = rig.cad_push.state_fn

    def hangs():
        building.set()
        release.wait(HANG_S * 2)
        return real()
    monkeypatch.setattr(rig.cad_push, "state_fn", hangs)
    try:
        rig.cad_push.poke()
        assert building.wait(HANG_S)
        assert rig.post(feed()) == 1
        assert not release.is_set()
    finally:
        release.set()
    assert pushed(rig.cad_push, lambda s: "Sample" in remarks(s))


def test_a_change_during_a_build_is_pushed_after_it():
    state, building, release = {"n": 0}, threading.Event(), threading.Event()
    hold = []

    def build():
        got = dict(state)
        if hold:
            building.set()
            release.wait(HANG_S)
        return got
    b = Broadcaster(build, period_s=3600.0)
    b.start()
    try:
        assert pushed(b, lambda s: s.get("n") == 0)
        hold.append(1)
        b.poke()
        assert building.wait(HANG_S)
        state["n"] = 1
        b.poke()                        # while the build (which has read n == 0) is still going
        release.set()
        assert pushed(b, lambda s: s.get("n") == 1)
    finally:
        release.set()
        b.stop()


def page(rig, pid="pg1", names=("Port Chester FD",)):
    """A page of the station's with no text yet: it is read here."""
    now = time.time()
    p = Page(pid, "South 2", 470.2, now - 4, now, "page", [ToneEvent("two_tone", 349.1, 311.1, 0, 4, names)], 0.0,
             None, 25.0, "pending", "")
    rig.post(("page", rig.app._page_doc(p)))
    return next(x for x in rig.app.pages if x.id == pid)


def test_a_page_read_on_the_hub_that_makes_a_call_is_pushed_at_once(rig):
    p = page(rig)
    assert not rig.app.cad.state()["incidents"]
    rig.quiet()                                                                    # (the page's own batch pushed)
    rig.app._aws_done(AwsJob("page", p.id, "South 2", page=p), PAGE_TEXT, 0.9)      # no batch from the station
    assert pushed(rig.cad_push, lambda s: "Sample" in json.dumps(s.get("incidents")))


def test_a_page_for_others_asks_for_no_extra_push(rig, monkeypatch):
    asked = []
    p = page(rig, names=("Fairview FD",))
    monkeypatch.setattr(rig.app.cad, "on_dispatch", lambda: asked.append(1))
    rig.app._aws_done(AwsJob("page", p.id, "South 2", page=p), PAGE_TEXT.replace("Port Chester", "Fairview"), 0.9)
    assert p.status == "done" and asked == []


def test_a_page_read_again_that_moves_its_call_asks_for_a_push(rig, monkeypatch):
    asked = []
    monkeypatch.setattr(rig.app.store, "reread", lambda *a, **kw: type("Inc", (), {})())
    monkeypatch.setattr(rig.app.cad, "from_monitor", lambda inc: None)
    monkeypatch.setattr(rig.app.cad, "on_dispatch", lambda: asked.append(1))
    rig.app._page_reread("pg1", None)
    assert asked == [1]
