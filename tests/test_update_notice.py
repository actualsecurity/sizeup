"""The "update coming" notice (sizeup/updatenotice.py): a standby's beacon beside the lock tells the serving leader a
handover is about a minute away; the leader's consoles are told "soon" in the state push, "now" in the drain's last push,
and nothing when the standby goes away or never takes over. Warn only: the handover itself is untouched."""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from pathlib import Path

import pytest

from sizeup import updatenotice as un
from sizeup.cloud.memwatch import MemWatch
from sizeup.updatenotice import Notice

ROOT = Path(__file__).resolve().parent.parent


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def beacon(holder="task/new", role="standby", at=None, clock=None):
    return {"holder": holder, "build": "bbbb2222", "role": role, "at": clock.t if at is None else at}


# -- the leader's view --------------------------------------------------------------------------------------------------

def test_nothing_without_a_beacon_or_with_our_own():
    c = Clock()
    n = Notice(clock=c)
    assert n.current() is None
    n.beacon(None, "task/me")
    assert n.current() is None
    n.beacon(beacon("task/me", clock=c), "task/me")      # the new leader reads its own (old) beacon: not news
    assert n.current() is None


def test_a_fresh_standby_beacon_is_soon_since_first_seen():
    c = Clock()
    n = Notice(clock=c)
    n.beacon(beacon(role="starting", clock=c), "task/me")
    assert n.current() == {"state": "soon", "since": round(c.t)}
    first = c.t
    c.t += 30
    n.beacon(beacon(clock=c), "task/me")
    assert n.current() == {"state": "soon", "since": round(first)}


def test_a_standby_that_goes_away_clears_it():
    c = Clock()
    n = Notice(clock=c)
    n.beacon(beacon(clock=c), "task/me")
    assert n.current()["state"] == "soon"
    n.beacon(beacon(role="gone", clock=c), "task/me")      # stopped (a deploy rolled back): its last write
    assert n.current() is None
    n.beacon(beacon(clock=c), "task/me")
    at = c.t
    c.t += un.FRESH_S + 1                                  # killed: no last write, the beacon just stops
    n.beacon(beacon(at=at, clock=c), "task/me")
    assert n.current() is None


