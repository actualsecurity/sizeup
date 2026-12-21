"""The Health monitor's own heartbeat and watchdog (StationHealth.watchdog, run from the memory watchdog's loop, never
from the monitor's thread): a line every HEARTBEAT_S; no tick completed for WATCHDOG_S is one critical push past the
monitor, and "Recovered" when ticks complete again."""
import threading

import pytest

from sizeup.cloud import health as H
from sizeup.cloud.memwatch import MemWatch
from tests.test_health import Rig, station_status

TICK = 5


class Mono:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def rig():
    r = Rig()
    m = Mono()
    r.h.mono = m
    r.h._born = r.h._beat = m.t
    return r, m


def test_heartbeat_line_every_ten_minutes():
    r, m = rig()
    for i in range(1, 121):                                    # 10 min of ticks
        m.t += TICK
        r.at(i * TICK, status=station_status())
    assert r.h.watchdog() == "ok"
    assert [x for x in r.logs if x.startswith("health: ok,")] == ["health: ok, 120 checks, 0 alerting, last run 0s ago"]
    m.t += 30
    r.h.watchdog()
    assert len([x for x in r.logs if x.startswith("health: ok,")]) == 1   # once per HEARTBEAT_S
    assert not r.n.msgs


def test_heartbeat_says_stalled_with_no_checks():
    r, m = rig()
    m.t += H.HEARTBEAT_S
    r.h.watchdog()
    assert any(x.startswith(f"health: STALLED, 0 checks, 0 alerting, last run {H.HEARTBEAT_S:.0f}s ago") for x in r.logs)


def test_watchdog_one_critical_push_when_the_monitor_stops_and_recovered_when_it_resumes():
    r, m = rig()
    m.t += TICK
    r.at(TICK, status=station_status())
    m.t += H.WATCHDOG_S - 1
    assert r.h.watchdog() == "ok" and not r.n.msgs
    m.t += 2
    assert r.h.watchdog() == "stalled"
    (p,) = r.n.msgs
    assert p["title"].startswith("Health monitor stalled") and p["priority"] == 4 and "rotating_light" in p["tags"]
    assert any(x.startswith("health: WATCHDOG") for x in r.logs)
    for _ in range(5):
        m.t += 30
        r.h.watchdog()
    assert len(r.n.msgs) == 1                                  # once per stall
    r.at(400, status=station_status())                         # a tick completes again
    assert r.h.watchdog() == "ok"
    assert len(r.n.msgs) == 2 and r.n.msgs[1]["title"].startswith("Recovered: Health monitor")
    assert any("Health monitor resumed" in x for x in r.logs)
    m.t += 30
    r.h.watchdog()
    assert len(r.n.msgs) == 2


def test_a_monitor_that_never_ran_is_stalled():
    r, m = rig()
    m.t += H.WATCHDOG_S + 1
    assert r.h.watchdog() == "stalled" and r.n.msgs[0]["title"].startswith("Health monitor stalled")


def test_watchdog_answers_while_a_tick_holds_the_lock():
    """A tick stuck holding the monitor's lock is what it looks for: it must never wait for it."""
    r, m = rig()
    done = threading.Event()
    r.h._lock.acquire()
    try:
        def other():
            m.t += H.WATCHDOG_S + 1
            r.h.watchdog()
            done.set()
        th = threading.Thread(target=other)
        th.start()
        th.join(5)
    finally:
        r.h._lock.release()
    assert done.is_set() and r.n.msgs[0]["title"].startswith("Health monitor stalled")


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_dead_monitor_thread_is_caught(monkeypatch):
    """The monitor's thread gone (a BaseException out of its loop): the watchdog, on another thread, says so."""
    r, m = rig()
    monkeypatch.setattr(H, "TICK_S", 0.001)

    def boom(now=None):
        raise SystemExit("gone")
    r.h.tick = boom
    th = threading.Thread(target=r.h.run, args=(threading.Event(),), daemon=True)
    th.start()
    th.join(5)
    assert not th.is_alive()
    m.t += H.WATCHDOG_S + 1
    assert r.h.watchdog() == "stalled" and len(r.n.msgs) == 1


def test_memwatch_loop_runs_the_health_watchdog_and_survives_its_errors(monkeypatch):
    import sizeup.cloud.memwatch as mw
    monkeypatch.setattr(mw, "CHECK_S", 0.001)
    calls, logs = [], []
    stop = threading.Event()

    def also():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")
        if len(calls) >= 3:
            stop.set()

    w = MemWatch(lambda *a: None, lambda: None, logs.append, read=lambda: None, also=also)
    th = threading.Thread(target=w.run, args=(stop,), daemon=True)
    th.start()
    th.join(5)
    assert len(calls) >= 3 and any("health watchdog: Error: RuntimeError" in x for x in logs)


def test_the_hub_wires_the_health_watchdog_into_memwatch(tmp_path):
    from sizeup.cloud.hub import HubApp
    from tests.test_cloud import hub_cfg
    app = HubApp(hub_cfg(tmp_path))
    w = app._memwatch()
    assert w.also == app.health.watchdog


def test_watchdog_thresholds_pinned():
    assert H.WATCHDOG_S == 90.0 and H.HEARTBEAT_S == 600.0 and H.WATCHDOG_PUSH_GAP_S == 600.0


def test_no_push_before_ninety_seconds_from_birth_with_a_slow_first_tick():
    r, m = rig()
    m.t += 89                                                  # the first tick still running at 89 s
    assert r.h.watchdog() == "ok"
    r.at(89, status=station_status())                          # ... then it completes
    m.t += 60
    assert r.h.watchdog() == "ok" and not r.n.msgs


def test_the_hub_stopping_is_no_stall():
    r, m = rig()
    m.t += TICK
    r.at(TICK, status=station_status())
    stop = threading.Event()
    stop.set()
    th = threading.Thread(target=r.h.run, args=(stop,), daemon=True)
    th.start()
    th.join(5)                                                 # its loop ends at once: the hub stopping (drained)
    m.t += 10 * H.WATCHDOG_S
    assert r.h.watchdog() == "stopped" and not r.n.msgs
    assert not any(x.startswith("health: WATCHDOG") for x in r.logs)


def test_a_flapping_tick_never_spams():
    """Stalled, resumed, stalled again within WATCHDOG_PUSH_GAP_S: the second stall is logged, not pushed (nor its
    Recovered); one after the gap is pushed again."""
    r, m = rig()
    m.t += H.WATCHDOG_S + 1
    r.h.watchdog()
    r.at(100, status=station_status())
    r.h.watchdog()
    assert [x["title"].split(":")[0] for x in r.n.msgs] == ["Health monitor stalled", "Recovered"]
    m.t += H.WATCHDOG_S + 1                                    # stalled again, ~3 min after the first push
    assert r.h.watchdog() == "stalled"
    r.at(200, status=station_status())
    r.h.watchdog()
    assert len(r.n.msgs) == 2 and len([x for x in r.logs if x.startswith("health: WATCHDOG")]) == 2
    m.t += H.WATCHDOG_PUSH_GAP_S                               # a stall after the gap: pushed
    r.h.watchdog()
    assert len(r.n.msgs) == 3 and r.n.msgs[2]["title"].startswith("Health monitor stalled")
