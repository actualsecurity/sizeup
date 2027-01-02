"""Alerts to the app (#563) against a fake SNS and a real CAD: what is sent, how loud, once, and never private."""
from __future__ import annotations

import http.client
from datetime import datetime
from typing import NamedTuple
import json
import re
import time

import sqlite3

import pytest

from sizeup import airport_watch
from sizeup.cad import alarms as cad_alarms
from sizeup.cad import sources as cad_sources
from sizeup.cad.service import Cad, Settings
from sizeup.fence import FencedWrite
from sizeup.cad.store import TZ
from sizeup.push import rule, service, sns, sources
from sizeup.push.store import Store

ARN = "arn:aws:sns:us-east-1:000000000000:app/APNS/sizeup-test"
T0 = 1_800_000_000.0
TOKEN = "ab" * 32


class Clock:
    def __init__(self):
        self.t = T0

    def __call__(self):
        return self.t


class FakeSns:
    def __init__(self):
        self.sent: list[tuple[str, dict, dict]] = []
        self.deleted: list[str] = []
        self.fail: list[Exception] = []
        self.during = None
        self.enabled: list[str] = []

    def create_endpoint(self, app, token, user_data=""):
        return app.replace(":app/", ":endpoint/") + "/" + token[:8] + user_data

    def set_attributes(self, arn, attrs):
        if attrs.get("Enabled") == "true":
            self.enabled.append(arn)

    def delete_endpoint(self, arn):
        self.deleted.append(arn)

    def publish(self, endpoint, message, attributes=None):
        if self.fail:
            raise self.fail.pop(0)
        if self.during is not None:
            fn, self.during = self.during, None
            fn()
        payload = json.loads(message.get("APNS") or message["APNS_SANDBOX"])
        self.sent.append((endpoint, payload, attributes))
        return "m"


class SignIn:
    def __init__(self):
        self.revoked: set[str] = set()
        self.hooks = []

    def device_active(self, device_id):
        return device_id not in self.revoked

    def session_live(self, device_id):
        return True

    def add_revoke_hook(self, fn):
        self.hooks.append(fn)


class Hub:
    """A CAD, the push service and the fakes around it; publishes run inline."""

    def __init__(self, tmp_path, cad=None, clock=None, **kw):
        self.clock = clock or Clock()
        self.path = tmp_path
        tmp_path.mkdir(exist_ok=True)
        self.cad = cad or Cad(Settings(db=str(tmp_path / "cad.sqlite")), clock=self.clock, log=lambda m: None)
        self.sns, self.signin, self.logs = FakeSns(), SignIn(), []
        self.people = {"pat@example.org": {"active": True, "may": "viewer"},
                       "lee@example.org": {"active": True, "may": "app_admin"}}
        self.leader = True
        self.policy: dict = {}
        self.svc = self.make(**kw)

    def make(self, **kw):
        args = dict(signin=self.signin, sns=self.sns, active=lambda: True, critical_on=True, clock=self.clock,
                    log=self.logs.append, submit=lambda fn: fn(), settings=lambda: self.policy,
                    draining=lambda: False)
        args.update(kw)
        return service.PushService(Store(self.path / "hub.sqlite", may_write=lambda: self.leader),
                                   sns.Apps(apns=ARN), self.cad, self.standing, **args)

    def standing(self, email):
        return self.people.get(email, {"active": False, "may": "viewer"})

    def phone(self, device="d1", email="pat@example.org", critical="authorized", token=TOKEN):
        self.svc.register(device, email, "production", token + device.encode().hex(), "authorized", critical)

    def call(self, address="12 Example St", **kw):
        kw.setdefault("source", "manual")
        kw.setdefault("emergency", True)
        kw.setdefault("remarks", "caller Jordan Sample says patient 80 years old")
        kw.setdefault("caller_name", "Jordan Sample")
        kw.setdefault("type", "STRU")
        kw.setdefault("lat", None)
        return self.cad.store.create_incident(address=address, **kw)

    def tick(self, s=1.0):
        self.clock.t += s
        self.svc.tick()

    def rows(self):
        return self.svc.store.q("SELECT * FROM push_outbox ORDER BY alert, device_id")


@pytest.fixture(autouse=True)
def no_street_lists(monkeypatch):
    """The known streets are global, and another test may leave its own loaded: these read addresses with none."""
    monkeypatch.setattr(cad_sources, "STREETS", {})
    monkeypatch.setattr(cad_sources, "_UNINDEXED", frozenset())


@pytest.fixture
def hub(tmp_path):
    h = Hub(tmp_path)
    yield h
    h.svc.store.close()


def test_a_new_call_is_critical_once_with_its_place_and_nothing_private(hub):
    hub.phone()
    iid = hub.call()
    hub.tick()
    hub.tick()
    assert len(hub.sns.sent) == 1
    _, p, attrs = hub.sns.sent[0]
    assert p["aps"]["interruption-level"] == "critical"
    assert p["aps"]["sound"] == {"critical": 1, "name": "default", "volume": 1.0}
    assert p["aps"]["alert"]["body"] == "12 Example St"
    assert p["sizeup"]["id"] == f"dispatch:{iid}" == attrs["AWS.SNS.MOBILE.APNS.COLLAPSE_ID"]
    assert p["sizeup"]["incident"] == str(iid)
    assert attrs["AWS.SNS.MOBILE.APNS.PUSH_TYPE"] == "alert" and attrs["AWS.SNS.MOBILE.APNS.PRIORITY"] == "10"
    assert 0 < int(attrs["AWS.SNS.MOBILE.APNS.TTL"]) <= sources.TTL["dispatch"]
    assert "Jordan" not in json.dumps(p) and "patient" not in json.dumps(p)


def test_free_text_as_an_address_is_not_sent(hub):
    hub.phone()
    hub.call(address="ask for Jordan Sample at the back door")
    hub.tick()
    assert hub.sns.sent[0][1]["aps"]["alert"]["body"] == sources.NO_ADDRESS


def test_a_correction_and_the_close_replace_it_silently(hub):
    hub.phone()
    iid = hub.call()
    hub.tick()
    hub.cad.store.update_incident(iid, {"address": "14 Example St"}, operator="x")
    hub.tick(service.QUIET_AFTER_LOUD_S)
    hub.cad.store.close(iid, hub.cad.store.lists.disposition_codes[0], operator="x")
    hub.tick()
    (_, first, _), (_, changed, a2), (_, ended, a3) = hub.sns.sent
    for p in (changed, ended):
        assert "sound" not in p["aps"] and p["sizeup"]["id"] == first["sizeup"]["id"]
    assert changed["aps"]["interruption-level"] == "active" and changed["aps"]["alert"]["body"] == "14 Example St"
    assert ended["aps"]["interruption-level"] == "passive" and ended["aps"]["alert"]["title"] == "Call closed"
    assert a3["AWS.SNS.MOBILE.APNS.PRIORITY"] == "5"
    assert [p["sizeup"]["rev"] for p in (first, changed, ended)] == [1, 2, 3]
    # each one also wakes the app, to change or take off the call on the lock screen
    assert all(p["aps"]["content-available"] == 1 for p in (first, changed, ended))


def test_critical_needs_the_config_the_phone_and_the_persons_choice(hub, tmp_path):
    hub.phone("d1", critical="denied")
    hub.phone("d2", critical="authorized")
    hub.phone("d3", "lee@example.org")
    hub.svc.set_choices("lee@example.org", {**service.DEFAULT_CHOICES, "dispatch": "ordinary"})
    hub.call()
    hub.tick()
    level = {e[-2:]: p["aps"]["interruption-level"] for e, p, _ in hub.sns.sent}
    assert level == {"d1": "time-sensitive", "d2": "critical", "d3": "active"}
    hub.sns.sent.clear()
    hub.svc.critical_on = False                 # the stopgap: the config alone
    hub.call(address="16 Example St")
    hub.tick()
    assert {p["aps"]["interruption-level"] for _, p, _ in hub.sns.sent} == {"time-sensitive", "active"}


def test_off_a_revoked_device_and_a_gone_person_get_nothing(hub):
    hub.phone("d1")
    hub.phone("d2", "lee@example.org")
    hub.phone("d3", "lee@example.org")
    hub.svc.set_choices("pat@example.org", {**service.DEFAULT_CHOICES, "dispatch": "off"})
    hub.signin.revoked.add("d2")
    hub.call()
    hub.tick()
    assert [e[-2:] for e, _, _ in hub.sns.sent] == ["d3"]
    hub.signin.hooks[0]({"id": "d3"})            # the sign-in's Revoke
    assert hub.svc.state("d3", "lee@example.org")["registered"] is False and len(hub.sns.deleted) == 1


def test_fail_closed_without_the_sign_in_or_the_feature_and_nothing_is_written(tmp_path):
    h = Hub(tmp_path, signin=None)
    h.call()
    h.tick()
    with pytest.raises(service.PushError) as e:
        h.phone()
    assert e.value.status == 503 and not (tmp_path / "hub.sqlite").exists()
    off = h.make(active=lambda: False)
    off.tick()
    assert not (tmp_path / "hub.sqlite").exists() and off.health_row() is None


def test_a_restart_and_a_handover_send_nothing_twice(hub):
    hub.phone()
    hub.call()
    hub.tick()
    standby = hub.make()
    hub.leader = False
    standby.tick()
    hub.leader = True
    standby.tick()
    assert len(hub.sns.sent) == 1


def test_a_draining_hub_claims_nothing_and_the_next_one_sends(hub):
    hub.phone()
    hub.svc.draining = lambda: True
    hub.call()
    hub.tick()
    assert hub.sns.sent == []
    hub.make().tick()
    assert len(hub.sns.sent) == 1


def test_a_send_left_by_a_dead_process_is_sent_again(hub):
    hub.phone()
    hub.call()
    held = []
    hub.svc._submit = held.append                # claimed, then the process dies before publishing
    hub.tick()
    assert hub.rows()[0]["state"] == "sending" and len(held) == 1
    hub.make().tick()
    assert len(hub.sns.sent) == 1 and hub.rows()[0]["state"] == "accepted"


def test_a_call_already_old_when_first_seen_is_never_sent(hub):
    hub.phone()
    hub.call()
    hub.tick(sources.TTL["dispatch"] + 1)
    assert hub.sns.sent == [] and hub.rows() == []


def test_the_phone_ringing_then_the_call(hub):
    from sizeup.prealert import PreAlerts
    pa = PreAlerts(hub.cad, "http://127.0.0.1:1", "", "", log=lambda m: None)
    hub.phone()
    pa.ring({"id": "r1", "time": hub.clock.t, "title": "STATION PHONE RINGING", "message": "Incoming call"})
    hub.tick()
    pid = hub.cad.store.one("SELECT id FROM prealerts")["id"]
    pa.dismiss(pid, {"operator": "Jordan Sample", "reason": "a sales call"})
    hub.tick(service.QUIET_AFTER_LOUD_S)
    (_, ring, _), (_, gone, _) = hub.sns.sent
    assert ring["aps"]["alert"] == {"title": "Possible call", "body": "Station phone ringing"}
    assert ring["aps"]["interruption-level"] == "critical"
    assert "content-available" not in ring["aps"]                       # no call yet: nothing to read again
    assert gone["aps"]["alert"]["title"] == "Dismissed" and "sound" not in gone["aps"]
    assert "Jordan" not in json.dumps(gone) and "sales" not in json.dumps(gone)


def test_a_mayday_says_no_words_heard_and_no_name(hub):
    hub.phone()
    hub.cad.alarms.on_traffic({"id": "t1", "start": hub.clock.t, "end": hub.clock.t + 3, "source": hub.cad.s.tactical[0],
                               "text": "mayday mayday this is Jordan I am trapped", "emergency": True,
                               "radio_id": "1234567", "unit": "Jordan Sample",
                               "talkgroup": None})
    row = hub.cad.store.one("SELECT level FROM alarms")
    assert row, "the alarm was not raised: the test's channel is not one of ours"
    hub.tick()
    _, p, _ = hub.sns.sent[0]
    assert p["sizeup"]["kind"] == "emergency" and p["aps"]["interruption-level"] == "critical"
    text = json.dumps(p)
    assert "trapped" not in text and "Jordan" not in text and "1234567" not in text


def test_a_broken_reader_does_not_stop_the_others_and_is_shown(hub, monkeypatch):
    def broken(cad, now, since):
        raise RuntimeError("x")
    monkeypatch.setattr(sources, "READERS", (broken, sources.dispatches))
    hub.phone()
    hub.call()
    hub.tick()
    assert len(hub.sns.sent) == 1 and "broken: RuntimeError" in hub.svc.health_row()["why"]


def test_the_test_alert_reaches_only_the_callers_phone_even_before_the_switch(hub):
    hub.svc.critical_on = False
    hub.phone("d1", "lee@example.org")
    hub.phone("d2")
    out = hub.svc.send_test("key-000001", "d1", "lee@example.org", "critical")
    hub.tick()
    hub.svc.send_test("key-000001", "d1", "lee@example.org", "critical")
    hub.tick()
    assert out["state"] == "queued" and len(hub.sns.sent) == 1
    assert hub.sns.sent[0][0][-2:] == "d1" and hub.sns.sent[0][1]["aps"]["interruption-level"] == "critical"
    assert hub.sns.sent[0][1]["sizeup"]["test"] is True
    hub.phone("d3", "lee@example.org", critical="denied")
    with pytest.raises(service.PushError) as e:
        hub.svc.send_test("key-000002", "d3", "lee@example.org", "critical")
    assert e.value.code == "critical_not_allowed"


def test_health_names_who_has_not_allowed_critical(hub):
    hub.phone("d1", critical="denied")
    hub.phone("d2", "lee@example.org")
    why = hub.svc.health_row()["why"]
    assert "critical not allowed: pat" in why and "lee" not in why


def test_a_standby_registers_nothing(hub):
    hub.leader = False
    with pytest.raises(FencedWrite):
        hub.phone()
    assert hub.sns.sent == []


def test_reading_the_state_creates_nothing(hub, tmp_path):
    assert hub.svc.state("d1", "pat@example.org")["registered"] is False
    assert not (tmp_path / "hub.sqlite").exists()


def test_the_hubs_hook_is_idle_without_the_sign_in_and_adds_one_health_row(hub, tmp_path):
    from types import SimpleNamespace
    from sizeup.push import wire
    rows = [{"key": "other"}]
    app = SimpleNamespace(cfg=SimpleNamespace(cad_db=str(tmp_path / "cad.sqlite"), mobile_critical_alerts=False),
                          cad=hub.cad, fence=None, health=SimpleNamespace(feeds=lambda: list(rows)))
    on = {"push": False}
    svc = wire.wire(app, SimpleNamespace(allows=on.get), env={"SIZEUP_SNS_APNS_ARN": ARN}, log=lambda m: None)
    try:
        assert svc._thread is None and app.health.feeds() == rows and hub.cad.alarms.on_push == svc.due
        on["push"] = True
        assert app.health.feeds()[-1]["state"] == "not configured"
        assert not (tmp_path / "hub.sqlite").exists()
    finally:
        service.install(None)


