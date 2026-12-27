"""set_wake (sizeup/sources): a memory-read adapter calls wake() after publishing a changed snapshot and the runner reads
it at once, not at the next poll_s. Only that read comes sooner: the scheduled reads, health(), poll_now() and the
back-off keep their times. Synthetic data only: FakeFeed (tests/fake_feed.py), made-up events.

No test waits for something to happen within a time it could miss on a loaded machine: the loop is driven on a fake
clock (Script), and the threaded tests use poll_s = one hour, so what arrives at all arrived by wake()."""

from __future__ import annotations

import random
import threading
import time

from sizeup.sources import ENV_SNAPSHOT, MAX_BACKOFF_S, MIN_POLL_S, SNAPSHOT_RECHECK_S, TRIGGER_MIN_S, WAKE_GAP_S, Health
from sizeup.sources.runner import SourceRunner
from tests.fake_feed import FakeFeed
from tests.test_incident_sources import T0, Clock

HOUR = 3600.0
PATIENCE = 30.0        # how long a threaded test waits for something that must happen (it normally takes milliseconds)


class Hooked(FakeFeed):
    """A memory-read adapter that takes the hook."""
    local_poll = True

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.wake = None
        self.offered = 0

    def set_wake(self, wake):
        self.wake, self.offered = wake, self.offered + 1

    def publish(self, event_id: str, **kw):
        kw.setdefault("location", "12 Example Ave")
        self.put(event_id, **kw)
        self.wake()


# -- the loop on a fake clock ----------------------------------------------------------------------------------------


class Script:
    """The loop's two events on a fake clock. at(t, fn): fn() happens at T0 + t, inside whatever wait spans it. The loop
    ends at T0 + until. waits: (when, how long) for every wait on the wake event; gaps: the same for the stop event."""

    def __init__(self, clock: Clock, until: float):
        self.clock, self.until = clock, T0 + until
        self.flag = self.stopped = False
        self.todo: list = []
        self.waits: list = []
        self.gaps: list = []

    def at(self, t: float, fn) -> None:
        self.todo.append((T0 + t, fn))
        self.todo.sort(key=lambda x: x[0])

    def _pass(self, secs: float, woken) -> None:
        end = self.clock.t + max(0.0, secs)
        while self.todo and self.todo[0][0] <= end and not woken():
            t, fn = self.todo.pop(0)
            self.clock.t = max(self.clock.t, t)
            fn()
        if not woken():
            self.clock.t = end
        if self.clock.t >= self.until:
            self.stopped = True

    class Wake:
        def __init__(self, s):
            self.s = s

        def set(self):
            self.s.flag = True

        def clear(self):
            self.s.flag = False

        def wait(self, timeout):
            s = self.s
            s.waits.append((round(s.clock.t - T0, 3), round(timeout, 3)))
            assert len(s.waits) < 2000, "the loop is spinning"
            if not s.flag:
                s._pass(timeout, lambda: s.flag)
            return s.flag

    class Stop:
        def __init__(self, s):
            self.s = s

        def is_set(self):
            return self.s.stopped

        def wait(self, timeout):
            self.s.gaps.append((round(self.s.clock.t - T0, 3), round(timeout, 3)))
            self.s._pass(timeout, lambda: False)
            return self.s.stopped