def test_a_standby_that_never_takes_over_is_announced_at_most_soon_max():
    c = Clock()
    n = Notice(clock=c)
    for _ in range(int(un.SOON_MAX_S // 10) + 3):
        n.beacon(beacon(clock=c), "task/me")
        c.t += 10
    assert n.current() is None
    n.beacon(beacon(clock=c), "task/me")                    # still there: not announced again
    assert n.current() is None
    n.beacon(beacon("task/another", clock=c), "task/me")   # another one is
    assert n.current()["state"] == "soon"


def test_a_planned_handover_is_soon_at_once_and_bounded():
    c = Clock()
    n = Notice(clock=c)
    n.planned()
    assert n.current() == {"state": "soon", "since": round(c.t)}
    c.t += un.SOON_MAX_S + 1
    assert n.current() is None


def test_draining_is_now_whatever_else():
    c = Clock()
    n = Notice(clock=c)
    n.beacon(beacon(clock=c), "task/me")
    n.draining()
    assert n.current() == {"state": "now", "since": round(c.t)}
    n.beacon(beacon(role="gone", clock=c), "task/me")       # the new task took over: still "now" here
    assert n.current()["state"] == "now"


# -- the beacon and the watcher (S3 faked) ------------------------------------------------------------------------------

class FakeObj:
    key = "sizeup-hub/standby.json"

    def __init__(self):
        self.doc = None
        self.puts = []

    def _call(self, method, headers, body=b""):
        assert method == "PUT"
        self.doc = json.loads(body)
        self.puts.append(self.doc["role"])
        return 200, {}, b""

    def get(self):
        return self.doc, '"e"'


def test_the_standby_writes_its_beacon_while_standing_by_then_says_gone():
    obj, stop, role = FakeObj(), threading.Event(), ["starting"]
    t = threading.Thread(target=un.run_beacon, args=(lambda: role[0], "task/new", "bbbb2222", stop),
                         kwargs={"obj": obj, "every_s": 0.02})
    t.start()
    time.sleep(0.1)
    role[0] = "standby"
    time.sleep(0.1)
    assert obj.doc["holder"] == "task/new" and obj.doc["role"] == "standby" and abs(obj.doc["at"] - time.time()) < 5
    role[0] = "takeover"                                    # it stops standing by: one last write, then nothing
    t.join(2)
    assert not t.is_alive() and obj.puts[-1] == "gone" and obj.puts.count("gone") == 1


def test_a_standby_stopped_by_ecs_says_gone():
    obj, stop = FakeObj(), threading.Event()
    t = threading.Thread(target=un.run_beacon, args=(lambda: "standby", "task/new", "b", stop),
                         kwargs={"obj": obj, "every_s": 0.02})
    t.start()
    time.sleep(0.05)
    stop.set()                                              # SIGTERM while standing by (a deploy called off)
    t.join(2)
    assert not t.is_alive() and obj.puts[-1] == "gone"


def test_the_leader_reads_the_beacon_into_its_notice():
    obj, stop = FakeObj(), threading.Event()
    n = Notice()
    logs = []
    t = threading.Thread(target=un.watch, args=(stop, n), kwargs={"obj": obj, "me": lambda: "task/me", "every_s": 0.02,
                                                                    "log": logs.append})
    t.start()
    try:
        time.sleep(0.1)
        assert n.current() is None
        obj.doc = {"holder": "task/new", "role": "standby", "at": time.time()}
        deadline = time.monotonic() + 3
        while n.current() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        assert n.current()["state"] == "soon"
        obj.doc = {"holder": "task/new", "role": "gone", "at": time.time()}
        while n.current() is not None and time.monotonic() < deadline + 3:
            time.sleep(0.02)
        assert n.current() is None
        assert logs == ["update notice: soon", "update notice: cleared"]
    finally:
        stop.set()
        t.join(2)


def test_no_bucket_no_beacon_and_no_watcher():
    assert un._obj({}) is None
    un.run_beacon(lambda: "standby", "h", "b", threading.Event())     # returns at once (no LITESTREAM_BUCKET here)


def test_own_holder_is_the_lease_files(tmp_path):
    p = tmp_path / "lease.json"
    p.write_text(json.dumps({"holder": "arn:task/abc", "generation": 3}))
    assert un.own_holder({"SIZEUP_LEASE_FILE": str(p)}) == "arn:task/abc"
    assert un.own_holder({}) == ""


def test_the_supervisor_starts_the_beacon_reading_only_its_role():
    src = (ROOT / "sizeup" / "handoff.py").read_text()
    assert "updatenotice.run_beacon, args=(lambda: sup.role, lock.holder, lock.build, sup.term)" in src


# -- memwatch: a planned handover is announced ----------------------------------------------------------------------------

def test_a_memwatch_handover_announces_soon_and_a_refused_one_does_not():
    for refuse, want in (("", ["planned"]), ("AccessDenied", [])):
        said = []
        w = MemWatch(lambda *a: None, lambda: None, lambda m: None,
                     read=lambda: {"used": int(1.9e9), "limit": int(2e9), "pct": 95.0},
                     redeploy=lambda: refuse, clock=lambda: 1000.0, planned=lambda: said.append("planned"))
        w.tick()
        assert said == want


# -- the state push and the drain -----------------------------------------------------------------------------------------

@pytest.fixture
def site(tmp_path, monkeypatch):
    from tests.test_settings_no_redraw import Site
    s = Site(tmp_path, monkeypatch)
    yield s
    s.ws.shutdown()


def state(site):
    with urllib.request.urlopen(site.base + "/api/cad/state", timeout=10) as r:
        return json.loads(r.read())


def test_the_state_says_soon_only_with_a_standby_coming(site):
    assert state(site)["update"] is None
    n = site.cad.update_notice
    n.beacon({"holder": "task/new", "role": "standby", "at": time.time()}, "task/me")
    assert state(site)["update"]["state"] == "soon"
    n.beacon({"holder": "task/new", "role": "gone", "at": time.time()}, "task/me")
    assert state(site)["update"] is None


def test_the_drains_last_push_says_updating_before_the_stream_ends(site):
    r = urllib.request.urlopen(site.base + "/api/cad/stream", timeout=15)
    events = []

    def read():
        for line in r:
            if line.startswith(b"data: "):
                events.append(json.loads(line[6:]))
    t = threading.Thread(target=read, daemon=True)
    t.start()
    deadline = time.monotonic() + 10
    while not events and time.monotonic() < deadline:
        time.sleep(0.05)
    assert events and events[0].get("update") is None
    site.ws.drain(wait_s=2)
    t.join(10)
    assert not t.is_alive()                                 # the stream ended
    assert events[-1].get("update", {}).get("state") == "now"
