"""#1377: a deploy's drain ends the GPU workers' long polls. A claim (and a challenger's watch) is a request in flight
for up to 25 s, and nothing ended it on SIGTERM: the web server waited its whole DRAIN_S (10 s) for it at most
updates, most of the hub's handover time."""

from __future__ import annotations

import threading
import time

import pytest

from sizeup import sttpool
from sizeup.cloud import infer
from sizeup.web import server as web_server
from tests.test_cloud import HubRun, call, hub_cfg


def test_the_drain_ends_the_gpu_workers_claims_at_once(tmp_path):
    hub = HubRun(hub_cfg(tmp_path))
    try:
        token = hub.app.hub.workers.add("gpu-1", "Test box")
        got: dict[str, tuple] = {}

        def claim(path):
            got[path] = call(hub.url + path, "POST", {"wait": 25, "state": "online"}, token=token, timeout=40.0)
        paths = ("/api/station/stt/claim", "/api/station/stt/infer/claim")
        polls = [threading.Thread(target=claim, args=(p,), daemon=True) for p in paths]
        for t in polls:
            t.start()
        end = time.monotonic() + 5.0
        while hub.server.gate.inflight < 2 and time.monotonic() < end:
            time.sleep(0.01)
        assert hub.server.gate.inflight == 2

        t0 = time.monotonic()
        hub.server.drain(wait_s=20.0)
        assert hub.server.gate.wait_idle(8.0), "the claims are still waiting"
        assert time.monotonic() - t0 < 8.0
        for t in polls:
            t.join(5.0)
        assert [got[p][0] for p in paths] == [200, 200]
        assert [got[p][1]["job"] for p in paths] == [None, None]
    finally:
        hub.close()


def test_after_end_polls_a_claim_returns_at_once_and_is_leased_nothing():
    pool = sttpool.Pool(enabled=lambda cls: True, log=lambda m: None)
    pool.end_polls()
    t0 = time.monotonic()
    assert pool.claim("gpu-1", 25.0, "online") is None
    lane = infer.Lane(log=lambda m: None)
    lane.end_polls()
    assert lane.claim("gpu-1", 25.0, "online") is None
    assert time.monotonic() - t0 < 2.0


def test_the_claims_end_before_the_consoles_are_told(tmp_path, monkeypatch):
    """No job is leased once new requests get 503: its worker could not fetch the audio."""
    monkeypatch.setattr(web_server, "DRAIN_NOTICE_S", 3.0)
    hub = HubRun(hub_cfg(tmp_path))
    try:
        token, told = hub.app.hub.workers.add("gpu-1", "Test box"), []
        cads = hub.server.cad_broadcaster
        real = cads.publish
        monkeypatch.setattr(cads, "publish", lambda *a, **kw: (told.append(hub.app.sttpool._ending), real(*a, **kw)))
        t = threading.Thread(target=call, args=(hub.url + "/api/station/stt/claim", "POST", {"wait": 25, "state": "online"}),
                             kwargs={"token": token, "timeout": 40.0}, daemon=True)
        t.start()
        end = time.monotonic() + 5.0
        while hub.server.gate.inflight < 1 and time.monotonic() < end:
            time.sleep(0.01)
        told.clear()
        hub.server.drain(wait_s=20.0)
        end = time.monotonic() + 5.0
        while not told and time.monotonic() < end:
            time.sleep(0.01)
        assert told and all(told)
        t.join(5.0)
        assert not t.is_alive()
    finally:
        hub.close()


def test_a_claim_caught_between_its_check_and_the_lock_is_leased_nothing(monkeypatch):
    lane = infer.Lane(log=lambda m: None)

    def busy(wid):
        lane.end_polls()                                  # the drain, just then
        return False
    monkeypatch.setattr(lane, "_busy", busy)
    monkeypatch.setattr(lane, "_ready", lambda w, now: True)
    monkeypatch.setattr(lane, "_best", lambda now: pytest.fail("a job was picked"))
    lane._queue.append(object())
    assert lane.claim("gpu-1", 1.0, "online") is None


def test_a_watch_returns_at_once_and_still_says_the_lease_is_held(monkeypatch):
    pool = sttpool.Pool(enabled=lambda cls: True, log=lambda m: None)
    monkeypatch.setattr(pool, "_held", lambda wid, lease: object())
    pool.end_polls()
    t0 = time.monotonic()
    assert pool.watch("gpu-1", "lease", 25.0) is True
    assert time.monotonic() - t0 < 2.0