class Timed(Hooked):
    """... that notes when it was read, told and asked."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.reads, self.told, self.asks = [], [], []

    def _now(self):
        return round(self.clock() - T0, 3)

    def poll(self):
        self.reads.append(self._now())
        return super().poll()

    def poll_now(self, reason):
        self.told.append(self._now())

    def health(self) -> Health:
        self.asks.append(self._now())
        return super().health()


def scripted(until: float, cls=Timed, poll_s: float = 5.0, sink=None):
    clock = Clock()
    feed = cls(poll_s=poll_s, clock=clock)
    out, logs = [], []
    r = SourceRunner([feed], sink or (lambda k, d: out.append((k, d, round(clock.t - T0, 3)))), log=logs.append,
                     clock=clock, env={})
    run, s = r.runs[0], Script(clock, until)
    run.wake, r._stop = s.Wake(s), s.Stop(s)
    r._offer_wake(run)
    return r, run, feed, s, out


def events(out):
    return [(d["event"]["event_id"], t) for k, d, t in out if k == "source_event"]


def test_a_publish_is_read_at_once_and_the_scheduled_read_keeps_its_time():
    r, run, feed, s, out = scripted(16)
    s.at(2, lambda: feed.publish("A1"))
    r._loop(run)
    assert feed.reads == [0, 2, 5, 10, 15] and events(out) == [("A1", 2)]


def test_a_publish_nobody_wakes_for_is_read_as_before():
    r, run, feed, s, out = scripted(16)
    s.at(2, lambda: feed.put("A1", location="12 Example Ave"))       # published, the wake lost
    r._loop(run)
    assert feed.reads == [0, 5, 10, 15] and events(out) == [("A1", 5)]


def test_many_wakes_together_are_one_read_no_sooner_than_the_gap():
    r, run, feed, s, out = scripted(11)

    def burst():
        feed.publish("A1")
        for _ in range(500):
            feed.wake()
    s.at(5.1, burst)                                                 # 0.1 s after the read at 5
    r._loop(run)
    assert feed.reads == [0, 5, 5.25, 10] and events(out) == [("A1", 5.25)]
    assert (5.1, round(WAKE_GAP_S - 0.1, 3)) in s.waits


def test_a_publish_during_a_read_is_not_lost():
    class Late(Timed):
        def poll(self):
            got = super().poll()                                     # the snapshot is taken ...
            if len(self.reads) == 2:
                self.publish("A1")                                   # ... and the next one is published meanwhile
            return got

    r, run, feed, s, out = scripted(9, Late)
    r._loop(run)
    assert feed.reads == [0, 5, 5.25] and events(out) == [("A1", 5.25)]


def test_a_poll_that_wakes_itself_does_not_spin():
    class Self(Timed):
        def poll(self):
            self.wake()
            return super().poll()

    r, run, feed, s, out = scripted(20, Self)
    r._loop(run)
    assert len(feed.reads) <= 20 / WAKE_GAP_S + 1
    assert min(b - a for a, b in zip(feed.reads, feed.reads[1:])) >= WAKE_GAP_S - 1e-6


def test_a_wake_never_cuts_a_back_off_short():
    r, run, feed, s, out = scripted(100)
    feed.outage("ok", "", raise_=True)
    for t in (1, 2, 10, 29.9, 31, 60):
        s.at(t, lambda: feed.wake())
    r._loop(run)
    assert feed.reads == [0, 30, 90]                                 # 30 s, then 60 s, as without the hook


def test_a_wake_never_cuts_a_failing_sink_s_wait_short():
    def sink(kind, data):
        raise OSError("disk full")
    r, run, feed, s, _ = scripted(MAX_BACKOFF_S + 5, sink=sink)
    feed.put("A1", location="12 Example Ave")
    for t in (1, 100):
        s.at(t, lambda: feed.wake())
    r._loop(run)
    assert feed.reads == [0, MAX_BACKOFF_S]


def test_a_reset_still_cuts_a_back_off_short():
    class Resettable(Timed):
        def reset(self):
            self.recover()

    r, run, feed, s, out = scripted(20, Resettable)
    feed.outage("ok", "", raise_=True)
    s.at(3, lambda: feed.wake())
    s.at(7, lambda: r.resets.request("county", "someone"))
    r._loop(run)
    assert feed.reads == [0, 7, 12, 17]


def test_wakes_change_neither_health_s_pace_nor_what_is_sent_when_nothing_changed():
    seen = {}
    for name in ("quiet", "woken"):
        r, run, feed, s, out = scripted(300)
        feed.put("A1", location="12 Example Ave", times={"dispatched": T0})
        if name == "woken":
            for i in range(1, 600):
                s.at(i * 0.5 + 0.01, lambda: feed.wake())
        r._loop(run)
        assert all(b - a >= MIN_POLL_S for a, b in zip(feed.asks, feed.asks[1:]))
        seen[name] = (sorted(k for k, _, _ in out), len(feed.asks), feed.told)
    assert seen["woken"] == seen["quiet"]


def day(seed, poll_s: float, wakes: bool):
    """Ten minutes with paging tones at random times; wakes: publishes and bare wakes at random times too, some just
    before and after the times things are due. What the adapter saw, and what reached the sink besides events."""
    r, run, feed, s, out = scripted(600, poll_s=poll_s)
    rnd = random.Random(seed)
    for t in sorted(rnd.uniform(1, 590) for _ in range(12)):
        s.at(t, lambda: r.trigger("paging tones"))
    if wakes:
        w = random.Random(seed + 1000)
        times = [w.uniform(0, 600) for _ in range(w.choice((3, 30, 200)))]
        times += [w.randrange(1, 120) * 5 + w.choice((-0.3, -0.1, 0.1)) for _ in range(30)]
        for n, t in enumerate(times):
            s.at(t, (lambda n=n: feed.publish(f"A{n}")) if n % 3 else (lambda: feed.wake()))
    r._loop(run)
    return (feed.told, feed.asks, [(k, t) for k, _, t in out if k != "source_event"]), feed.reads


def test_wakes_move_no_poll_now_health_or_seen_list():
    """poll_now() is what reaches the source: it comes at exactly the same times, however the wakes fall."""
    told = 0
    for poll_s in (1.0, 5.0, 45.0):
        for seed in range(60):
            quiet, reads0 = day(seed, poll_s, False)
            woken, reads1 = day(seed, poll_s, True)
            assert woken == quiet, (poll_s, seed)
            assert set(reads0) <= set(reads1), (poll_s, seed)         # every scheduled read, at its time
            told += len(quiet[0])
    assert told > 500


def test_a_trigger_that_is_not_held_is_told_at_once():
    r, run, feed, s, _ = scripted(60, poll_s=45.0)
    s.at(31, lambda: r.trigger("paging tones"))
    r._loop(run)
    assert feed.told == [31]


def test_a_poll_that_wakes_itself_while_a_trigger_waits_does_not_spin():
    class Self(Timed):
        def poll(self):
            self.wake()
            return super().poll()

    r, run, feed, s, _ = scripted(40, Self)
    s.at(10, lambda: r.trigger("paging tones"))
    r._loop(run)
    assert len(feed.told) == 1 and len(feed.reads) <= 40 / WAKE_GAP_S + 2


def test_the_read_after_poll_now_keeps_its_time_through_a_wake():
    r, run, feed, s, _ = scripted(70)
    s.at(31, lambda: r.trigger("paging tones"))                      # held to 60 (the read at the floor's pace: 30)
    s.at(61, lambda: feed.wake())
    r._loop(run)
    assert feed.told == [60] and {60, 61, 60 + SNAPSHOT_RECHECK_S} <= set(feed.reads)


# -- who is offered the hook -----------------------------------------------------------------------------------------


def test_only_a_memory_read_adapter_is_offered_the_hook():
    class Asks(FakeFeed):                                            # asks its source in poll(): never offered
        def set_wake(self, wake):
            raise AssertionError("offered")

    class SaysNo(Asks):
        local_poll = False

    feeds = [Asks("asks", "Asks"), SaysNo("no", "No"), Hooked("yes", "Yes"), FakeFeed("plain", "Plain")]
    named = FakeFeed("named", "Named")
    named.set_wake = lambda wake: setattr(named, "got", wake)        # the station's switch says it reads memory
    logs = []
    r = SourceRunner(feeds + [named], lambda k, d: None, log=logs.append, env={ENV_SNAPSHOT: "named,no"})
    for run in r.runs:
        r._offer_wake(run)
    assert [run.hooked for run in r.runs] == [False, False, True, False, True]
    assert feeds[2].offered == 1 and callable(named.got) and not [m for m in logs if "set_wake" in m]


def test_a_set_wake_that_raises_leaves_the_adapter_read_as_before():
    class Broken(Hooked):
        def set_wake(self, wake):
            raise RuntimeError("secret text")

    logs, got = [], threading.Event()
    feed = Broken(poll_s=1.0)
    feed.put("A1", location="12 Example Ave")
    r = SourceRunner([feed], lambda k, d: got.set() if k == "source_event" else None, log=logs.append, env={}).start()
    try:
        assert got.wait(PATIENCE)
    finally:
        r.stop()
    assert "incident sources: County feed: set_wake: RuntimeError" in logs and not [m for m in logs if "secret" in m]


# -- the threads -----------------------------------------------------------------------------------------------------


class Gated(Hooked):
    """poll() counts itself and, while the gate is shut, waits there."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.gate, self.cond = threading.Event(), threading.Condition()
        self.gate.set()
        self.reads = 0

    def poll(self):
        got = super().poll()
        with self.cond:
            self.reads += 1
            self.cond.notify_all()
        assert self.gate.wait(PATIENCE)
        return got

    def read(self, n: int, patience: float = PATIENCE) -> bool:
        with self.cond:
            return self.cond.wait_for(lambda: self.reads >= n, patience)


