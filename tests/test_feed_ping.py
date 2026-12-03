"""The content-free ntfy ping for a new county-feed incident (sizeup/cad/feedping.py), and the hook that calls it.

HARD RULE (the county's condition): nothing of the feed's event reaches a push. Synthetic data only."""

from __future__ import annotations

import json

from sizeup.cad import feedping
from sizeup.cad.feedping import BODY, FeedPing, TITLE
from tests.test_incident_sources import Rig, T0

SECRETS = ("ALARM", "COMM", "EXAMPLE", "Example", "E60", "L31", "ZQ-9917", "14:30", "1430")


class FakeNotifier:
    enabled = True

    def __init__(self):
        self.sent = []

    def send(self, title, body, priority=3, tags=(), click="", who=None, **kw):
        self.sent.append(dict(title=title, body=body, priority=priority, tags=list(tags), click=click, who=who, kw=kw))
        return True


class Sched:
    def __init__(self):
        self.jobs = []

    def __call__(self, delay, fn):
        self.jobs.append((delay, fn))


def make(clock):
    n, s = FakeNotifier(), Sched()
    return FeedPing(n, "https://sizeup.example", clock=lambda: clock[0], log=lambda m: None, schedule=s), n, s


def test_the_push_is_a_constant_with_no_event_data():
    clock = [1000.0]
    p, n, _ = make(clock)
    p.ping()
    [m] = n.sent
    assert (m["title"], m["body"]) == (TITLE, BODY) == ("Incoming call", "New CAD Times entry · open sizeup")
    assert m["click"] == "https://sizeup.example/cad" and m["who"] is None
    assert not m["kw"]
    import inspect
    assert not inspect.signature(FeedPing.ping).parameters.keys() - {"self"}      # nothing can be handed to it


def test_bursts_collapse_into_one_ping_after_the_gap():
    clock = [1000.0]
    p, n, s = make(clock)
    p.ping()
    clock[0] += 5
    p.ping()
    clock[0] += 5
    p.ping()
    assert len(n.sent) == 1 and len(s.jobs) == 1            # the other two wait as one
    delay, fn = s.jobs[0]
    assert 19 < delay <= 25
    clock[0] += delay
    fn()
    assert len(n.sent) == 2
    clock[0] += 1
    p.ping()                                                # inside the new gap: waits again, once
    assert len(n.sent) == 2 and len(s.jobs) == 2
    clock[0] += 60
    p.ping()                                                # long after: at once
    assert len(n.sent) == 3


def test_off_without_a_topic_and_never_raises():
    clock = [0.0]
    p, n, _ = make(clock)
    n.enabled = False
    p.ping()
    assert n.sent == []
    p.notifier = None
    p.ping()

    class Boom(FakeNotifier):
        def send(self, *a, **k):
            raise RuntimeError("ZQ-9917 12 Example Ave")
    lines = []
    q = FeedPing(Boom(), "", clock=lambda: 5.0, log=lines.append, schedule=Sched())
    q.ping()
    assert lines == ["feed ping: not sent: RuntimeError"]            # the class, never the message


def test_a_new_feed_incident_pings_once_with_none_of_its_fields_and_an_update_never(tmp_path):
    rig = Rig(tmp_path)
    clock = [rig.clock()]
    n = FakeNotifier()
    ping = FeedPing(n, "https://sizeup.example", clock=lambda: clock[0], log=lambda m: None, schedule=Sched())
    rig.cad.sources.on_new_feed = ping.ping
    rig.feed.put("ZQ-9917", type="ALARM/COMM", location="12 EXAMPLE AVE", units=("E60", "L31"), times={"dispatched": T0})
    rig.poll()
    assert len(n.sent) == 1
    blob = json.dumps(n.sent[0])
    for s in SECRETS:
        assert s not in blob, s
    inc = rig.incidents()[0]
    for v in (inc["type"], inc["address"], inc["source_ref"]):
        assert v not in blob
    assert str(inc["id"]) not in (n.sent[0]["title"] + n.sent[0]["body"] + n.sent[0]["click"])
    rig.at(60)
    clock[0] = rig.clock()
    rig.feed.change("ZQ-9917", units=("E60", "L31", "E62"))
    rig.poll()
    assert len(n.sent) == 1 and len(rig.incidents()) == 1          # an update: no second ping
    rig.at(200)
    clock[0] = rig.clock()
    rig.feed.put("ZQ-9918", type="MVA", location="400 SAMPLE ST", units=("E62",), times={"dispatched": T0 + 200})
    rig.poll()
    assert len(n.sent) == 2


def test_feedping_imports_nothing_of_the_cad():
    src = open(feedping.__file__).read()
    assert "from sizeup" not in src and "import sizeup" not in src


def test_the_app_wires_the_ping_to_the_sources(tmp_path):
    from dataclasses import replace
    from sizeup.app import App
    from tests.appcfg import cfg
    app = App(replace(cfg(tmp_path), alerts_ntfy_topic="sample-alert-topic-0000"))
    try:
        assert app.cad.sources.on_new_feed.__self__.__class__ is FeedPing
    finally:
        getattr(app, "close", lambda: None)()


def test_a_failed_schedule_does_not_stop_later_collapsed_pings():
    clock = [1000.0]
    n = FakeNotifier()
    calls = []

    def bad(delay, fn):
        calls.append(delay)
        if len(calls) == 1:
            raise RuntimeError("can't start new thread")
    p = FeedPing(n, "", clock=lambda: clock[0], log=lambda m: None, schedule=bad)
    p.ping()
    clock[0] += 5
    p.ping()                                   # the schedule fails: logged, not stuck
    p.ping()
    assert len(calls) == 2 and p.waiting
