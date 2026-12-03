"""The console push's counters (#1100): publishes by trigger, events and bytes, streams, full vs delta, slow builds,
on the perf line and in GET /api/cad/perf's snapshot."""
import re

from sizeup.perf import Perf
from sizeup.web.server import Broadcaster, PushStats


def test_loop_get_and_other_publishes_are_counted_apart():
    b = Broadcaster(lambda: {"time": 1})
    b.publish(trigger="loop")
    b.publish(trigger="loop")
    b.publish(trigger="get")
    b.publish()
    s = b.stats.stats(300)
    assert (s["loop_per_min"], s["get_per_min"], s["other_per_min"]) == (round(2 / (1 / 6), 1), round(1 / (1 / 6), 1), round(1 / (1 / 6), 1))
    assert s["pub_per_min"] == round(4 / (1 / 6), 1)


def test_events_bytes_streams_full_and_delta():
    t = [0.0]
    st = PushStats(lambda: t[0])
    st.stream(1)
    st.stream(1)
    st.event(2048, True)
    st.event(1024, False)
    st.stream(-1)
    t[0] = 59
    s = st.stats(300)
    assert (s["full"], s["delta"], s["streams"], s["streams_max"]) == (1, 1, 1, 2)
    assert s["ev_per_min"] == round(2 / (59 / 60), 1) and s["kb_per_min"] == round(3 / (59 / 60), 1)


def test_slow_publishes_and_the_window_forgets():
    t = [0.0]
    st = PushStats(lambda: t[0])
    st.publish("loop", 0.1)
    st.publish("loop", 0.32)
    st.publish("get", 0.9)
    assert (st.stats(300)["slow"], st.stats(300)["slow_max_ms"]) == (1, 900)
    t[0] = 600
    assert st.stats(300)["slow"] == 0 and st.stats(3600)["slow"] == 1
    t[0] = 100000
    assert st.stats(3600)["slow"] == 0 and len(st._b) <= 2


def test_a_slow_state_build_is_timed_by_publish():
    t = [0.0]
    b = Broadcaster(lambda: {"time": 1})
    b.stats.SLOW_S = 0.0
    b.publish(trigger="get")
    assert b.stats.stats(300)["slow"] == 1


def test_perf_line_has_the_segment_and_snapshot_the_numbers():
    p = Perf(log=lambda m: None).start()
    p.tick()
    st = PushStats()
    st.event(1000, True)
    p.push_src = st
    line = p.hour_line({"s": 300, "top": {}, "core_pct": 1.0, "gc_pct": 0.0, "rss": None, "threads": 3, "fds": 4, "up_s": 300})
    assert re.search(r" push\[pub=[\d.]+/m\(get=[\d.]+ other=[\d.]+\) ev=[\d.]+/m kb=[\d.]+/m streams=0/0 full=1 slow=0/0ms\]$", line)
    assert p.snapshot()["push"]["5m"]["full"] == 1


def test_the_drains_publishes_are_counted_apart_and_shown_only_when_there_were_any():
    b = Broadcaster(lambda: {"time": 1})
    b.publish(trigger="loop")
    assert " drain=" not in b.stats.line(300)
    b.publish(trigger="drain")
    b.publish(trigger="drain")
    s = b.stats.stats(300)
    assert s["drain"] == 2 and s["other_per_min"] == 0 and s["pub_per_min"] == round(3 / (1 / 6), 1)
    assert re.search(r" push\[pub=[\d.]+/m\(get=[\d.]+ other=[\d.]+ drain=2\) ", b.stats.line(300))
