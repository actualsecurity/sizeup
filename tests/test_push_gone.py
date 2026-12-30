"""Which phones count as gone (their app deleted), over days: PushService.gone on push's own store, and what duty by
location makes of it (sizeup/api/v1/wire.py). No SNS: a refusal and an accepted send are written as a send writes
them. Invented phones."""
from __future__ import annotations

import threading

import pytest

from sizeup.api.v1 import wire
from sizeup.push.service import PushService
from sizeup.push.store import Store

MIN, H, DAY = 60.0, 3600.0, 86400.0
START = 1_800_000_000.0


class Hub:
    def __init__(self, tmp_path, monkeypatch, phones=8):
        self.t = START
        svc = self.push = PushService.__new__(PushService)
        svc.store, svc.clock = Store(tmp_path / "push.sqlite"), lambda: self.t
        svc._delete = lambda endpoint: None
        svc._fail = lambda words: None
        svc._endpoint_lock = threading.Lock()
        svc._endpoint = lambda app, token, device: f"arn:{device}"
        svc.ready = lambda: True
        svc.apps = type("Apps", (), {"app": lambda self, env: "app"})()
        monkeypatch.setattr(wire.push_service, "installed", lambda: svc)
        monkeypatch.setattr(wire, "epoch", lambda: self.t)
        monkeypatch.setattr(wire, "GONE_S", 0.0)
        self.live = wire._live(None)
        for n in range(phones):
            self.register(f"p{n}")
        self.t += H

    def register(self, device):
        self.push.register(device, f"{device}@example.org", "production", "token", "authorized", "off")

    def refused(self, *devices):
        for d in devices:
            self.push._rejected(d, f"arn:{d}")

    def accepted(self, *devices):
        for d in devices:
            self.push._accepted(d)

    def day(self, days=1.0):
        """Each day a send to everybody still registered and answering, and the sender's tidying."""
        self.t += days * DAY
        self.push._prune(self.t)

    def counts(self, device, said=START):
        return self.live(device, said)


@pytest.fixture
def push(tmp_path, monkeypatch):
    return Hub(tmp_path, monkeypatch)


def gone_for_good_from_day_6(push, *devices):
    """Still refused at every send, and after push has forgotten the registration."""
    for day in range(1, 31):
        push.day()
        push.accepted("p7")
        left = [d for d in devices if push.push.store.one("SELECT 1 AS x FROM push_phones WHERE device_id = ?", (d,))]
        push.refused(*left)
        for d in devices:
            assert push.counts(d) is (None if day < 6 else False), (d, day)


def test_one_app_deleted(push):
    push.refused("p0")
    assert push.counts("p0") is None and push.counts("p1") is True
    gone_for_good_from_day_6(push, "p0")


def test_two_deleted_at_different_times_do_not_hide_each_other(push):
    push.refused("p0")
    push.t += 3 * DAY
    push.refused("p1", "p0")                                   # (the same send refuses both)
    assert push.counts("p0") is None and push.counts("p1") is None
    push.day(3.5)
    assert push.counts("p0") is False and push.counts("p1") is None       # each by its own first refusal
    push.day(3)
    assert push.counts("p0") is False and push.counts("p1") is False


def test_two_in_the_same_call_are_gone(push):
    push.refused("p0", "p1")
    assert push.counts("p0") is None and push.counts("p1") is None
    gone_for_good_from_day_6(push, "p0", "p1")


def test_three_at_once_are_taken_for_a_fault_for_a_day(push):
    push.refused("p0", "p1", "p2")
    push.t += 1
    push.accepted("p7")
    for t in (0, H, 23 * H):
        push.t = START + H + t
        assert [push.counts(d) for d in ("p0", "p1", "p2")] == [True, True, True], t
    push.t = START + H + DAY
    assert [push.counts(d) for d in ("p0", "p1", "p2")] == [None, None, None]
    push.day(6)
    assert push.counts("p0") is False


def test_three_at_once_with_nothing_accepted_since_stay_until_push_forgets_them(push):
    push.refused("p0", "p1", "p2")
    push.day(5)
    assert push.counts("p0") is True
    push.day(2.1)                                              # (their registrations are forgotten)
    assert not push.push.store.one("SELECT 1 AS x FROM push_phones WHERE device_id = 'p0'")
    assert push.counts("p0") is False and push.counts("p0", push.t) is True


def test_a_push_fault_over_a_few_phones_that_ends(push):
    push.refused("p0", "p1", "p2")
    push.t += H
    push.accepted("p0", "p1", "p2")
    for _ in range(10):
        push.day()
        assert [push.counts(d) for d in ("p0", "p1", "p2")] == [True, True, True]


def test_registering_again_on_day_3_brings_it_back(push):
    push.refused("p0")
    push.day(3)
    assert push.counts("p0") is None
    push.register("p0")
    assert push.counts("p0") is True


def test_a_forgotten_registration_makes_no_old_value_count(push):
    push.refused("p0")
    push.day(8)
    assert not push.push.store.one("SELECT 1 AS x FROM push_phones WHERE device_id = 'p0'")
    assert push.counts("p0") is False
    assert push.counts("p0", push.t) is True                   # it has spoken since
    push.register("p0")
    assert push.counts("p0") is True                           # it registered again