# -- the rule: it reaches every phone with its sound, or an admin can see that it did not ---------------------------

def bodies(hub):
    return [p["aps"]["alert"]["body"] for _, p, _ in hub.sns.sent]


def titles(hub):
    return [p["aps"]["alert"]["title"] for _, p, _ in hub.sns.sent]


def sounds(hub):
    return ["sound" in p["aps"] for _, p, _ in hub.sns.sent]


def raw(hub, sql, args=()):
    hub.cad.store.db.execute(sql, args)


def note(hub, iid, text, kind):
    raw(hub, "INSERT INTO events (incident_id, kind, text, operator, at) VALUES (?, ?, ?, '', ?)",
        (iid, kind, text, hub.clock.t))


def test_a_card_edited_while_its_first_send_fails_still_sounds(hub):
    hub.phone()
    iid = hub.call()
    hub.sns.fail = [sns.SnsError("x", "Network")]
    hub.tick()
    hub.cad.store.update_incident(iid, {"address": "14 Example St"}, operator="x")
    hub.tick(2)
    assert bodies(hub) == ["14 Example St"] and sounds(hub) == [True]
    assert hub.sns.sent[0][1]["sizeup"]["phase"] == "new"


def test_a_card_edited_during_the_send_sounds_once_then_updates_silently(hub):
    hub.phone()
    iid = hub.call()

    def edit():
        hub.cad.store.update_incident(iid, {"address": "14 Example St"}, operator="x")
        hub.svc.tick()
    hub.sns.during = edit
    hub.tick()
    hub.tick(service.QUIET_AFTER_LOUD_S)
    assert bodies(hub) == ["12 Example St", "14 Example St"] and sounds(hub) == [True, False]


def test_a_call_over_before_it_could_be_sent_is_counted(hub):
    hub.phone()
    iid = hub.call()
    hub.sns.fail = [sns.SnsError("x", "Throttling", 400)]
    hub.tick()
    hub.cad.store.close(iid, hub.cad.store.lists.disposition_codes[0], operator="x")
    hub.tick(5)
    assert hub.sns.sent == [] and hub.rows()[0]["state"] == "failed"
    assert "1 send(s) failed or expired" in hub.svc.health_row()["why"]


@pytest.mark.parametrize("error", [
    sns.SnsError("x", "Throttling", 400), sns.SnsError("x", "HTTP 500", 500), sns.SnsError("x", "Network"),
    sns.SnsError("x", "NoCredentials"), sns.SnsError("x", "ExpiredToken", 403), sns.SnsError("x", "BadAnswer"),
    sns.SnsError("x", "AuthorizationError", 403), http.client.IncompleteRead(b"")])
def test_anything_passing_is_tried_again_until_it_goes(hub, error):
    hub.phone()
    hub.call()
    hub.sns.fail = [error]
    hub.tick()
    hub.tick(2)
    assert len(hub.sns.sent) == 1


def test_an_outage_is_retried_for_the_whole_life_of_the_alert(hub):
    hub.phone()
    hub.call()
    hub.sns.fail = [sns.SnsError("x", "Network")] * 1000
    for _ in range(19):
        hub.tick(30)                              # 570 of its 600 s
    hub.sns.fail = []
    hub.tick(29)
    assert len(hub.sns.sent) == 1


def test_an_alert_that_never_went_expires_and_is_shown(hub):
    hub.phone()
    hub.call()
    hub.sns.fail = [sns.SnsError("x", "Network")] * 1000
    hub.tick()
    for _ in range(25):
        hub.tick(30)
    assert hub.rows()[0]["state"] == "expired" and hub.sns.sent == []
    assert hub.svc.health_row()["state"] == "error"


def test_a_permanent_refusal_is_not_repeated(hub):
    hub.phone()
    hub.call()
    hub.sns.fail = [sns.SnsError("x", "InvalidParameter", 400)]
    hub.tick()
    hub.tick(40)
    assert hub.sns.sent == [] and hub.rows()[0]["state"] == "failed"


@pytest.mark.parametrize("who", ["standing", "signin"])
def test_a_passing_error_in_the_person_check_loses_nothing(hub, who):
    hub.phone()
    hub.call()
    broken = {"on": True}

    def flaky(real):
        def f(x):
            if broken["on"]:
                raise OSError("busy")
            return real(x)
        return f
    if who == "standing":
        hub.svc.standing = flaky(hub.svc.standing)
    else:
        hub.signin.device_active = flaky(hub.signin.device_active)
    hub.tick()
    hub.tick(3)
    assert hub.sns.sent == [] and hub.rows()[0]["state"] == "queued"
    broken["on"] = False
    hub.tick(6)
    assert len(hub.sns.sent) == 1


def test_a_fault_that_rejects_every_phone_deletes_none_and_heals(hub):
    hub.phone("d1")
    hub.phone("d2")
    hub.call()
    hub.sns.fail = [sns.SnsError("x", "EndpointDisabled", 400)] * 2
    hub.tick()
    assert len(hub.svc.store.q("SELECT 1 FROM push_phones")) == 2 and hub.sns.deleted == []
    row = hub.svc.health_row()
    assert row["state"] == "error" and "rejected by the push service: pat" in row["why"]
    hub.tick(3)
    assert len(hub.sns.sent) == 2 and len(hub.sns.enabled) >= 2
    assert hub.svc.store.q("SELECT 1 FROM push_phones WHERE disabled IS NOT NULL") == []


def test_only_a_few_long_dead_phones_are_pruned(hub):
    for d in ("d1", "d2", "d3"):
        hub.phone(d)
    old = hub.clock.t - service.DISABLED_KEEP_S - 1
    hub.svc.store.run("UPDATE push_phones SET disabled = ?", (old,))
    hub.svc._prune(hub.clock.t)
    assert len(hub.svc.store.q("SELECT 1 FROM push_phones")) == 3       # all at once: a fault, not dead phones
    hub.svc.store.run("UPDATE push_phones SET disabled = NULL WHERE device_id != 'd1'")
    hub.svc._prune(hub.clock.t)
    assert [r["device_id"] for r in hub.svc.store.q("SELECT device_id FROM push_phones")] == ["d2", "d3"]


def test_a_late_delete_never_removes_a_registration_made_since(hub):
    held = []
    hub.phone()
    hub.svc._submit = held.append
    hub.svc.unregister("d1")
    hub.phone()                                   # the same token: the same ARN
    held.pop()()
    assert hub.sns.deleted == []


@pytest.mark.parametrize("kind_call", ["call", "ring"])
def test_no_cap_drops_a_call_or_a_prealert(hub, kind_call):
    hub.policy = {kind: {"per_hour": 1} for kind in service.KINDS}
    hub.phone()
    for n in range(3):
        if kind_call == "call":
            hub.call(address=f"{n + 10} Example St")
        else:
            ring(hub, n)
        hub.tick()
    assert len(hub.sns.sent) == 3 and "check for a fault" in hub.svc.health_row()["why"]


def ring(hub, n=0):
    from sizeup.prealert import PreAlerts
    hub.clock.t += 600 if n else 0
    pa = PreAlerts(hub.cad, "http://127.0.0.1:1", "", "", log=lambda m: None)
    pa.ring({"id": f"r{n}", "time": hub.clock.t, "title": "STATION PHONE RINGING", "message": "x"})


def test_aircraft_is_capped_and_the_cap_is_counted(hub):
    hub.policy = {"aircraft": {"per_hour": 1}}
    hub.phone()
    for n in range(2):
        squawk(hub, n)
        hub.tick()
    assert len(hub.sns.sent) == 1 and "1 not sent: over the hourly cap" in hub.svc.health_row()["why"]


def squawk(hub, n=0):
    hub.cad.alarms.on_aircraft({"hex": f"a{n:05x}", "code": "7700", "at": hub.clock.t + n, "callsign": "N1EX",
                                "meaning": "general emergency"}, push=False)


@pytest.mark.parametrize("off", [{"off": True}, {"dispatch": {"on": False}}])
def test_the_kill_switch_stops_it_and_says_so(hub, off):
    hub.policy = off
    hub.phone()
    hub.call()
    hub.tick()
    assert hub.sns.sent == [] and "1 not sent: switched off" in hub.svc.health_row()["why"]


def test_a_call_missed_in_an_outage_is_shown_but_not_one_before_any_phone(hub):
    hub.call(address="10 Example St")
    hub.clock.t += sources.TTL["dispatch"] + 1
    hub.phone()
    hub.tick()
    assert "not sent" not in hub.svc.health_row()["why"]
    hub.call()
    hub.tick(sources.TTL["dispatch"] + 1)          # the watcher was not looking
    assert hub.sns.sent == [] and "1 not sent: too old when seen" in hub.svc.health_row()["why"]
    assert "1 not sent" in hub.make().health_row()["why"]          # it is on disk


def held_hub(hub):
    held = []
    hub.svc._submit = held.append
    return held


def test_the_most_urgent_is_picked_at_each_free_slot_and_emergencies_have_their_own(hub, monkeypatch):
    monkeypatch.setattr(service, "POOL", 1)
    monkeypatch.setattr(service, "RESERVED", 1)
    for d in ("d1", "d2", "d3"):
        hub.phone(d)
    held = held_hub(hub)
    hub.call()
    hub.call(address="14 Example St")
    hub.tick()
    assert len(held) == 1                           # calls take the general slot only
    mayday(hub)
    hub.tick()
    assert len(held) == 2                           # the mayday has the reserved one at once
    held.pop(0)()                                   # a slot comes free: the next pick is the mayday again
    assert [p["sizeup"]["kind"] for _, p, _ in hub.sns.sent] == ["dispatch"]
    held.pop(0)()
    assert hub.sns.sent[-1][1]["sizeup"]["kind"] == "emergency"
    while held:
        held.pop(0)()
    kinds = [p["sizeup"]["kind"] for _, p, _ in hub.sns.sent]
    assert kinds == ["dispatch", "emergency", "emergency", "emergency"] + ["dispatch"] * 5


@pytest.mark.parametrize("stop", ["draining", "lease"])
def test_nothing_new_is_published_once_draining_or_without_the_lease(hub, stop):
    hub.phone()
    held = held_hub(hub)
    hub.call()
    hub.tick()
    if stop == "draining":
        hub.svc.draining = lambda: True
    else:
        hub.leader = False
    held.pop()()
    assert hub.sns.sent == []
    hub.leader = True
    hub.make().tick()
    assert len(hub.sns.sent) == 1


def test_shutdown_does_not_wait_for_a_slow_publish(hub):
    hub.phone()
    held_hub(hub)
    hub.call()
    hub.tick()
    t0 = time.monotonic()
    hub.svc.close(0.2)
    assert time.monotonic() - t0 < 1


@pytest.mark.parametrize("change", ["choice", "kind", "denied", "gone", "revoked"])
def test_everything_is_asked_again_at_send(hub, change):
    hub.phone()
    held = held_hub(hub)
    hub.call()
    hub.tick()
    if change == "choice":
        hub.svc.set_choices("pat@example.org", {**service.DEFAULT_CHOICES, "dispatch": "off"})
    elif change == "kind":
        hub.policy = {"dispatch": {"on": False}}
    elif change == "denied":
        hub.svc.store.run("UPDATE push_phones SET notifications = 'denied'")
    elif change == "gone":
        hub.people["pat@example.org"]["active"] = False
    else:
        hub.signin.revoked.add("d1")
    held.pop()()
    assert hub.sns.sent == []


def test_denied_notifications_get_no_row(hub):
    hub.phone()
    hub.svc.store.run("UPDATE push_phones SET notifications = 'denied'")
    hub.call()
    hub.tick()
    assert hub.rows() == []


