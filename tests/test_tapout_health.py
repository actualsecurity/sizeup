"""Tapout's alerts in station health (sizeup/prealert.py health_alert, sizeup/cloud/health.py): a key each, so one never
hides another, and each one's push, reminder, end, a hub restart in the middle and the key revoked. Every id is made up."""

from __future__ import annotations

import time

import pytest

from sizeup.cloud import health as health_mod
from sizeup.cloud.health import SETTLE_S, StationHealth, alert_kind, hub_own
from sizeup.prealert import HUB_STALE_S, PAGE_HOLD_S
from tests.test_tapout import body, http, run_hub, url

OK = {"armed": True, "line": "idle", "ntfy": "ok", "up_s": 5000}
NOT_ARMED = dict(OK, armed=False)
REFUSED = dict(OK, ntfy="refused")


class Notes:
    enabled = True

    def __init__(self):
        self.sent = []

    def send(self, title, text, **kw):
        self.sent.append((title, kw.get("priority")))
        return True


class World:
    """A hub with a key, one clock for the pre-alert and station health, and what was pushed about Tapout."""

    def __init__(self, path):
        self.path, self.t, self.n, self.notes = path, [time.time()], 0, Notes()
        self.start()
        self.token = self.h.app.cad.tapout.add("tapout-hq")

    def start(self):
        self.h = run_hub(self.path)
        self.health = self.h.app.health
        self.health.notifier = self.notes
        self.health.clock = self.h.app.prealert.clock = lambda: self.t[0]
        self.h.app.prealert.started = self.t[0]

    def deploy(self):
        self.h.close()
        self.start()
        self.tick()

    def post(self, type="heartbeat", status=OK, **kw):
        self.n += 1
        code, out = http(url(self.h), "POST", body(f"e-{self.n}", type, ago_s=0, status=status, **kw), self.token)
        assert code == 200, out

    def tick(self, after=5.0):
        self.t[0] += after
        self.health.tick(self.t[0])

    def beats(self, seconds, status=OK):
        """Heartbeats every 5 minutes for so long, checked after each."""
        for _ in range(int(seconds // 300)):
            self.post(status=status)
            self.tick(150)
            self.tick(150)

    def pushed(self):
        return [t for t, _ in self.notes.sent if "Tapout" in t]

    def open(self):
        return sorted(k for k in self.health.active if k.startswith("tapout"))


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(StationHealth, "run", lambda self, stop: None)     # ticked by the test alone
    w = World(tmp_path)
    yield w
    w.h.close()


# key -> (what starts it, the status its heartbeats carry while it lasts (None: none come), title, severity)
CASES = {
    "tapout:detector": (lambda w: w.post(status=NOT_ARMED), NOT_ARMED, "Tapout: Ring detector not armed", "critical"),
    "tapout:ntfy": (lambda w: w.post(status=REFUSED), REFUSED, "Tapout: ntfy is refusing the crew page", "critical"),
    "tapout:silent": (lambda w: (w.post(), w.tick(HUB_STALE_S + 30)), None, "Tapout silent", "warning"),
    "tapout:fault": (lambda w: w.post("fault", code="low_memory", title="Low memory"), None, "Tapout: Low memory", "warning"),
}


def last(w, status, seconds):
    """The condition goes on for so long (a fault says itself once; no heartbeat ends it here)."""
    if status:
        w.beats(seconds, status)
    else:
        for _ in range(int(seconds // 300)):
            w.tick(300)


def starts(w, title):
    return [t for t in w.pushed() if t.startswith(title)]


@pytest.mark.parametrize("key", CASES)
def test_pushed_once_reminded_if_critical_and_told_when_over(world, key):
    start, status, title, severity = CASES[key]
    start(world)
    world.tick()
    assert world.open() == [key] and world.health.active[key]["severity"] == severity
    last(world, status, 3600)
    assert len(starts(world, title)) == 1
    assert [p for t, p in world.notes.sent if t.startswith(title)] == [4 if severity == "critical" else 3]
    last(world, status, 3 * 3600)
    assert len(starts(world, "Still: " + title)) == (1 if severity == "critical" else 0)
    world.post()                                    # heard, armed, ntfy taking it
    world.tick()
    assert world.open() == []
    world.beats(SETTLE_S + 600)
    assert len(starts(world, "Recovered: " + title)) == 1 and len(starts(world, title)) == 1


@pytest.mark.parametrize("key", CASES)
def test_a_deploy_in_the_middle_neither_repeats_nor_ends_it(world, key):
    start, status, title, _ = CASES[key]
    start(world)
    world.tick()
    world.deploy()
    assert world.open() == [key]
    last(world, status, HUB_STALE_S + 1200)
    assert key in world.open()
    assert len(starts(world, title)) == 1 and not starts(world, "Recovered: " + title)


@pytest.mark.parametrize("key", CASES)
def test_revoking_the_key_ends_it_without_saying_it_recovered(world, key):
    start, _, title, _ = CASES[key]
    start(world)
    world.tick()
    world.h.app.cad.tapout.revoke("tapout-hq")
    world.tick()
    assert world.open() == []
    world.tick(SETTLE_S + 60)
    assert len(starts(world, "No longer watched: " + title)) == 1 and not starts(world, "Recovered: " + title)


def test_a_deploy_alone_does_not_raise_silence(world):
    world.post()
    world.t[0] += HUB_STALE_S - 60
    world.deploy()
    world.tick(120)
    assert world.open() == []


def test_a_minor_fault_never_hides_that_the_crew_will_not_be_paged(world):
    world.post("fault", code="restart_unexpected", title="Tapout restarted UNEXPECTEDLY")
    world.tick()
    world.tick(300)
    world.post()                                    # ends the restart: settling
    world.tick()
    world.tick(300)
    world.post(status=NOT_ARMED)
    world.tick()
    world.post(status=dict(NOT_ARMED, ntfy="refused"))
    world.tick()
    assert world.open() == ["tapout:detector", "tapout:ntfy"]
    assert len(starts(world, "Tapout: Ring detector not armed")) == 1
    assert len(starts(world, "Tapout: ntfy is refusing")) == 1
    assert world.h.app.prealert.tapout()["word"].startswith("Ring detector not armed")
    world.post(status=REFUSED)                      # armed again: ntfy's is still on
    world.tick()
    assert world.open() == ["tapout:ntfy"]
    view = world.h.app.prealert.device_view()
    assert view["ntfy"] == "refused" and view["state"] == "warn" and view["word"].startswith("ntfy is refusing")


def test_refused_holds_until_a_status_says_ok(world):
    world.post(status=REFUSED)
    world.post(status={"armed": True})              # says nothing about ntfy
    world.post("boot", status={})
    world.tick()
    assert world.open() == ["tapout:ntfy"]
    world.post("note", status=OK)
    world.tick()
    assert world.open() == []


def test_a_device_just_started_and_not_yet_armed_is_no_fault(world):
    world.post(status=dict(NOT_ARMED, up_s=2))
    world.tick()
    assert world.open() == []
    world.post("fault", code="not_armed", title="Ring detector NOT armed", status=dict(NOT_ARMED, up_s=61))
    world.tick()
    assert world.open() == ["tapout:detector"]       # one alert, not a second for the message


def test_a_stuck_line_is_one_critical_alert_with_the_devices_own_message(world):
    stuck = dict(OK, line="stuck")
    world.post("fault", code="line_stuck", title="Detector line STUCK active", status=stuck)
    world.post(status=stuck)
    world.tick()
    assert world.open() == ["tapout:detector"]


def test_the_kind_is_muted_for_a_time_only_and_is_the_hubs_own():
    assert alert_kind("tapout:detector") == "tapout" and hub_own("tapout:ntfy")
    assert "tapout" in health_mod.MUTE_KINDS and "tapout" in health_mod.MUTE_TIMED_ONLY


def test_a_lost_page_is_pushed_whatever_came_around_it(world):
    """Right after a restart warning, with a heartbeat and a crash report seconds later: pushed once, held 15 minutes,
    never "Recovered"."""
    world.post("fault", code="restart_unexpected", title="Tapout restarted UNEXPECTEDLY")
    world.tick()
    world.post("fault", code="page_failed", title="ALERT DELIVERY FAILED", text="The pre-alert was NOT sent.")
    world.post("fault", code="restart_unexpected", title="Tapout crash report")
    world.t[0] += 1
    world.post()
    world.tick()
    assert world.open() == ["tapout:page"]
    assert len(starts(world, "Tapout: ALERT DELIVERY FAILED")) == 1
    world.beats(PAGE_HOLD_S + SETTLE_S + 900)
    assert world.open() == [] and len(starts(world, "Tapout: ALERT DELIVERY FAILED")) == 1
    assert not starts(world, "Recovered: Tapout: ALERT") and not starts(world, "No longer watched")


def test_a_lost_page_told_by_ntfy_is_one_alert(world):
    """"Undelivered call before restart" goes to ntfy, with no code."""
    world.post()
    pa = world.h.app.prealert
    pa.status({"id": "s-1", "time": world.t[0] + 1, "title": "Undelivered call before restart", "message": "made up",
               "priority": 4})
    world.tick()
    world.post()
    world.tick()
    assert world.open() == ["tapout:page"]
    assert len(starts(world, "Tapout: Undelivered call before restart")) == 1