class Sink:
    def __init__(self):
        self.out, self.cond = [], threading.Condition()

    def __call__(self, kind, data):
        if kind == "source_event":
            with self.cond:
                self.out.append(data["event"])
                self.cond.notify_all()

    def wait_for(self, what) -> bool:
        with self.cond:
            return self.cond.wait_for(lambda: what(self.out), PATIENCE)


def test_a_published_call_reaches_the_sink_without_waiting_for_the_next_read():
    feed, sink = Gated(poll_s=HOUR), Sink()
    r = SourceRunner([feed], sink, log=lambda m: None, env={}).start()
    try:
        assert feed.read(1)
        feed.publish("A1")
        assert sink.wait_for(lambda out: [e["event_id"] for e in out] == ["A1"])
    finally:
        r.stop()
    reads = feed.reads
    feed.wake()                                                      # after stop: nothing, and nothing raised
    feed.wake()
    assert feed.offered == 1 and feed.reads == reads


def test_wakes_during_a_read_are_one_more_read():
    feed, sink = Gated(poll_s=HOUR), Sink()
    feed.gate.clear()
    r = SourceRunner([feed], sink, log=lambda m: None, env={}).start()
    try:
        assert feed.read(1)                                          # in poll(), its snapshot taken
        for i in range(200):
            feed.publish(f"A{i}")
        feed.gate.set()
        assert sink.wait_for(lambda out: len(out) == 200)
        assert not feed.read(3, 0.5)                                 # (one-sided: a slow machine cannot fail it)
    finally:
        r.stop()
    assert feed.reads == 2


def test_snapshots_are_delivered_in_the_order_they_were_published():
    """One thread per adapter reads and hands on: however the wakes fall, an older snapshot is never sent after a newer
    one, and the last one arrives."""
    feed, sink = Gated(poll_s=HOUR), Sink()
    last = 300
    r = SourceRunner([feed], sink, log=lambda m: None, env={}).start()
    try:
        assert feed.read(1)
        for n in range(1, last + 1):
            feed.put("A1", location=f"{n} Example Ave")
            feed.wake()
            if n % 50 == 0:
                time.sleep(WAKE_GAP_S)                               # let some reads fall between versions
        assert sink.wait_for(lambda out: out and out[-1]["location"] == f"{last} Example Ave")
    finally:
        r.stop()
    got = [int(e["location"].split()[0]) for e in sink.out]
    assert got == sorted(set(got)) and got[-1] == last