def intel(hub, **cols):
    from types import SimpleNamespace
    from sizeup.intel.events import SqlEvents
    SqlEvents(hub.cad.store)
    hub.cad.intel = SimpleNamespace(pack=lambda name: None)
    t = hub.clock.t
    row = dict(domain="police", pack="pd", category="shots", subject="s", first_at=t, last_at=t, until=t + 600, updated_at=t,
               status="open", precision="street", label_full="Example Ave", town="Sample Village", pushed_at=t,
               push_count=1, suppressed="")
    row.update(cols)
    raw(hub, f"INSERT INTO intel_events ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))


def test_radio_is_for_the_allowed_role_only(hub):
    hub.phone("d1")
    hub.phone("d2", "lee@example.org")
    for email in hub.people:
        hub.svc.set_choices(email, {**service.DEFAULT_CHOICES, "radio": "ordinary"})
    intel(hub)
    hub.tick()
    assert [e[-2:] for e, _, _ in hub.sns.sent] == ["d2"] and [r["device_id"] for r in hub.rows()] == ["d2"]


def test_a_radio_role_lost_before_the_send(hub):
    hub.phone("d2", "lee@example.org")
    hub.svc.set_choices("lee@example.org", {**service.DEFAULT_CHOICES, "radio": "ordinary"})
    held = held_hub(hub)
    intel(hub)
    hub.tick()
    hub.people["lee@example.org"]["may"] = "viewer"
    held.pop()()
    assert hub.sns.sent == []


def test_a_radio_prealert_ntfy_could_not_queue_still_reaches_phones_and_sounds_again_on_a_repush(hub):
    hub.phone("d2", "lee@example.org")
    hub.svc.set_choices("lee@example.org", {**service.DEFAULT_CHOICES, "radio": "ordinary"})
    intel(hub, pushed_at=None, push_count=0, suppressed="unsent")
    intel(hub, pushed_at=None, push_count=0, suppressed="late", subject="t")
    hub.tick()
    assert len(hub.sns.sent) == 1
    raw(hub, "UPDATE intel_events SET pushed_at = ?, push_count = 2 WHERE id = 1", (hub.clock.t,))
    hub.tick()
    assert sounds(hub) == [True, True]


def airport(hub, **kw):
    from sizeup.cad.airport_alerts import AirportAlert
    a = AirportAlert(source=kw.pop("source", "atc"), kind="abnormal", subject=kw.pop("subject", "acft:N1EX"),
                     title=kw.pop("title", "HPN ATC: go-around · flaps · N1EX (C172)"), confidence=kw.pop("confidence", 0.75), **kw)
    return hub.cad.airport_alerts.raise_alert(a)[0]


def said(hub, n, text, **kw):
    return {"id": f"tx{n}", "at": hub.clock.t, "channel": "HPN Tower", "text": text, "hits": ["x"], "context": False, **kw}


def plane(**kw):
    return {"callsign": "N1EX", "hex": "a00001", "type": "C172", "dist": 3.1, "alt": 1500, "phase": "arriving", "rwy": "16",
            "match": 1.0, **kw}


def add(hub, r, **kw):
    from sizeup.cad.airport_alerts import AirportAlert
    hub.cad.airport_alerts.add_to(r["id"], AirportAlert(source="atc", kind="abnormal", subject="acft:N1EX", title="",
                                                        confidence=0.75, rank=0, **kw))


def watch(hub):
    """The fire radio, as the hub hears it: 60 Control's alert levels."""
    n = iter(range(1000))
    w = hub.cad.airport_watch
    w.alerts.cad.sources.poke = lambda why: None
    return lambda text: w.heard_radio({"id": f"r{next(n)}", "channel": "Example Fire", "talkgroup": 301, "start": hub.clock.t,
                                       "text": text})


def alert_of(hub, i=-1):
    return tuple(hub.sns.sent[i][1]["aps"]["alert"][k] for k in ("title", "body"))


DECLARED = "60 Control, car 9901, declaring an alert level 1 for a Citation with flap issues, 5 mile final runway 16"


def test_an_airport_alert_needs_no_ntfy_and_says_what_was_heard(hub):
    hub.phone()
    assert hub.cad.airport_alerts.notifier is None
    airport(hub, snippets=[said(hub, 1, "N1EX going around"), said(hub, 2, "We have a flap failure, we need a minute")],
            aircraft=[plane()], location={"placed": False, "basis": "off the end of runway 16"})
    airport(hub, subject="other", push=False)          # one not to be told (the county's own feed)
    hub.tick()
    assert [alert_of(hub, i) for i in range(len(hub.sns.sent))] == [
        ("Airport pre-alert", "go-around · flaps · “We have a flap failure, we need a minute” · N1EX (C172) · 3.1 NM from HPN · "
                              "1,500 ft · arriving 16 · location: off the end of runway 16 · not dispatched")]


def test_an_alert_level_from_the_radio_to_its_cancel(hub):
    hub.phone()
    radio = watch(hub)
    radio(DECLARED)
    hub.tick()
    assert alert_of(hub) == ("Airport alert level 1 (local standby)",
                             f"Citation · flaps · 5 mi final RWY 16 · “{DECLARED}” · not dispatched")
    radio("60 Control received, alert level 1, HPN airport, Citation, runway 16")
    hub.tick(service.WORDS_AFTER_LOUD_S)
    assert len(hub.sns.sent) == 1                        # read back: nothing new in it
    radio("60 Control to all units, alert level 1, HPN airport, Citation, 40 souls on board")
    hub.tick()
    title, body = alert_of(hub)
    assert title == "Airport alert level 1 (local standby)" and "40 souls on board” · “60 Control received" in body
    assert body.endswith("…” · not dispatched") and len(body) <= sources.BODY_MAX
    hub.tick(30)
    radio("Car 9901 to 60 Control, the aircraft landed without incident, alert level 1 canceled")
    hub.tick()
    at = datetime.fromtimestamp(hub.clock.t, TZ).strftime("%H:%M")
    assert alert_of(hub) == ("Ended: Airport alert level 1 (local standby)",
                             f"Aircraft landed {at} · Citation · flaps · 5 mi final RWY 16 · “Car 9901 to 60 Control, the aircraft "
                             "landed without incident, alert level 1 canceled”")
    assert sounds(hub) == [True, False, False]
    for s in (30, 4000):
        hub.tick(s)
    assert len(hub.sns.sent) == 3


def test_a_new_problem_said_in_a_repeat_of_the_level_is_sent(hub):
    hub.phone()
    radio = watch(hub)
    radio("60 Control, car 9901, declaring an alert level 1 for a Citation with flap issues")
    hub.tick()
    for text, new in (("alert level 1, Citation with flap issues, now reporting smoke in the cockpit", True),
                      ("alert level 1, Citation with flap issues and smoke in the cockpit", False),
                      ("alert level 1, HPN airport, Citation with flap problems, smoke, now a sick passenger", True)):
        n = len(hub.sns.sent)
        radio(text)
        hub.tick(service.WORDS_AFTER_LOUD_S)
        assert len(hub.sns.sent) == n + new, text
        assert not new or text[:40] in alert_of(hub)[1]
    assert sounds(hub) == [True, False, False]


def test_a_call_that_comes_and_goes_is_not_sent_each_time(hub):
    hub.phone()
    airport(hub, snippets=[said(hub, 1, "We have a flap failure")])
    hub.tick()
    hub.call(type="AIRPORT")
    hub.tick(service.WORDS_AFTER_LOUD_S)
    n = len(hub.sns.sent)
    for k in range(120):
        raw(hub, f"UPDATE incidents SET status = '{'queued' if k % 5 else 'active'}'")
        hub.tick(1)
    assert len([1 for _, p, _ in hub.sns.sent[n:] if p["sizeup"]["kind"] == "aircraft"]) <= 2


def test_an_alert_level_2_still_says_nobody_is_sent_until_somebody_is(hub):
    hub.phone()
    watch(hub)(DECLARED.replace("level 1", "level 2"))
    hub.tick()
    mine = [i for i, (_, p, _) in enumerate(hub.sns.sent) if p["sizeup"]["kind"] == "aircraft"]
    title, body = alert_of(hub, mine[0])
    assert title == "Airport alert level 2 (full emergency)" and body.endswith("not dispatched")
    raw(hub, "UPDATE incidents SET status = 'active'")
    hub.tick(service.WORDS_AFTER_LOUD_S)
    last = [p for _, p, _ in hub.sns.sent if p["sizeup"]["kind"] == "aircraft"][-1]
    assert "not dispatched" not in last["aps"]["alert"]["body"] and "sound" not in last["aps"]


def test_an_airport_alerts_movement_and_chatter_send_nothing_and_its_news_not_often(hub):
    hub.phone()
    r = airport(hub, snippets=[said(hub, 1, "We have a flap failure")], aircraft=[plane()])
    hub.tick()
    for n in range(40):                                  # ten minutes of positions and of ordinary talk
        hub.cad.airport_alerts.update_id(r["id"], aircraft=[plane(dist=n / 10, alt=1000 + n, phase="near")])
        add(hub, r, snippets=[said(hub, 100 + n, f"turn left heading {n}", hits=[], context=True)])
        hub.tick(15)
    assert len(hub.sns.sent) == 1
    add(hub, r, snippets=[said(hub, 200, "Our left engine is out too")])
    hub.tick()
    assert "Our left engine is out too" in alert_of(hub)[1] and "3.9 NM" in alert_of(hub)[1]
    for n in range(60):                                  # a minute of news every second: one more
        add(hub, r, snippets=[said(hub, 300 + n, f"smoke in the cabin {n}")])
        hub.tick()
    assert len(hub.sns.sent) == 3 and "smoke in the cabin 59" in alert_of(hub)[1]
    for n in range(180):
        add(hub, r, snippets=[said(hub, 400 + n, f"fuel remaining {n}")])
        hub.tick(20)
    assert len(hub.sns.sent) == 1 + service.MAX_WORDS and sounds(hub).count(True) == 1
    # words are used up: another level and a call being run still go
    for level, title in ((2, "Airport alert level 2 (full emergency)"), (1, "Airport alert level 1 (local standby)")):
        hub.cad.airport_alerts.update_id(r["id"], data={"alert_level": {"level": level}})
        hub.tick()
        assert alert_of(hub)[0] == title and "not dispatched" in alert_of(hub)[1]
    hub.call(type="AIRPORT")                             # (not linked to it: somebody is sent all the same)
    raw(hub, "UPDATE incidents SET status = 'active'")
    hub.tick(service.WORDS_EVERY_S)
    last = [p for _, p, _ in hub.sns.sent if p["sizeup"]["kind"] == "aircraft"][-1]
    assert "not dispatched" not in last["aps"]["alert"]["body"] and "sound" not in last["aps"]
    hub.cad.airport_alerts.end_id(r["id"], "ADS-B: landed at HPN")
    hub.tick()
    assert alert_of(hub)[1].startswith("Aircraft landed ") and sounds(hub).count(True) == 2      # (the call's own)


@pytest.mark.parametrize("over", [False, True])
def test_an_airport_alert_from_before_this_release_is_not_sent_again_at_the_restart(hub, over):
    hub.phone()
    r = airport(hub, snippets=[said(hub, 1, "We have a flap failure")], aircraft=[plane()])
    squawk(hub)
    hub.tick()
    if over:
        hub.cad.airport_alerts.end_id(r["id"], "ADS-B: landed at HPN")
        hub.cad.alarms.aircraft_cleared({"hex": "a00000"}, 1, "no longer reported", push=False)
        hub.tick(service.QUIET_AFTER_LOUD_S)
    n = len(hub.sns.sent)
    assert n == (4 if over else 2)
    # as the release before left its database: its own words, and no such columns
    hub.svc.store.run("UPDATE push_alerts SET title = 'Airport pre-alert', body = 'HPN · not dispatched'")
    for c in ("matter", "matter_at", "words"):
        hub.svc.store.run(f"ALTER TABLE push_alerts DROP COLUMN {c}")
    hub.svc.store.close()
    hub.svc = hub.make()
    for _ in range(3):
        hub.tick(service.WORDS_AFTER_LOUD_S)
    assert len(hub.sns.sent) == n
    if not over:                                         # and from then on as any other
        add(hub, r, snippets=[said(hub, 2, "Our left engine is out too")])
        hub.tick(service.WORDS_EVERY_S)
        hub.cad.airport_alerts.end_id(r["id"], "ADS-B: left the area (41 NM out)")
        hub.tick(service.QUIET_AFTER_LOUD_S)
        assert "Our left engine is out too" in alert_of(hub, -2)[1]
        assert alert_of(hub)[1].startswith("Left the area ") and sounds(hub) == [True, True, False, False]


def test_an_airport_alert_ended_during_the_restart_is_told_once(hub):
    hub.phone()
    r = airport(hub, snippets=[said(hub, 1, "We have a flap failure")])
    hub.tick()
    hub.svc.store.run("UPDATE push_alerts SET title = 'Airport pre-alert', body = 'HPN · not dispatched', matter = ''")
    hub.cad.airport_alerts.end_id(r["id"], "ADS-B: landed at HPN")
    hub.svc.store.close()
    hub.svc = hub.make()
    for _ in range(3):
        hub.tick(5)
    assert len(hub.sns.sent) == 2 and alert_of(hub)[1].startswith("Aircraft landed ")


@pytest.mark.parametrize("status,note,heard,says", [
    ("ended", "60 Control: alert level 1 canceled, the aircraft is on the ground safely", "", "Aircraft landed"),
    ("ended", "60 Control: cancel the alert, the aircraft has not landed", "", "Alert canceled"),
    ("ended", "60 Control: cancel the alert", "cancel the alert, the plane landed without incident", "Aircraft landed"),
    ("ended", "60 Control: cancel the alert", "Example Hose is on scene, the plane landed safely", "Alert canceled"),
    ("ended", "ADS-B: left the area (41 NM out)", "", "Left the area"),
    ("ended", "ADS-B: squawk ended (now 1200)", "", "Emergency cleared"),
    ("ended", "ADS-B: no longer reported", "", "Signal lost"),
    ("ended", "re-heard: no alert level in it", "", "Not an alert"),
    ("ended", "Jordan Sample said so", "", "Ended"),
    ("dismissed", "Jordan Sample: a sales flight", "", "Dismissed"),
    ("dismissed", "ADS-B: landed, says Jordan", "", "Dismissed"),
    ("expired", "", "", "Expired"),
    ("accepted", "", "", "Now a call")])
def test_how_an_airport_alert_ended_in_fixed_words(status, note, heard, says):
    at = datetime(2026, 1, 2, 17, 22, tzinfo=TZ).timestamp()
    r = {"status": status, "note": note, "outcome_at": at, "title": "", "data": {"snippets": [{"text": heard}] if heard else []}}
    assert sources.how_ended(r) == f"{says} 17:22"


OURS = ["Citation", "C68A", "N1EX"]


@pytest.mark.parametrize("text", [
    "the aircraft landed without incident, alert level 1 canceled", "alert canceled, the Citation landed safely",
    "cancel the alert the plane is safely on the ground", "alert canceled, it's down safely",
    "they have now landed safely, cancel the alert", "the aircraft has landed without incident at HPN alert canceled",
    "alert is no longer needed, N1EX is down safely", "alert level one canceled, the aircraft landed",
    "alert canceled, aircraft is on the ground", "alert canceled, N1EX has landed", "the plane's on the ground, cancel the alert"])
def test_the_alerts_own_aircraft_down_at_the_airport_is_a_landing(text):
    assert airport_watch.landed(text, OURS)


@pytest.mark.parametrize("text", [
    "the aircraft has not landed", "the aircraft hasn't landed yet", "the aircraft will be landing in five minutes",
    "the aircraft is about to land", "it will have landed by then", "cancel once the aircraft is on the ground",
    "not down safely yet", "the other aircraft landed without incident", "another plane landed safely, ours diverted",
    "the traffic ahead has landed", "the King Air landed safely", "N2EX landed without incident",
    "units on the ground are clearing", "Example Air 1234 landed without incident", "helicopter has landed at the hospital",
    "crew is on the ground safe, plane went into the trees", "car 9901 is on the ground", "the engine is on the ground",
    "fuel is on the ground", "the last plane landed", "the next aircraft landed", "the earlier plane landed",
    "one of the two aircraft landed", "has the aircraft landed?", "has the aircraft landed", "car 9901 has the aircraft landed",
    "is the aircraft on the ground", "the aircraft landed?", "confirm the aircraft landed",
    "unable to confirm the aircraft landed", "unknown whether the aircraft landed",
    "waiting for confirmation the plane landed", "advise the minute the aircraft landed", "negative, aircraft on the ground",
    "the aircraft crash landed", "the aircraft landed short of the runway", "the aircraft landed hard, gear collapsed",
    "the plane landed gear up", "the aircraft landed in the reservoir", "the aircraft landed on 684",
    "the aircraft has not landed safely", "it will have landed safely by then", "once the aircraft is on the ground safely",
    "another plane landed safely, ours diverted", "the King Air landed without incident", "the last plane landed safely",
    "the helicopter landed safely at the hospital", "Example Air 1234 landed safely", "has the aircraft landed safely",
    "waiting for confirmation the plane landed safely", "negative, aircraft down safely",
    "the aircraft landed safely in the reservoir",
    pytest.param("the aircraft landed without incident on 684", marks=pytest.mark.xfail(     # (with a cancel before it)
        reason="airport_watch.landed (#1471)", strict=False)),
    "the plane is on the ground safely and on fire",
    "the earlier plane landed safely", "one of the two aircraft landed without incident", "the aircraft landed safely?",
    "the aircraft landed without incident short of the runway", "the plane landed safely gear up",
    "N2EX is on the ground", "will advise when the aircraft is on the ground",
    "the aircraft landed at another field", "the plane is on the ground and on fire", "the plane landed, it is on fire"])
def test_any_doubt_is_no_landing(text):
    for said in (text, f"alert canceled, {text}", f"alert canceled {text}"):
        assert not airport_watch.landed(said, OURS), said


@pytest.mark.parametrize("after", ["", ", the aircraft landed"])
@pytest.mark.parametrize("text", ["alert canceled by mistake", "the airport alert was canceled in error"])
def test_a_cancel_taken_back_ends_nothing(text, after):
    assert not airport_watch.canceled(text + after, OURS) and not airport_watch.landed(text + after, OURS)


def test_a_dismissed_airport_alert_names_nobody_and_no_reason(hub):
    hub.phone()
    r = airport(hub, snippets=[said(hub, 1, "We have a flap failure")], aircraft=[plane()])
    hub.tick()
    hub.cad.airport_alerts.dismiss(r["id"], {"operator": "Jordan Sample", "reason": "a sales flight"})
    hub.tick(service.QUIET_AFTER_LOUD_S)
    title, body = alert_of(hub)
    assert title == "Ended: Airport pre-alert" and re.fullmatch(r"Dismissed \d\d:\d\d · go-around · flaps · N1EX \(C172\)", body)
    assert "Jordan" not in json.dumps(hub.sns.sent) and "sales" not in json.dumps(hub.sns.sent)


def test_words_do_not_take_the_place_of_a_sound_but_a_level_and_the_end_do(hub):
    hub.phone()
    radio = watch(hub)
    radio(DECLARED)
    hub.tick()
    radio("60 Control to all units, alert level 1, HPN airport, Citation, 40 souls on board")
    for _ in range(9):
        hub.tick(30)
    assert len(hub.sns.sent) == 1
    hub.tick(30)
    assert len(hub.sns.sent) == 2 and "40 souls" in alert_of(hub)[1]
    radio("Car 9901, upgrade to an alert level 2 for the aircraft at the airport")
    hub.tick()
    mine = [p for _, p, _ in hub.sns.sent if p["sizeup"]["kind"] == "aircraft"]
    assert len(mine) == 3 and "sound" in mine[-1]["aps"] and "level 2" in mine[-1]["aps"]["alert"]["title"]
    radio("Car 9901, downgrade to an alert level 1 for the aircraft at the airport")
    hub.tick(service.QUIET_AFTER_LOUD_S)
    assert alert_of(hub)[0] == "Airport alert level 1 (local standby)"
    radio("alert level 1 canceled at the airport, the aircraft landed safely")
    hub.tick()
    assert alert_of(hub)[0].startswith("Ended: ") and alert_of(hub)[1].startswith("Aircraft landed ")


def test_a_level_heard_wrong_is_not_quoted_against_the_corrected_one(hub):
    hub.phone()
    w = hub.cad.airport_watch
    hub.cad.sources.poke = lambda why: None
    t = {"id": "r1", "channel": "Example Fire", "talkgroup": 301, "start": hub.clock.t}
    w.heard_radio({**t, "text": "Car 9901, declaring an alert level 3 for a Citation, runway 16"})
    hub.tick()
    assert alert_of(hub, 0)[0].startswith("Airport alert level 3") or alert_of(hub)[0].startswith("Airport alert level 3")
    w.heard_radio({**t, "text": "Car 9901, declaring an alert level 1 for a Citation, runway 16"})
    hub.tick(service.QUIET_AFTER_LOUD_S)
    title, body = [tuple(p["aps"]["alert"].values()) for _, p, _ in hub.sns.sent if p["sizeup"]["kind"] == "aircraft"][-1]
    assert title.startswith("Airport alert level 1") and "level 3" not in body and body.startswith("Citation · RWY 16")


@pytest.mark.parametrize("title,level,shown", [
    ("HPN ATC: go-around · flaps · N2EX (BE20)", None, "N2EX"), ("HPN ATC: go-around · flaps", None, None),
    ("HPN Alert 1 · standby · King Air", {"level": 1, "type": "King Air"}, "N2EX"),
    ("HPN Alert 1 · standby · Falcon", {"level": 1, "type": "Falcon"}, None)])
def test_only_the_aircraft_the_title_is_about(hub, title, level, shown):
    hub.phone()
    r = airport(hub, title=title, aircraft=[plane(), plane(callsign="N2EX", hex="a00002", type="BE20", dist=9.9)])
    if level:
        hub.cad.airport_alerts.update_id(r["id"], data={"alert_level": level})
    hub.tick()
    body = alert_of(hub)[1]
    assert "N1EX" not in body and "3.1 NM" not in body
    assert ("N2EX (BE20) · 9.9 NM" in body) if shown else "NM" not in body


BAD = {"no snippet": '{"snippets": [null]}', "a word": '{"snippets": ["x"]}', "snippets": '{"snippets": {"a": 1}}',
       "aircraft": '{"aircraft": [null]}', "match": '{"aircraft": [{"callsign": "N1EX", "hex": "a", "match": "x"}]}',
       "location": '{"location": "x"}', "basis": '{"location": {"basis": 5}}', "level": '{"alert_level": {"level": "x"}}',
       "a number": '{"alert_level": 2}', "json": '{"snippets": [', "a list": "[1]"}


@pytest.mark.parametrize("data", BAD.values(), ids=BAD)
def test_a_bad_airport_alert_is_still_told_and_costs_no_other(hub, data):
    hub.phone()
    bad = airport(hub)
    raw(hub, "UPDATE airport_alerts SET data = ? WHERE id = ?", (data, bad["id"]))
    airport(hub, subject="other", title="HPN ATC: go-around · gear · N3EX")
    mayday(hub)
    hub.tick()
    got = {p["sizeup"]["id"]: p["aps"]["alert"] for _, p, _ in hub.sns.sent}
    assert got[f"aircraft:{bad['id']}"] == {"title": "Airport pre-alert", "body": "HPN · not dispatched"}
    assert len(got) == 3 and any("gear" in x["body"] for x in got.values()) and any("MAYDAY" in x["title"] for x in got.values())
    row = hub.svc.health_row()
    assert row["state"] == "error" and f"airport {bad['id']}:" in row["why"]
    hub.tick()
    assert len(hub.sns.sent) == 3 and sum("not read" in x for x in hub.logs) == 1
    hub.cad.airport_alerts.store.db.execute("UPDATE airport_alerts SET status = 'ended', outcome_at = ? WHERE id = ?",
                                            (hub.clock.t, bad["id"]))
    hub.tick(service.QUIET_AFTER_LOUD_S)
    assert alert_of(hub)[0] == "Ended: Airport pre-alert"


@pytest.mark.parametrize("column", ["keywords", "spans", "named", "at", "updated_at", "late", "ack_at", "drill", "end"])
@pytest.mark.parametrize("words", [True, False], ids=("mayday", "button"))
def test_an_unreadable_mayday_or_button_still_sounds(hub, column, words):
    hub.phone()
    (mayday if words else button)(hub)
    raw(hub, f"UPDATE alarms SET {column} = 'zz'")
    hub.tick()
    (_, p, _), = hub.sns.sent
    title = p["aps"]["alert"]["title"]
    assert "sound" in p["aps"] and p["aps"]["interruption-level"] == "critical"
    if column in ("keywords", "late") or column == "at" and words:
        assert (title, p["aps"]["alert"]["body"]) == ("Radio emergency", "See the app")
    else:
        assert title == ("MAYDAY · Emergency button" if words else "Emergency button")
    if column not in ("spans", "named", "end") and (words or column != "at"):       # (these its words don't need)
        assert "not read: alarm" in hub.svc.health_row()["why"]
    hub.tick(service.QUIET_AFTER_LOUD_S)
    hub.tick()
    assert len(hub.sns.sent) == 1 and sum("push decision" in x or "not read" in x for x in hub.logs) <= 2
    raw(hub, "UPDATE alarms SET clear_at = ?", (hub.clock.t,))
    hub.tick()
    assert titles(hub)[1:] == [f"All clear: {title}"] and sounds(hub) == [True, False]


@pytest.mark.parametrize("column", ["created_at", "level", "clear_at"])
def test_a_mayday_without_a_readable_time_or_state_is_in_health(hub, column):
    hub.phone()
    mayday(hub)
    raw(hub, f"UPDATE alarms SET {column} = 'zz'")
    mayday(hub, id="t2", start=hub.clock.t + 400, end=hub.clock.t + 403, radio_id="2")
    hub.tick()
    assert sounds(hub) == [True] and "not read: alarm" in hub.svc.health_row()["why"]


def test_an_unreadable_one_known_to_be_somebody_elses_stays_quiet(hub, monkeypatch):
    hub.phone()
    decides(hub, monkeypatch, lambda alarm: False)
    button(hub)
    raw(hub, "UPDATE alarms SET updated_at = 'zz', late = 'zz'")
    hub.tick()
    assert hub.sns.sent == [] and "not read: alarm" in hub.svc.health_row()["why"]


def test_an_unreadable_notice_stays_one(hub):
    hub.phone()
    mayday(hub)
    raw(hub, "UPDATE alarms SET keywords = 'zz', level = 'notice'")
    hub.tick()
    assert hub.sns.sent == []


def test_the_landing_rule_is_given_the_aircrafts_callsign(hub, monkeypatch):
    seen = []
    monkeypatch.setattr(sources.airport_watch, "landed", lambda text, ours=(): seen.append(list(ours)) or False)
    r = airport(hub)
    raw(hub, "UPDATE airport_alerts SET status = 'ended', note = '60 Control: canceled', outcome_at = ?, data = ? WHERE id = ?",
        (hub.clock.t, json.dumps({"aircraft": [{"callsign": "N1EX", "spoken": "one echo xray", "type": "C68A"}],
                                  "snippets": [{"text": "N1EX is down safely", "hits": ["x"]}]}), r["id"]))
    sources.airport(hub.cad, hub.clock.t, 0)
    assert seen and {"N1EX", "one echo xray", "C68A"} <= set(seen[0])


@pytest.mark.parametrize("data", ['{"alert_level": {"level": 2}, "aircraft": [null]}', "{"])
def test_a_level_that_can_be_read_is_said_when_the_rest_cannot(hub, data):
    hub.phone()
    r = airport(hub, title="HPN Alert 2 · Citation")
    raw(hub, "UPDATE airport_alerts SET data = ? WHERE id = ?", (data, r["id"]))
    hub.tick()
    assert alert_of(hub) == ("Airport alert level 2 (full emergency)", "HPN · not dispatched")


def test_a_level_is_told_when_the_departments_list_cannot_be_read(hub, monkeypatch):
    hub.phone()
    watch(hub)(DECLARED)

    def broken(*a, **kw):
        raise KeyError("x")
    monkeypatch.setattr(hub.cad.lists, "name_if_any", broken)
    hub.tick()
    assert alert_of(hub) == ("Airport alert level 1", "HPN · not dispatched") and sounds(hub) == [True]
    assert "not read: airport" in hub.svc.health_row()["why"]


@pytest.mark.parametrize("why", ["not_ours", "over"])
def test_one_that_turns_bad_after_it_was_held_back_is_not_told(hub, monkeypatch, why):
    if why == "not_ours":
        decides(hub, monkeypatch, lambda alarm: False)
    hub.phone()
    button(hub)
    if why == "over":
        raw(hub, "UPDATE alarms SET clear_at = ?", (hub.clock.t,))
    hub.tick()
    assert hub.svc.store.one("SELECT skipped FROM push_alerts")["skipped"] == why
    monkeypatch.undo()
    raw(hub, "UPDATE alarms SET keywords = 'zz'")
    hub.tick()
    hub.tick()
    assert hub.sns.sent == []


def test_a_mayday_seen_while_the_database_is_busy_is_told_once_in_full(hub, monkeypatch):
    hub.phone()
    mayday(hub)
    real, tries = sources._units, []

    def busy(cad, a):
        tries.append(1)
        if len(tries) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(cad, a)
    monkeypatch.setattr(sources, "_units", busy)
    hub.tick()
    assert hub.sns.sent == []
    for _ in range(5):
        hub.tick()
    assert titles(hub) == ["MAYDAY · Emergency button"] and sounds(hub) == [True]


@pytest.mark.parametrize("data", ['{"alert_level": {"level": 1}, "aircraft": [null]}', "{"])
def test_one_that_turns_bad_leaves_the_better_words_but_for_another_level_or_its_end(hub, data):
    hub.phone()
    watch(hub)(DECLARED)
    hub.tick()
    told = alert_of(hub)
    raw(hub, "UPDATE airport_alerts SET data = ?", (data,))
    for s in (1, service.WORDS_AFTER_LOUD_S, service.WORDS_EVERY_S):
        hub.tick(s)
    assert len(hub.sns.sent) == 1 and "not read: airport" in hub.svc.health_row()["why"]
    assert tuple(hub.svc.store.one("SELECT title, body FROM push_alerts WHERE kind = 'aircraft'").values()) == told
    raw(hub, "UPDATE airport_alerts SET data = ?", ('{"alert_level": {"level": 3}, "aircraft": [null]}',))
    hub.tick()
    assert alert_of(hub)[0].startswith("Airport alert level 3") and len(hub.sns.sent) == 2
    raw(hub, "UPDATE airport_alerts SET status = 'ended', outcome_at = ?", (hub.clock.t,))
    hub.tick(service.QUIET_AFTER_LOUD_S)
    assert alert_of(hub)[0].startswith("Ended: Airport alert level 3")


def test_a_mayday_that_turns_bad_leaves_the_better_words_but_for_acknowledged_and_the_all_clear(hub):
    hub.phone()
    mayday(hub)
    hub.tick()
    raw(hub, "UPDATE alarms SET keywords = 'zz', updated_at = updated_at + 1")
    hub.tick(service.QUIET_AFTER_LOUD_S)
    hub.tick()
    assert len(hub.sns.sent) == 1
    raw(hub, "UPDATE alarms SET ack_at = ?", (hub.clock.t,))
    hub.tick()
    raw(hub, "UPDATE alarms SET clear_at = ?", (hub.clock.t,))
    hub.tick()
    assert titles(hub) == ["MAYDAY · Emergency button", "Acknowledged: Radio emergency", "All clear: Radio emergency"]


def test_a_bad_row_is_in_health_once_and_hides_nothing_after_it(hub):
    hub.phone()
    r = airport(hub)
    raw(hub, "UPDATE airport_alerts SET data = '{' WHERE id = ?", (r["id"],))
    hub.tick()
    assert f"not read: airport {r['id']}" in hub.svc.health_row()["why"]
    hub.svc._fail("something else")
    for _ in range(5):
        hub.tick()
    assert "something else" in hub.svc.health_row()["why"]
    other = airport(hub, subject="other")
    raw(hub, "UPDATE airport_alerts SET data = '{' WHERE id = ?", (other["id"],))
    hub.tick()
    assert f"not read: airport {other['id']}: " in hub.svc.health_row()["why"]
    assert sum("not read" in x for x in hub.logs) == 2


def test_a_lone_surrogate_heard_costs_nothing(hub):
    hub.phone()
    r = airport(hub)
    raw(hub, "UPDATE airport_alerts SET data = ? WHERE id = ?",
        (r'{"snippets": [{"text": "flap \ud800 failure", "hits": ["x"]}]}', r["id"]))
    hub.tick()
    assert "“flap failure”" in alert_of(hub)[1] and "not read" not in hub.svc.health_row()["why"]


@pytest.mark.parametrize("column", ["ack_at", "created_at"])
def test_a_bad_squawk_never_costs_a_mayday(hub, column):
    hub.phone()
    squawk(hub)
    raw(hub, "UPDATE alarms SET ack_at = ?, ack_by = 'ADS-B: no longer reported'", (hub.clock.t,))
    raw(hub, f"UPDATE alarms SET {column} = 'zz'")
    mayday(hub)
    hub.tick()
    assert [t for t in titles(hub) if "MAYDAY" in t] and "not read" in hub.svc.health_row()["why"]
    if column == "ack_at":                               # and is told in fewer words itself
        told = [a for a in sources.alarms(hub.cad, hub.clock.t, 0) if a.kind == "aircraft"]
        assert [(a.title, a.body) for a in told] == [("Aircraft emergency: no longer heard", "General emergency")]


@pytest.mark.parametrize("text", ["we have smoke in the cabin and " * 12, "é日本🔥 " * 60, "🔥" * 400, 'say "again" \\ \n\t ' * 40,
                                  "\x00\u202e broken " * 30], ids=("words", "accents", "one word", "escapes", "broken"))
def test_a_long_airport_alert_fits(hub, text):
    from sizeup.push import payload
    hub.phone()
    airport(hub, title="HPN ATC: " + text, snippets=[said(hub, n, text) for n in range(3)],
            aircraft=[plane(callsign="N1EX" * 20, type=text[:80])], location={"lat": 41.0, "lon": -73.7, "basis": text})
    hub.tick()
    title, body = alert_of(hub)
    assert len(title) <= sources.TITLE_MAX and len(body) <= sources.BODY_MAX and "not dispatched" in body and "“" in body
    assert len(json.dumps(hub.sns.sent[0][1], ensure_ascii=False).encode()) <= payload.APNS_MAX / 2


def test_the_countys_event_type_is_not_told_as_heard(hub):
    hub.phone()
    hub.cad.airport_watch.standby("Example CAD", "7", "Example CAD: AIRPORT ALERT 1", hub.clock.t, push=False)
    hub.tick()
    assert hub.sns.sent == []
    watch(hub)(DECLARED)
    hub.tick()
    assert DECLARED in alert_of(hub)[1] and "Example CAD" not in alert_of(hub)[1]


def test_a_squawk_says_what_ntfy_says_and_how_it_ended(hub):
    hub.phone()
    ev = {"hex": "a00000", "code": "7700", "at": hub.clock.t, "callsign": "N1EX", "type": "C172", "alt": 1500,
          "where": "3 NM NE of HPN", "phase": "arriving", "runway": "16", "meaning": "squawk 7700 (emergency)"}
    aid = hub.cad.alarms.on_aircraft(ev, push=False)
    hub.tick()
    hub.cad.alarms.aircraft_cleared(ev, aid, "squawk ended (now 1200)", push=False)
    hub.tick(service.QUIET_AFTER_LOUD_S)
    at = datetime.fromtimestamp(hub.clock.t, TZ).strftime("%H:%M")
    line = "N1EX, C172 · squawk 7700 (emergency) · 1,500 ft · 3 NM NE of HPN · arriving HPN · RWY 16 · via ADS-B. Public ADS-B data, not official."
    assert alert_of(hub, 0) == ("Aircraft emergency near HPN", line)
    assert alert_of(hub)[0] == "Aircraft emergency ended"
    assert alert_of(hub)[1].startswith(f"Emergency cleared {at} · N1EX, C172 · squawk 7700 (emergency)")


def test_an_emergency_acknowledged_first_still_ends_on_the_phone_silently_and_once(hub):
    """#1467: the ending reaches a phone that had the alert, whoever acknowledged it; a restart sends nothing for it."""
    hub.phone()
    ev = {"hex": "a00001", "code": "7700", "callsign": "N1EX", "type": "C172", "alt": 1500, "at": hub.clock.t,
          "meaning": "squawk 7700 (emergency)"}
    aid = hub.cad.alarms.on_aircraft(ev, push=False)
    hub.tick()
    hub.cad.alarms.acknowledge(aid, {"operator": "Lt. Example"})
    hub.tick(service.QUIET_AFTER_LOUD_S)
    n = len(hub.sns.sent)
    hub.cad.alarms.aircraft_cleared(ev, aid, "squawk ended (now 1200)", push=False)
    hub.tick(service.QUIET_AFTER_LOUD_S)
    assert len(hub.sns.sent) == n + 1 and alert_of(hub)[0] == "Aircraft emergency ended"
    assert alert_of(hub)[1].startswith("Emergency cleared ") and "Lt. Example" not in alert_of(hub)[1]
    assert hub.sns.sent[-1][1]["aps"]["interruption-level"] == "passive" and not sounds(hub)[-1]
    hub.svc.store.close()
    hub.svc = hub.make()
    for _ in range(3):
        hub.tick(service.QUIET_AFTER_LOUD_S)
    assert len(hub.sns.sent) == n + 1


def emergency(hub, code="7700", **kw):
    """(the event, its alarm's id): an aircraft's emergency squawk, invented."""
    ev = {"hex": "a00001", "code": code, "callsign": "N1EX", "type": "C172", "alt": 1500, "at": hub.clock.t,
          "meaning": f"squawk {code}", **kw}
    return ev, hub.cad.alarms.on_aircraft(ev, push=False)


def over(hub, ev, aid):
    hub.cad.alarms.aircraft_cleared(ev, aid, "squawk ended (now 1200)", push=False)


def about(hub, aid):
    """What each send about one alarm's alert was: (phone, title, sound?, level, collapse id)."""
    return [(e[-2:], p["aps"]["alert"]["title"], "sound" in p["aps"], p["aps"]["interruption-level"],
             m["AWS.SNS.MOBILE.APNS.COLLAPSE_ID"]) for e, p, m in hub.sns.sent if p["sizeup"]["id"] == f"aircraft:squawk-{aid}"]


ENDED = "Aircraft emergency ended"


def quiet(sends):
    return all(not sound and level == "passive" for _, title, sound, level, _ in sends if title == ENDED)


@pytest.mark.parametrize("critical", ["authorized", "denied"])
@pytest.mark.parametrize("choice", ["ordinary", "off"])
@pytest.mark.parametrize("acked", [False, True])
def test_the_real_ending_of_an_emergency_never_sounds(hub, critical, choice, acked):
    hub.phone("d1", critical=critical)
    hub.svc.set_choices("pat@example.org", {**service.DEFAULT_CHOICES, "aircraft": choice})
    ev, aid = emergency(hub)
    hub.tick()
    if acked:
        hub.cad.alarms.acknowledge(aid, {"operator": "Lt. Example"})
        hub.tick(service.QUIET_AFTER_LOUD_S)
    hub.phone("d3", "lee@example.org", critical=critical)          # it never had the alert
    n = len(hub.sns.sent)
    over(hub, ev, aid)
    for _ in range(3):
        hub.tick(service.QUIET_AFTER_LOUD_S)
    sends = about(hub, aid)[n:]
    assert [s[0] for s in sends] == ([] if choice == "off" else ["d1"]) and quiet(sends)
    # looked at again, raised again by a late read of the same message, or after a restart: nothing more
    assert emergency(hub, at=ev["at"])[1] == aid
    over(hub, ev, aid)
    hub.svc.store.close()
    hub.svc = hub.make()
    for _ in range(3):
        hub.tick(service.WORDS_AFTER_LOUD_S)
    assert len(hub.sns.sent) == n + len(sends)


def test_an_ending_that_had_to_be_sent_again_is_still_silent(hub):
    hub.phone()
    ev, aid = emergency(hub)
    hub.tick()
    over(hub, ev, aid)
    hub.sns.fail = [sns.SnsError("x", "Network"), sns.SnsError("x", "Network")]
    for _ in range(12):
        hub.tick(35)                                        # (past the longest wait between tries)
    ended = [s for s in about(hub, aid) if s[1] == ENDED]
    assert ended and quiet(ended)


@pytest.mark.parametrize("when", ["after the first ended", "both at once", "before the first's end was sent"])
def test_an_ending_never_replaces_or_ends_another_alarm_of_the_same_aircraft(hub, when):
    """A squawk that comes back with a new alarm, and two alarms of one aircraft at once: each is an alert of its own."""
    hub.phone()
    ev, first = emergency(hub)
    hub.tick()
    if when == "after the first ended":
        hub.cad.alarms.acknowledge(first, {"operator": "Lt. Example"})
        over(hub, ev, first)
        hub.tick(service.QUIET_AFTER_LOUD_S)
        hub.clock.t += 3600
        _, second = emergency(hub)
        hub.tick()
    else:
        hub.clock.t += 60
        _, second = emergency(hub, "7600")
        if when == "before the first's end was sent":
            over(hub, ev, first)
        hub.tick()
        over(hub, ev, first)
    for _ in range(4):
        hub.tick(service.WORDS_AFTER_LOUD_S)
    one, two = about(hub, first), about(hub, second)
    assert first != second and one[-1][1] == ENDED and quiet(one)
    assert two and all(title == "Aircraft emergency near HPN" for _, title, *_ in two)
    assert not {s[4] for s in one} & {s[4] for s in two}                        # never the same collapse id
    assert hub.svc.store.one("SELECT ended, into_id FROM push_alerts WHERE id = ?", (f"aircraft:squawk-{second}",)) == \
        {"ended": 0, "into_id": ""}


def test_an_alert_level_declared_later_sounds(hub):
    hub.phone()
    r = airport(hub)
    hub.tick()
    hub.clock.t += 3600
    hub.cad.airport_alerts.update_id(r["id"], data={"alert_level": {"level": 2}})
    hub.cad.airport_alerts.repush(r["id"])
    hub.tick()
    assert titles(hub)[-1] == "Airport alert level 2 (full emergency)" and sounds(hub) == [True, True]


def mayday(hub, **kw):
    t = {"id": kw.pop("id", "t1"), "start": hub.clock.t, "end": hub.clock.t + 3, "source": hub.cad.s.tactical[0],
         "text": "mayday mayday", "emergency": True, "radio_id": "1", "talkgroup": None, **kw}
    hub.cad.alarms.on_traffic(t)


def test_a_mayday_ingested_late_is_sent_and_says_so(hub):
    hub.phone()
    hub.clock.t += 1000
    hub.svc.store.run("UPDATE push_phones SET created = 0")
    mayday(hub, start=hub.clock.t - 955, end=hub.clock.t - 950, late=True, late_fill=True)   # past its 15 min
    hub.tick()
    assert "min late" in titles(hub)[0] and sounds(hub) == [True]


def test_a_notice_that_becomes_an_alarm_long_after_sounds(hub):
    hub.phone()
    mayday(hub)
    raw(hub, "UPDATE alarms SET level = 'notice'")
    hub.tick()
    assert hub.sns.sent == []
    raw(hub, "UPDATE alarms SET level = 'alarm'")
    hub.tick(2 * sources.TTL["emergency"])
    assert sounds(hub) == [True]


def test_no_title_carries_a_word_heard_on_the_radio(hub):
    hub.phone()
    mayday(hub)
    raw(hub, "UPDATE alarms SET keywords = '[\"man down\"]', emergency = 0")
    hub.tick()
    assert titles(hub) == ["Radio emergency"]


def test_a_restored_database_reusing_a_number_still_sounds(hub):
    hub.phone()
    iid = hub.call()
    hub.tick()
    hub.clock.t += 100
    raw(hub, "UPDATE incidents SET created_at = ?, address = '14 Example St' WHERE id = ?", (hub.clock.t, iid))
    hub.tick()
    assert sounds(hub) == [True, True]


def card_of(hub, **kw):
    return hub.call(source="60 Control page", geo_label="12 Example St", status="queued", **kw)


@pytest.mark.parametrize("wait, again", [(rule.RESOUND_S, True), (rule.RESOUND_S - 30, False)])
def test_a_reopen_sounds_again_only_ten_minutes_after_the_last_sound(hub, wait, again):
    hub.phone()
    card = card_of(hub)
    hub.tick()
    hub.cad.store.dismiss(card, operator="x")
    hub.tick(wait)
    hub.cad.store.reopen(card, operator="x")
    hub.tick()
    assert titles(hub)[1] == "Cancelled" and titles(hub)[2] != "Cancelled" and sounds(hub) == [True, False, again]


def test_closing_and_reopening_over_and_over_is_one_sound(hub):
    hub.phone()
    card = card_of(hub)
    hub.tick()
    for _ in range(5):
        hub.cad.store.dismiss(card, operator="x")
        hub.tick(20)
        hub.cad.store.reopen(card, operator="x")
        hub.tick(20)
    assert sounds(hub).count(True) == 1


def test_a_silent_reopen_still_sounds_on_a_phone_never_reached(hub):
    hub.phone()
    card = card_of(hub)
    hub.sns.fail = [sns.SnsError("Throttling", "x")]
    hub.tick()
    hub.cad.store.dismiss(card, operator="x")
    hub.tick()
    assert hub.sns.sent == []
    hub.cad.store.reopen(card, operator="x")
    hub.tick()
    assert sounds(hub) == [True]


def test_a_flapping_call_stops_updating_but_still_ends(hub):
    hub.phone()
    iid = hub.call()
    hub.tick()
    hub.clock.t += service.QUIET_AFTER_LOUD_S
    for n in range(service.MAX_REVS + 5):
        raw(hub, "UPDATE incidents SET address = ? WHERE id = ?", (f"{20 + n} Example St", iid))
        hub.tick()
    assert len(hub.sns.sent) == service.MAX_REVS
    hub.cad.store.close(iid, hub.cad.store.lists.disposition_codes[0], operator="x")
    hub.tick()
    assert titles(hub)[-1] == "Call closed"


def test_a_phone_registered_after_the_call_gets_nothing_of_it(hub):
    hub.phone("d1")
    hub.call()
    hub.tick()
    hub.clock.t += 60
    hub.phone("d2")
    hub.call(address="14 Example St")
    hub.tick()
    assert [e[-2:] for e, _, _ in hub.sns.sent].count("d2") == 1


def test_a_drill_is_never_critical(hub):
    hub.phone()
    mayday(hub)
    raw(hub, "UPDATE alarms SET drill = 1")
    hub.tick()
    assert hub.sns.sent[0][1]["aps"]["interruption-level"] == "active" and titles(hub)[0].startswith("DRILL: ")


def test_a_non_emergency_event_sounds_but_never_critically_until_it_is_one(hub):
    hub.phone()
    iid = hub.call(source="60 Control page", geo_label="12 Example St", emergency=False, status="queued")
    hub.tick()
    raw(hub, "UPDATE incidents SET emergency = 1 WHERE id = ?", (iid,))
    hub.tick()
    assert [p["aps"]["interruption-level"] for _, p, _ in hub.sns.sent] == ["active", "critical"]
    assert sounds(hub) == [True, True]


def test_a_notice_typed_in_and_a_test_prealert_are_not_sent(hub):
    hub.phone()
    hub.call(emergency=False, source="manual", type="NOTIF")
    ring(hub)
    raw(hub, "UPDATE prealerts SET test = 1")
    hub.tick()
    assert hub.sns.sent == []


@pytest.mark.parametrize("how", ["note", "feed time"])
def test_a_feed_event_first_seen_late_is_not_sent_and_is_shown(hub, how):
    hub.phone()
    iid = hub.call(source="CAD feed", source_ref="feed:county:A1", status="queued")
    if how == "note":
        note(hub, iid, "County: first seen 40 min after its dispatch", "feed")
    else:                                         # the note is not written yet: the feed's own time says it
        raw(hub, "INSERT INTO source_reports (source, ref, rank, label, incident_id, first_seen, updated_at, data) "
                 "VALUES ('county', 'A1', 1, 'County', ?, ?, ?, ?)",
            (iid, hub.clock.t, hub.clock.t, json.dumps({"times": {"dispatched": hub.clock.t - 3600}})))
    hub.tick()
    assert hub.sns.sent == [] and "first seen late" in hub.svc.health_row()["why"]


def test_a_new_feed_event_waits_a_moment_for_its_report(hub):
    hub.phone()
    hub.call(source="CAD feed", source_ref="feed:county:A1", status="queued")
    hub.tick()
    assert hub.sns.sent == []
    hub.tick(sources.LINK_WAIT_S)
    assert len(hub.sns.sent) == 1


def test_unregistering_drops_what_was_waiting_and_a_moved_token_leaves_its_old_owner(hub):
    hub.phone("d1")
    held_hub(hub)
    hub.call()
    hub.tick()
    hub.svc.unregister("d1")
    assert hub.rows() == []
    hub.phone("d2")
    hub.sns.create_endpoint = lambda app, token, user="": app.replace(":app/", ":endpoint/") + "/same"
    hub.phone("d2")
    hub.phone("d3")
    assert [r["device_id"] for r in hub.svc.store.q("SELECT device_id FROM push_phones")] == ["d3"]


def test_a_phone_registered_before_the_watcher_looked_gets_nothing_of_an_earlier_call(hub):
    hub.phone("d1")
    hub.call()
    hub.clock.t += 60
    hub.phone("d2")
    hub.tick()
    assert [e[-2:] for e, _, _ in hub.sns.sent] == ["d1"]


def test_calls_that_came_in_during_a_long_gap_are_counted_not_sent(hub):
    hub.phone()
    hub.call(address="10 Example St")
    hub.tick()
    hub.clock.t += 3600
    hub.call()                                    # nobody is looking
    hub.clock.t += sources.LOOK_S + 3600
    again = hub.make()                            # the hub comes back hours later
    again.tick()
    assert len(hub.sns.sent) == 1 and "1 not sent: too old when seen" in again.health_row()["why"]


def test_non_emergency_events_are_quiet_by_one_switch(hub, monkeypatch):
    monkeypatch.setattr(sources, "NON_EMERGENCY_QUIET", False)
    hub.phone()
    hub.call(source="60 Control page", geo_label="12 Example St", emergency=False, status="queued")
    hub.tick()
    assert hub.sns.sent[0][1]["aps"]["interruption-level"] == "critical"


class Ntfy:
    """The hub's ntfy notifier; `at_send`: the app's records of airport pre-alerts when each was sent."""
    enabled = True

    def __init__(self, hub):
        self.hub, self.at_send = hub, []

    def send(self, *a, **kw):
        self.at_send.append(self.hub.cad.store.q("SELECT n FROM airport_due") if self.due else None)
        return True

    due = True


def test_nothing_of_the_apps_can_stop_the_airport_ntfy_alert(hub):
    ntfy = hub.cad.airport_alerts.notifier = Ntfy(hub)
    r = airport(hub)
    assert ntfy.at_send == [[]]                        # sent before the app's record is written
    raw(hub, "DROP TABLE airport_due")
    ntfy.due = False
    r2 = airport(hub, subject="other")                 # the record cannot be written: still sent, nothing raised
    assert hub.cad.airport_alerts.repush(r["id"]) is True
    assert len(ntfy.at_send) == 3 and r2["data"]["pushed"]


def test_a_mayday_heard_after_the_same_radios_button_sounds_again(hub, monkeypatch):
    decides(hub, monkeypatch, lambda alarm: True)
    hub.phone()
    mayday(hub, text="")
    hub.tick()
    mayday(hub, text="mayday mayday")                  # the same transmission's words
    hub.tick(30)
    assert len(hub.rows()) == 1 and titles(hub)[1].startswith("MAYDAY")
    assert [p["aps"].get("interruption-level") for _, p, _ in hub.sns.sent] == ["critical", "critical"]
    assert sounds(hub) == [True, True]


def upgrade(hub, iid):
    hub.cad.store.update_incident(iid, {"emergency": True}, "x")


def level(hub, n=-1):
    aps = hub.sns.sent[n][1]["aps"]
    return aps["interruption-level"], "sound" in aps


def test_a_typed_event_upgraded_long_after_it_was_made_sounds(hub):
    hub.phone()
    iid = hub.call(emergency=False, type="NOTIF")
    hub.tick()
    hub.clock.t += 3600
    upgrade(hub, iid)
    hub.tick()
    assert len(hub.sns.sent) == 1 and level(hub) == ("critical", True)


@pytest.mark.parametrize("seen", [True, False])
def test_a_call_upgraded_hours_after_it_was_made_sounds(hub, seen):
    hub.phone()
    iid = card_of(hub, emergency=False)
    if seen:
        hub.tick()
    hub.clock.t += sources.LOOK_S + 3600
    hub.tick()
    told = len(hub.sns.sent)
    upgrade(hub, iid)
    hub.tick()
    assert len(hub.sns.sent) == told + 1 and level(hub) == ("critical", True)


def test_a_call_skipped_as_switched_off_still_sounds_when_upgraded(hub):
    hub.phone()
    hub.policy = {"dispatch": {"on": False}}
    iid = card_of(hub, emergency=False)
    hub.tick()
    hub.policy = {}
    hub.tick()
    assert hub.sns.sent == []
    hub.clock.t += 3600
    upgrade(hub, iid)
    hub.tick()
    assert len(hub.sns.sent) == 1 and level(hub) == ("critical", True)


@pytest.mark.parametrize("heard", [True, False])
def test_an_emergency_card_merged_into_a_quiet_call_still_sounds_critically(hub, heard):
    hub.phone()
    call = card_of(hub, emergency=False)
    hub.tick()
    card = card_of(hub)
    hub.sns.fail = [sns.SnsError("Throttling", "x")]
    hub.tick()                                        # the emergency card's send has not got through
    if not heard:                                     # nor had the quiet call's
        unheard(hub, f"dispatch:{call}", "failed")
    hub.cad.store.dismiss(card, operator="x", into=call)
    before = len(hub.sns.sent)
    hub.tick(10)
    hub.tick(10)
    assert len(hub.sns.sent) == before + 1 and level(hub) == ("critical", True)
    assert hub.sns.sent[-1][1]["sizeup"]["incident"] == str(call)


@pytest.mark.parametrize("state", ["failed", "expired"])
def test_a_merge_moves_the_card_to_a_phone_the_other_call_never_reached(hub, state):
    hub.phone()
    call = card_of(hub, emergency=False)
    hub.tick()
    card = card_of(hub, emergency=False)
    hub.sns.fail = [sns.SnsError("Throttling", "x")]
    hub.tick()
    unheard(hub, f"dispatch:{call}", state)
    hub.sns.sent.clear()
    hub.cad.store.dismiss(card, operator="x", into=call)
    hub.tick(10)
    hub.tick(10)
    assert sounds(hub) == [True]


LANDING = {"sample village": ["Sample Lndg", "Example St"]}      # (its ending is no street's without the list)


@pytest.mark.parametrize("closed", [True, False])
def test_a_restart_says_nothing_again_before_the_street_list_is_there(tmp_path, closed):
    sent = FakeSns()
    clock = Clock()
    first = Hub(tmp_path, clock=clock, sns=sent)
    first.cad.street_source = lambda: LANDING
    first.phone()
    iid = first.call(address="1 Sample Lndg")
    first.tick()
    if closed:
        first.cad.store.close(iid, first.cad.store.lists.disposition_codes[0], operator="x")
        first.tick(5)                                 # (past the hold after a sound: QUIET_AFTER_LOUD_S)
    before = [p["aps"]["alert"]["body"] for _, p, _ in sent.sent]
    assert len(before) == 1 + closed and all("1 Sample Lndg" in b for b in before)
    first.svc.store.close()
    cad_sources.set_streets({})                       # a new process: the list is not there yet
    again = Hub(tmp_path, clock=clock, sns=sent)
    again.cad.street_source = lambda: LANDING         # (given after the CAD is made, as the app does)
    again.tick(5)
    again.tick(5)
    assert len(sent.sent) == len(before)
    again.svc.store.close()


def test_a_closed_call_is_not_sent_again_for_other_words(hub):
    hub.phone()
    iid = hub.call()
    hub.tick()
    hub.cad.store.close(iid, hub.cad.store.lists.disposition_codes[0], operator="x")
    hub.tick()
    hub.cad.store.update_incident(iid, {"address": "14 Example St"}, operator="x", quiet=True)
    hub.tick()
    hub.tick()
    assert titles(hub)[1:] == ["Call closed"]
    hub.cad.store.reopen(iid, operator="x")           # open again: the phones hear where it is now
    hub.tick()
    assert hub.sns.sent[-1][1]["aps"]["alert"]["body"] == "14 Example St"


def test_a_phone_still_to_be_sent_the_closing_gets_it_once_with_the_newest_words(hub):
    hub.phone()
    iid = hub.call()
    hub.tick()
    hub.sns.fail = [sns.SnsError("Throttling", "x")]
    hub.cad.store.close(iid, hub.cad.store.lists.disposition_codes[0], operator="x")
    hub.tick()                                        # this send fails
    assert len(hub.sns.sent) == 1
    hub.cad.store.update_incident(iid, {"address": "14 Example St"}, operator="x", quiet=True)
    for _ in range(4):
        hub.tick(10)
    assert titles(hub)[1:] == ["Call closed"] and "14 Example St" in hub.sns.sent[-1][1]["aps"]["alert"]["body"]


def test_alerts_go_on_without_a_street_list(hub):
    def broken():
        raise RuntimeError("no list")
    hub.cad.sources.load_streets = broken
    hub.phone()
    hub.call()
    hub.tick()
    assert len(hub.sns.sent) == 1


def unheard(hub, alert, state):
    """As if no send of this alert had reached the phone."""
    hub.svc.store.run("DELETE FROM push_given WHERE call = ?", (alert,))
    hub.svc.store.run("UPDATE push_outbox SET state = ? WHERE alert = ?", (state, alert))


def test_an_ending_never_sounds(hub):
    hub.phone()
    iid = hub.call()
    done = hub.cad.store.lists.disposition_codes[0]
    hub.tick()
    hub.cad.store.close(iid, done, operator="x")
    hub.tick(service.QUIET_AFTER_LOUD_S)
    hub.sns.fail = [sns.SnsError("Throttling", "x")]
    hub.tick(rule.RESOUND_S)
    hub.cad.store.reopen(iid, operator="x")
    hub.tick()                                        # it sounds again, and that send fails
    hub.cad.store.close(iid, done, operator="x")
    hub.tick(60)
    hub.tick(60)
    assert titles(hub)[1:] == ["Call closed", "Call closed"] and sounds(hub) == [True, False, False]
    assert [p["sizeup"]["phase"] for _, p, _ in hub.sns.sent] == ["new", "ended", "ended"]


def test_a_call_that_came_and_closed_during_an_outage_shows_as_not_ok(hub):
    hub.phone()
    hub.tick()
    hub.clock.t += 600
    iid = hub.call()
    hub.cad.store.close(iid, hub.cad.store.lists.disposition_codes[0], operator="x")
    hub.clock.t += 600
    again = hub.make()
    again.tick()
    row = again.health_row()
    assert row["state"] == "error" and "over before" in row["why"]


def test_a_broken_reader_is_not_given_the_long_stretch_every_second(hub, monkeypatch):
    asked = []

    def broken(cad, now, since):
        asked.append(now - since)
        raise RuntimeError("x")

    broken.__name__ = "alarms"                      # one that has read well before
    hub.phone()
    hub.tick()
    monkeypatch.setattr(sources, "READERS", (sources.dispatches, broken))
    hub.tick()
    hub.clock.t += sources.LOOK_S + 3600
    asked.clear()
    for _ in range(int(service.LONG_EVERY_S) + 5):
        hub.tick()
    assert sum(a > sources.LOOK_S + 1 for a in asked) == 2 and len(asked) > 100
    assert hub.svc._looked["dispatches"] == hub.clock.t and hub.svc._looked["alarms"] < hub.clock.t - sources.LOOK_S           # the others move on


def loud(hub):
    """The critical sounds sent."""
    return [p["aps"]["alert"]["title"] for _, p, _ in hub.sns.sent
            if p["aps"].get("interruption-level") == "critical" and "sound" in p["aps"]]


def flip(hub, iid, on):
    hub.cad.store.update_incident(iid, {"emergency": on}, "x")


def test_a_type_going_to_and_from_emergency_is_one_critical_sound(hub):
    hub.phone()
    iid = hub.call()
    hub.tick()
    for _ in range(4):
        flip(hub, iid, False)
        hub.cad.store.update_incident(iid, {"address": f"{hub.clock.t:.0f} Example St"}, "x")
        hub.tick()
        flip(hub, iid, True)
        hub.tick()
    assert len(loud(hub)) == 1


def test_a_card_that_sounded_merged_into_a_quiet_call_upgraded_later_is_one_critical_sound(hub):
    hub.phone()
    call = card_of(hub, emergency=False)
    card = card_of(hub)
    hub.tick()
    raw(hub, "UPDATE incidents SET emergency = 1 WHERE id = ?", (card,))
    hub.cad.store.dismiss(card, operator="x", into=call)
    raw(hub, "DELETE FROM incident_page_emergencies")      # (the upgrade alone, without the merge's own record)
    hub.tick()
    hub.clock.t += 60
    flip(hub, call, True)
    hub.tick()
    assert len(loud(hub)) == 1


def test_a_merge_while_the_cards_send_is_on_the_wire_is_one_critical_sound(hub):
    hub.phone()
    call = card_of(hub, emergency=False)
    hub.tick()
    card = card_of(hub)

    def merge():
        hub.cad.store.dismiss(card, operator="x", into=call)
        hub.clock.t += 1
        hub.svc.tick()                                     # the watcher looks while the send is out
    hub.sns.during = merge
    for _ in range(5):
        hub.tick(3)
    assert len(loud(hub)) == 1


def test_an_upgrade_the_close_overtook_is_heard_at_the_reopen(hub):
    hub.phone()
    card = card_of(hub, emergency=False)
    hub.tick()
    hub.sns.fail = [sns.SnsError("Throttling", "x")]
    flip(hub, card, True)
    hub.tick()                                             # the upgrade's send does not get through
    hub.cad.store.dismiss(card, operator="x")
    hub.tick(60)
    assert loud(hub) == []                                 # the ending overtook it
    hub.cad.store.reopen(card, operator="x")
    hub.tick()
    assert len(loud(hub)) == 1
    for _ in range(3):
        hub.cad.store.dismiss(card, operator="x")
        hub.tick(20)
        hub.cad.store.reopen(card, operator="x")
        hub.tick(20)
    assert len(loud(hub)) == 1


def test_a_call_upgraded_long_ago_is_updated_silently_when_push_comes_back(hub):
    hub.phone()
    iid = card_of(hub, emergency=False)
    hub.tick()
    flip(hub, iid, True)
    hub.clock.t += 3 * 86400                               # push was off
    hub.tick()
    hub.tick()
    assert sounds(hub) == [True, False] and loud(hub) == []


def test_the_alerts_look_reads_no_table_of_events_through(hub):
    hub.call()
    plan = [r["detail"] for r in hub.cad.store.q("EXPLAIN QUERY PLAN " + sources.DISPATCH_SQL, (1.0, 1.0, 1.0))]
    assert not [p for p in plan if re.match(r"SCAN (i|u|p|e|incidents|incident_\w+|events)\b", p)], plan
    assert any("incidents_created" in p for p in plan), plan


# -- decided when sent, from what the phone has been given (rule.py) -----------------------------------------------

@pytest.mark.parametrize("given,call,now,expected", [
    ((0, 0, 0), (2, 0, 100, 0, False), 101, 2),            # never heard of it: the call's own level
    ((0, 0, 0), (1, 0, 100, 0, False), 101, 1),
    ((1, 0, 100), (2, 0, 200, 0, False), 201, 2),          # an emergency now
    ((2, 0, 100), (2, 0, 100, 0, False), 101, 0),          # heard it
    ((2, 0, 100), (1, 0, 100, 0, False), 101, 0),
    ((2, 0, 100), (2, 1, 200, 0, False), 201, 2),          # something new (a mayday)
    ((0, 0, 0), (2, 0, 100, 0, True), 101, 0),             # over
    ((0, 0, 0), (2, 0, 100, 0, False), 700, 0),            # no news any more
    ((2, 0, 100), (2, 0, 100, 800, False), 801, 2),        # opened again long after it was heard
    ((2, 0, 100), (2, 0, 100, 300, False), 301, 0)])       # or soon after
def test_the_sound_of_a_send(given, call, now, expected):
    assert rule.sound(rule.Given(*given), rule.Call(*call, ttl=600), now) == expected


def fail_once(hub):
    hub.sns.fail = [sns.SnsError("Throttling", "x")]


def test_a_merge_into_a_call_still_unsent_and_a_later_change_is_one_sound(hub):
    hub.phone()
    call = card_of(hub, emergency=False)
    fail_once(hub)
    hub.tick()                                        # the quiet call's own send has not got through
    card = card_of(hub)
    hub.tick()                                        # the emergency card sounds
    hub.cad.store.dismiss(card, operator="x", into=call)
    hub.tick(40)
    hub.cad.store.update_incident(call, {"address": "14 Example St"}, "x")
    hub.tick(40)
    assert len(loud(hub)) == 1


@pytest.mark.parametrize("merged", [False, True])
def test_an_emergency_first_seen_on_a_closed_call_is_heard_when_it_is_reopened(hub, merged):
    hub.phone()
    call = card_of(hub, emergency=False)
    hub.tick()
    if merged:
        card = card_of(hub)
        hub.cad.store.dismiss(card, operator="x", into=call)
    else:
        upgrade(hub, call)
    with hub.cad.store.tx() as db:                    # closed before the watcher looks
        db.execute("UPDATE incidents SET status = 'closed' WHERE id = ?", (call,))
    hub.tick()
    assert loud(hub) == []
    hub.cad.store.reopen(call, "x")
    hub.tick(5)
    assert len(loud(hub)) == 1


def test_a_card_on_the_wire_holds_only_that_phone(hub):
    out = []
    hub.svc = hub.make(submit=out.append)
    hub.phone()
    call = card_of(hub, emergency=False)
    hub.tick()
    out.pop(0)()
    hub.phone("d2", "lee@example.org")
    card = card_of(hub)
    hub.tick()                                        # the card to both phones
    assert len(out) == 2
    out.pop(0)()                                      # d1's answers, d2's hangs
    hung = out.pop(0)
    hub.cad.store.dismiss(card, operator="x", into=call)
    hub.sns.sent.clear()
    hub.tick(service.QUIET_AFTER_LOUD_S)
    assert len(out) == 1                              # d1 is sent the call now
    out.pop(0)()
    hub.tick(30)
    assert out == []                                  # d2 waits for its own
    hung()
    hub.tick(service.QUIET_AFTER_LOUD_S)
    out.pop(0)()
    assert len(loud(hub)) == 1                        # (d2's card: it arrived once, and the call is silent to it)


def test_after_a_merge_the_phone_keeps_its_one_notification(hub):
    hub.phone()
    call = card_of(hub, emergency=False)
    fail_once(hub)
    hub.tick()                                        # the call itself never got to the phone
    hub.svc.store.run("UPDATE push_outbox SET state = 'failed'")
    card = card_of(hub)
    hub.tick()                                        # its card did
    had = hub.sns.sent[-1]
    hub.cad.store.dismiss(card, operator="x", into=call)
    hub.tick(40)
    hub.tick(40)
    now = hub.sns.sent[-1]
    assert now[1]["sizeup"]["incident"] == str(call)
    assert now[2]["AWS.SNS.MOBILE.APNS.COLLAPSE_ID"] == had[2]["AWS.SNS.MOBILE.APNS.COLLAPSE_ID"]
    assert now[1]["sizeup"]["rev"] > had[1]["sizeup"]["rev"]          # (the app ignores an older one)


def test_a_call_upgraded_reaches_a_phone_registered_since_it_was_made(hub):
    hub.phone()
    iid = card_of(hub, emergency=False)
    hub.tick()
    hub.clock.t += 60
    hub.phone("d2", "lee@example.org")
    upgrade(hub, iid)
    hub.tick()
    assert len(loud(hub)) == 2


def close_quietly(hub, iid):
    with hub.cad.store.tx() as db:
        db.execute("UPDATE incidents SET status = 'closed' WHERE id = ?", (iid,))


def test_a_reopening_before_a_merge_does_not_sound_to_the_cards_phones_again(hub):
    hub.phone()
    call = card_of(hub, emergency=False)
    fail_once(hub)
    hub.tick()
    hub.svc.store.run("UPDATE push_outbox SET state = 'failed'")      # the call never got to the phone
    card = card_of(hub)
    hub.tick()                                        # the card sounds
    close_quietly(hub, call)
    hub.tick(rule.RESOUND_S + 60)
    hub.cad.store.reopen(call, "x")                   # opened again, before the card is found to be it
    fail_once(hub)
    hub.tick()
    hub.svc.store.run("UPDATE push_outbox SET state = 'failed' WHERE state = 'queued'")
    hub.cad.store.dismiss(card, operator="x", into=call)
    for _ in range(3):
        hub.tick(10)
    assert len(loud(hub)) == 1


def test_a_closed_cards_record_is_not_the_closing_of_the_call_it_joins(hub):
    hub.phone()
    card = card_of(hub)
    hub.tick()
    close_quietly(hub, card)
    hub.tick()
    hub.clock.t += rule.RESOUND_S + 60
    call = card_of(hub, emergency=False)              # not looked at before the card is found to be it
    with hub.cad.store.tx() as db:
        db.execute("UPDATE incidents SET status = 'queued' WHERE id = ?", (card,))
    hub.cad.store.dismiss(card, operator="x", into=call)
    for _ in range(3):
        hub.tick(10)
    assert len(loud(hub)) == 1


# -- a send with no known outcome, maydays, the change limit --------------------------------------------------------

@pytest.mark.parametrize("error", [("x", "Network"), ("x", "HTTP 500", 500), ("x", "BadAnswer")])
def test_a_send_that_may_have_arrived_is_told_the_end(hub, error):
    hub.phone()
    iid = hub.call()
    hub.sns.fail = [sns.SnsError(*error)]
    hub.tick()
    close_quietly(hub, iid)
    hub.tick()
    hub.tick(40)
    assert titles(hub)[-1] == "Call closed" and sounds(hub)[-1] is False
    assert "failed or expired" not in hub.svc.health_row()["why"]


def test_a_refused_send_is_not_told_the_end(hub):
    hub.phone()
    iid = hub.call()
    hub.sns.fail = [sns.SnsError("x", "Throttling", 400)]
    hub.tick()
    close_quietly(hub, iid)
    hub.tick()
    hub.tick(40)
    assert hub.sns.sent == [] and hub.svc.store.q("SELECT * FROM push_given") == []


def blocked(hub, seconds, step=30):
    """SNS refuses everything for this long."""
    hub.sns.fail = [sns.SnsError("x", "Throttling", 400)] * 100000
    for _ in range(int(seconds // step)):
        hub.tick(step)
    hub.sns.fail = []
    hub.tick(31)


@pytest.mark.parametrize("after,sounding", [(20 * 60, [True]), (rule.HOLD_S - 600, [True]), (rule.HOLD_S + 60, [False])])
def test_an_open_mayday_not_delivered_in_time(hub, after, sounding):
    hub.phone()
    mayday(hub)
    heard = datetime.fromtimestamp(hub.clock.t, TZ).strftime("%H:%M")
    hub.tick()
    hub.sns.sent.clear()
    hub.svc.store.run("DELETE FROM push_given")
    hub.svc.store.run("UPDATE push_outbox SET state = 'queued'")
    blocked(hub, after)
    assert sounds(hub) == sounding
    assert f"heard {heard}" in hub.sns.sent[-1][1]["aps"]["alert"]["body"]


def test_an_acknowledged_mayday_still_sounds_until_all_clear(hub):
    hub.phone()
    mayday(hub)
    hub.sns.fail = [sns.SnsError("x", "Throttling", 400)]
    hub.tick()
    raw(hub, "UPDATE alarms SET ack_at = ?, ack_by = 'x', updated_at = ?", (hub.clock.t, hub.clock.t))
    blocked(hub, 1800)
    assert sounds(hub) == [True]


@pytest.mark.parametrize("how", ["all clear", "button only", "drill"])
def test_only_an_open_mayday_keeps_longer(hub, how):
    hub.phone()
    mayday(hub, **({"text": "engine six one", "emergency": True} if how == "button only" else {}))
    if how == "drill":
        raw(hub, "UPDATE alarms SET drill = 1")
    if how == "all clear":
        raw(hub, "UPDATE alarms SET clear_at = ?, clear_by = 'x'", (hub.clock.t,))
    blocked(hub, 1800)
    assert hub.sns.sent == []


def churn(hub, iid, n=service.MAX_REVS + 2):
    for k in range(n):
        hub.cad.store.update_incident(iid, {"address": f"{k} Example St"}, "x")
        hub.tick()


@pytest.mark.parametrize("missed", [False, True])
def test_the_change_limit_never_holds_back_an_upgrade(hub, missed):
    hub.phone()
    iid = card_of(hub, emergency=False)
    hub.tick()
    churn(hub, iid)
    assert hub.svc.store.one("SELECT rev FROM push_alerts")["rev"] >= service.MAX_REVS
    before = len(hub.sns.sent)
    if missed:                                        # the upgrade's own send is refused for a while
        hub.sns.fail = [sns.SnsError("x", "Throttling", 400)] * 2
    upgrade(hub, iid)
    for _ in range(3):
        churn(hub, iid, 1)
        hub.tick(10)
    assert len(loud(hub)) == 1 and len(hub.sns.sent) > before


def test_past_the_limit_a_phone_that_heard_it_all_gets_nothing_more(hub):
    hub.phone()
    iid = hub.call()
    hub.tick()
    churn(hub, iid)
    before = len(hub.sns.sent)
    churn(hub, iid, 3)
    assert len(hub.sns.sent) == before


def test_a_merge_carries_what_is_news(hub):
    hub.phone()
    call = card_of(hub, emergency=False)
    hub.tick()
    hub.svc.store.run("DELETE FROM push_given")           # the old call never reached the phone
    hub.svc.store.run("UPDATE push_outbox SET state = 'failed'")
    hub.clock.t += 3600
    card = card_of(hub, emergency=False)
    fail_once(hub)
    hub.tick()
    hub.sns.sent.clear()
    hub.cad.store.dismiss(card, operator="x", into=call)
    hub.tick(5)
    hub.tick(5)
    assert sounds(hub) == [True]                      # the card's news is the call's, however old the call is


def queued(hub, iid):
    with hub.cad.store.tx() as db:
        db.execute("UPDATE incidents SET status = 'queued' WHERE id = ?", (iid,))


def test_a_reopening_goes_with_a_card_merged_before_it_was_told(hub):
    hub.phone()
    old = card_of(hub, emergency=False)
    hub.tick()
    close_quietly(hub, old)
    hub.tick(rule.RESOUND_S + 60)
    hub.cad.store.reopen(old, "x")
    queued(hub, old)
    fail_once(hub)
    hub.tick()                                        # seen open again; that send does not get through
    new = card_of(hub, emergency=False)
    hub.cad.store.dismiss(old, operator="x", into=new)
    for _ in range(3):
        hub.tick(10)
    assert sounds(hub) == [True, False, True]           # heard, closed (silent), heard again on the new call


def test_a_merge_undone_and_another_made_between_two_looks(hub):
    hub.phone()
    first, second, third = (card_of(hub, emergency=False) for _ in range(3))
    hub.tick()
    hub.cad.store.dismiss(second, operator="x", into=first)
    hub.tick()
    hub.cad.store.reopen(second, "x")                 # undone, and at once the third folded into it
    queued(hub, second)
    hub.cad.store.dismiss(third, operator="x", into=second)
    hub.tick()
    into = hub.svc.store.one("SELECT into_id FROM push_alerts WHERE id = ?", (f"dispatch:{third}",))["into_id"]
    assert into == f"dispatch:{second}"


class Decision(NamedTuple):
    """Alarms.push_decision's answer (#1276)."""
    push: bool
    reason: str = ""
    incident_id: int | None = None


def decides(hub, monkeypatch, ours):
    """The CAD's rule answers ours(alarm id)."""
    monkeypatch.setattr(hub.cad.alarms, "push_decision", lambda alarm: Decision(ours(alarm)), raising=False)


def button(hub, **kw):
    """An emergency button with nothing heard."""
    mayday(hub, text="", **kw)


def test_a_button_alone_alerts_nobody_until_the_cads_rule_says_so_then_sounds(hub, monkeypatch):
    decides(hub, monkeypatch, lambda alarm: False)
    hub.phone()
    button(hub)
    hub.tick(60)
    hub.tick(20 * 60)                                  # later than an alert's own life: a late yes is still news
    assert hub.sns.sent == []
    decides(hub, monkeypatch, lambda alarm: True)
    hub.tick()
    hub.tick()
    assert sounds(hub) == [True] and hub.sns.sent[0][1]["aps"]["interruption-level"] == "critical", titles(hub)


def test_a_queued_button_alarm_asks_again_before_a_phones_first_send(hub, monkeypatch):
    hub.phone()
    ours = [True]
    decides(hub, monkeypatch, lambda alarm: ours[0])
    hub.svc._may_send, real = lambda: False, hub.svc._may_send
    button(hub)
    hub.tick()
    ours[0] = False
    hub.svc._may_send = real
    hub.tick()
    assert hub.sns.sent == []
    ours[0] = True
    hub.tick()
    hub.tick()
    assert sounds(hub) == [True], titles(hub)


def test_a_heard_mayday_asks_nobody(hub):
    hub.phone()
    mayday(hub)
    hub.tick()
    assert sounds(hub) == [True]


def test_a_mayday_that_becomes_ours_when_our_call_is_entered_after_it_sounds_then(hub, monkeypatch):
    """The CAD's rule may say no when it is heard and yes later: our call entered after another's mayday."""
    decides(hub, monkeypatch, lambda alarm: hub.cad.store.one("SELECT 1 AS x FROM incidents") is not None)
    hub.phone()
    heard = datetime.fromtimestamp(hub.clock.t, TZ).strftime("%H:%M")
    mayday(hub)
    hub.tick()
    hub.tick(20 * 60)
    assert hub.sns.sent == []
    hub.call()
    hub.tick()
    hub.tick()
    ours = [p for _, p, _ in hub.sns.sent if p["sizeup"]["kind"] == "emergency"]
    assert len(ours) == 1 and ours[0]["aps"]["interruption-level"] == "critical" and "sound" in ours[0]["aps"]
    assert f"heard {heard}" in ours[0]["aps"]["alert"]["body"]


def test_a_send_accepted_after_a_refusal_makes_the_registration_work_again(hub):
    hub.phone()
    hub.sns.fail = [sns.SnsError("x", "EndpointDisabled", 400)]
    hub.call()
    hub.tick()
    assert hub.svc.working("d1") is False
    hub.clock.t += 60
    hub.call("14 Example St")                          # the fault is gone: the next send is taken
    hub.tick()
    assert hub.svc.working("d1") is True


def test_many_phones_refused_at_once_are_told_to_an_admin(hub):
    for i in range(service.MANY_REFUSED):
        hub.phone(f"d{i}")
    hub.sns.fail = [sns.SnsError("x", "EndpointDisabled", 400) for _ in range(service.MANY_REFUSED)]
    hub.call()
    hub.tick()
    row = hub.svc.health_row()
    assert row["state"] == "error" and "refused at once" in row["why"], row


def test_a_restart_after_a_late_yes_sends_nothing_twice(hub, monkeypatch):
    ours = [False]
    decides(hub, monkeypatch, lambda alarm: ours[0])
    hub.phone()
    button(hub)
    hub.tick()
    ours[0] = True
    hub.tick()
    hub.tick()
    assert sounds(hub) == [True]
    hub.svc = hub.make()                               # the same database, a new process
    hub.tick()
    hub.tick(60)
    assert sounds(hub) == [True]


def clear(hub):
    hub.cad.alarms.all_clear(hub.cad.store.one("SELECT id FROM alarms")["id"], {"operator": "Lt. Test"})


def test_a_first_alert_due_after_the_all_clear_is_an_ordinary_one_that_says_so(hub, monkeypatch):
    ours = [False]
    decides(hub, monkeypatch, lambda alarm: ours[0])
    hub.phone()
    mayday(hub)
    hub.tick()
    clear(hub)
    hub.tick(60)
    ours[0] = True
    hub.tick()
    hub.tick()
    assert level(hub) == ("active", True) and len(hub.sns.sent) == 1, hub.sns.sent
    assert titles(hub)[0].startswith("Already cleared: MAYDAY") and hub.sns.sent[0][1]["sizeup"]["phase"] == "new"
    hub.svc = hub.make()
    hub.tick()
    hub.tick(60)
    assert len(hub.sns.sent) == 1


def test_an_alert_queued_when_the_all_clear_came_is_no_longer_critical(hub):
    hub.phone()
    fail_once(hub)
    mayday(hub)
    hub.tick()
    clear(hub)
    hub.tick(60)
    hub.tick(60)
    assert level(hub) == ("active", True) and titles(hub)[-1].startswith("Already cleared: "), titles(hub)


def test_a_button_resolved_before_it_was_ours_sends_nothing(hub, monkeypatch):
    ours = [False]
    decides(hub, monkeypatch, lambda alarm: ours[0])
    hub.phone()
    button(hub)
    hub.tick()
    clear(hub)
    hub.tick()
    ours[0] = True
    hub.tick()
    hub.tick()
    assert hub.sns.sent == []


@pytest.mark.parametrize("cleared", [False, True])
@pytest.mark.parametrize("heard", ["", "mayday mayday"])
def test_no_first_alert_starts_past_the_age_ntfys_has(hub, monkeypatch, heard, cleared):
    ours = [False]
    decides(hub, monkeypatch, lambda alarm: ours[0])
    hub.phone()
    mayday(hub, text=heard)
    hub.tick()
    if cleared:
        clear(hub)
    hub.tick(cad_alarms.MAX_AGE_S * cad_alarms.LATE_FILL_SLACK + 60)
    ours[0] = True
    hub.tick()
    hub.tick()
    assert hub.sns.sent == []


def test_a_retry_after_an_all_clear_not_read_yet_waits_and_then_is_ordinary(hub):
    hub.phone()
    fail_once(hub)
    mayday(hub)
    hub.tick()                                        # started while open, not delivered
    clear(hub)
    hub.clock.t += 120
    hub.svc._pick()                                   # the retry comes before the next look at the CAD
    assert hub.sns.sent == []
    hub.tick()
    hub.tick()
    assert level(hub) == ("active", True) and len(hub.sns.sent) == 1, hub.sns.sent
    assert titles(hub)[0].startswith("Already cleared: MAYDAY")


def test_a_critical_mayday_waits_at_apple_no_longer_than_its_4_hours_and_the_all_clear_replaces_it(hub):
    hub.phone()
    heard = hub.clock.t
    mayday(hub)
    hub.tick()
    clear(hub)
    hub.tick(service.QUIET_AFTER_LOUD_S)
    (_, first, a), (_, done, b) = hub.sns.sent
    assert first["aps"]["interruption-level"] == "critical" and first["sizeup"]["expires_at"] <= heard + rule.HOLD_S + 5
    ident = "AWS.SNS.MOBILE.APNS.COLLAPSE_ID"
    assert a[ident] == b[ident] and "sound" not in done["aps"]
    assert done["sizeup"]["expires_at"] >= first["sizeup"]["expires_at"]


def test_a_yes_the_cad_acted_on_is_kept_when_the_facts_change_before_the_send(hub, monkeypatch):
    hub.phone()
    ours = [True]
    decides(hub, monkeypatch, lambda alarm: ours[0])
    hub.svc._may_send, real = lambda: False, hub.svc._may_send
    button(hub)
    a = hub.cad.store.one("SELECT * FROM alarms")
    hub.svc.due(a, Decision(True, "our_unit"))              # (Alarms.on_push: wire() hooks it)
    ours[0] = False                                         # the call closed, say
    hub.svc._may_send = real
    hub.tick()
    hub.tick()
    assert sounds(hub) == [True], titles(hub)


def test_the_cads_due_is_not_written_while_push_is_off(hub):
    hub.svc.active = lambda: False
    hub.svc.due({"id": 1, "source": "p25", "created_at": 1.0}, None)
    hub.svc._write_due()
    assert hub.svc.store.q("SELECT key FROM push_state WHERE key LIKE 'due:%'") == []


def test_a_kept_yes_is_not_another_alarms_that_got_its_number_after_a_restore(hub, monkeypatch):
    hub.phone()
    decides(hub, monkeypatch, lambda alarm: False)
    hub.svc._may_send, real = lambda: False, hub.svc._may_send
    button(hub)
    hub.svc.due(hub.cad.store.one("SELECT * FROM alarms"), Decision(True, "our_unit"))
    hub.svc._write_due()
    raw(hub, "UPDATE alarms SET created_at = created_at + 100")     # the CAD restored: the number given out again
    hub.svc._may_send = real
    hub.tick()
    hub.tick()
    assert hub.sns.sent == [], titles(hub)


def test_the_cads_yes_never_waits_for_hub_sqlite_and_is_written_when_it_can_be(hub, monkeypatch):
    hub.phone()
    decides(hub, monkeypatch, lambda alarm: False)
    hub.svc._may_send, real = lambda: False, hub.svc._may_send
    button(hub)
    run, asked = hub.svc.store.run, []

    def locked(sql, args=()):
        asked.append(sql)
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(hub.svc.store, "run", locked)
    hub.svc.due(hub.cad.store.one("SELECT * FROM alarms"), Decision(True, "our_unit"))
    assert asked == []                                    # the CAD's thread touched nothing
    hub.svc._write_due()
    assert asked and len(hub.svc._due) == 1               # not written: kept
    monkeypatch.setattr(hub.svc.store, "run", run)
    hub.svc._may_send = real
    hub.tick()
    hub.tick()
    assert not hub.svc._due and sounds(hub) == [True], titles(hub)


@pytest.mark.parametrize("down, sent", [(10 * 60, 0), (60, 1)])
def test_a_buttons_first_alert_never_sounds_after_ntfys_limit(hub, monkeypatch, down, sent):
    hub.phone()
    ours = [False]
    decides(hub, monkeypatch, lambda alarm: ours[0])
    button(hub)
    until = cad_alarms.first_alert_until(hub.cad.store.one("SELECT * FROM alarms"))
    hub.tick()
    ours[0] = True
    hub.sns.fail = [sns.SnsError("x", "Network")] * 1000
    hub.tick(until - hub.clock.t - 180)                 # composed: a late yes, 3 minutes before the limit
    back = hub.clock.t + down
    while hub.clock.t < back:
        hub.tick(30)
    hub.sns.fail = []
    hub.tick(30)
    hub.tick(30)
    assert len(hub.sns.sent) == sent, (titles(hub), until - hub.clock.t)
    if sent:                                             # nor kept at Apple past it
        assert int(hub.sns.sent[0][2]["AWS.SNS.MOBILE.APNS.TTL"]) <= 180


def queued_yes(hub):
    hub.phone()
    button(hub)
    hub.svc.due(hub.cad.store.one("SELECT * FROM alarms"), Decision(True, "our_unit"))


def kept(hub):
    return len(hub.svc.store.q("SELECT key FROM push_state WHERE key LIKE 'due:%'"))


@pytest.mark.parametrize("how", ["tick", "close"])
def test_a_yes_given_while_the_hub_drains_is_written_for_the_next_leader(hub, how):
    queued_yes(hub)
    hub.svc.draining = lambda: True
    getattr(hub.svc, how)()
    assert kept(hub) == 1 and hub.sns.sent == []


def test_a_yes_is_not_written_once_the_lease_is_given_up(hub):
    queued_yes(hub)
    hub.leader = False
    hub.svc.tick()
    hub.svc.close()
    assert kept(hub) == 0


def test_closing_is_not_held_up_by_a_locked_hub_sqlite(hub, tmp_path):
    queued_yes(hub)
    other = sqlite3.connect(tmp_path / "hub.sqlite")
    other.execute("BEGIN EXCLUSIVE")
    try:
        began = time.monotonic()
        hub.svc.close()
        assert time.monotonic() - began < 2.0 and len(hub.svc._due) == 1
    finally:
        other.close()
    assert hub.svc.store.one("PRAGMA busy_timeout") == {"timeout": 5000}


def test_settings_is_told_each_phones_alert_setup_in_one_read(hub, monkeypatch):
    for d in ("ok", "off", "gone", "old"):
        hub.phone(d, f"{d}@example.org")
    hub.svc.store.run("UPDATE push_phones SET notifications = 'denied' WHERE device_id = 'off'")
    hub.svc.store.run("UPDATE push_phones SET disabled = ? WHERE device_id = 'gone'", (hub.clock(),))
    hub.svc.store.run("UPDATE push_phones SET updated = 0 WHERE device_id = 'old'")
    asked, q = [], hub.svc.store.q
    monkeypatch.setattr(hub.svc.store, "q", lambda sql, *a: asked.append(sql) or q(sql, *a))
    got = hub.svc.setups()
    assert got == {"ok": "ok", "off": "denied", "gone": "failing", "old": "failing"}
    assert len(asked) == 1 and "endpoint" not in asked[0]
    assert [hub.svc.working(d) for d in ("ok", "off", "gone", "old")] == [True, False, False, False]
    hub.svc.active = lambda: False
    assert hub.svc.setups() is None


def categories(hub):
    return [p["aps"].get("category") for _, p, _ in hub.sns.sent]


def test_an_open_calls_alert_can_be_answered_only_while_the_hub_takes_answers(hub):
    hub.phone()
    first = hub.call()
    hub.tick()
    assert categories(hub) == [None]                   # `responders` off: no button the hub would refuse
    hub.svc.respond = lambda: True
    hub.cad.store.update_incident(first, {"address": "14 Example St"}, "x")
    hub.tick(service.QUIET_AFTER_LOUD_S)
    assert categories(hub)[-1] == "call" and "sound" not in hub.sns.sent[-1][1]["aps"]
    mayday(hub)
    hub.tick()
    assert categories(hub)[-1] is None                 # no other kind
    with hub.cad.store.tx() as db:
        db.execute("UPDATE incidents SET status = 'closed' WHERE id = ?", (first,))
    hub.tick()
    assert categories(hub)[-1] is None and hub.sns.sent[-1][1]["sizeup"]["phase"] == "ended"


def test_a_notices_alert_offers_acknowledge_in_place_of_the_answers(hub):
    hub.phone()
    hub.svc.respond = lambda: True
    hub.svc.notice = lambda iid: hub.cad.store.notice(int(iid))
    call = hub.call(source="60 Control page")
    with hub.cad.store.tx() as db:                                        # a type nobody responds to
        db.execute("UPDATE incidents SET type = 'NOTIF', subtype = '', emergency = 0 WHERE id = ?", (call,))
    hub.tick()
    assert categories(hub)[-1] == "notice"
    with hub.cad.store.tx() as db:                                        # upgraded: a call, with its answers
        db.execute("UPDATE incidents SET type = 'STRU', emergency = 1 WHERE id = ?", (call,))
    hub.tick()
    assert categories(hub)[-1] == "call"
