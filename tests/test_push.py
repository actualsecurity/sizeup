"""Alerts to the app (#563) against a fake SNS and a real CAD: what is sent, how loud, once, and never private."""
from __future__ import annotations

import json
import time

import pytest

from sizeup.cad.service import Cad, Settings
from sizeup.fence import FencedWrite
from sizeup.push import service, sns, sources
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
        self.fail: list[sns.SnsError] = []

    def create_endpoint(self, app, token, user_data=""):
        return app.replace(":app/", ":endpoint/") + "/" + token[:8] + user_data

    def set_attributes(self, arn, attrs):
        pass

    def delete_endpoint(self, arn):
        self.deleted.append(arn)

    def publish(self, endpoint, message, attributes=None):
        if self.fail:
            raise self.fail.pop(0)
        payload = json.loads(message.get("APNS") or message["APNS_SANDBOX"])
        self.sent.append((endpoint, payload, attributes))
        return "m"


class SignIn:
    def __init__(self):
        self.revoked: set[str] = set()
        self.hooks = []

    def device_active(self, device_id):
        return device_id not in self.revoked

    def add_revoke_hook(self, fn):
        self.hooks.append(fn)


class Hub:
    """A CAD, the push service and the fakes around it; publishes run inline."""

    def __init__(self, tmp_path, **kw):
        self.clock = Clock()
        self.path = tmp_path
        self.cad = Cad(Settings(db=str(tmp_path / "cad.sqlite")), clock=self.clock, log=lambda m: None)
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
    hub.tick()
    hub.cad.store.close(iid, hub.cad.store.lists.disposition_codes[0], operator="x")
    hub.tick()
    (_, first, _), (_, changed, a2), (_, ended, a3) = hub.sns.sent
    for p in (changed, ended):
        assert "sound" not in p["aps"] and p["sizeup"]["id"] == first["sizeup"]["id"]
    assert changed["aps"]["interruption-level"] == "active" and changed["aps"]["alert"]["body"] == "14 Example St"
    assert ended["aps"]["interruption-level"] == "passive" and ended["aps"]["alert"]["title"] == "Call closed"
    assert a3["AWS.SNS.MOBILE.APNS.PRIORITY"] == "5"
    assert [p["sizeup"]["rev"] for p in (first, changed, ended)] == [1, 2, 3]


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


def test_retry_with_a_limit_then_it_expires_instead_of_arriving_late(hub):
    hub.phone()
    hub.call()
    hub.sns.fail = [sns.SnsError("x", "Network")] * 20
    hub.tick()
    for _ in range(10):
        hub.tick(61)
    row = hub.rows()[0]
    assert row["state"] == "failed" and row["attempts"] == len(service.BACKOFF_S)
    assert hub.svc.health_row()["state"] == "error"
    hub.sns.fail = [sns.SnsError("x", "Network")]
    hub.call(address="18 Example St")
    hub.tick()
    hub.tick(sources.TTL["dispatch"])
    assert hub.rows()[-1]["state"] == "expired" and hub.sns.sent == []


def test_a_call_already_old_when_first_seen_is_never_sent(hub):
    hub.phone()
    hub.call()
    hub.tick(sources.TTL["dispatch"] + 1)
    assert hub.sns.sent == [] and hub.rows() == []


def test_a_dead_token_is_removed(hub):
    hub.phone()
    hub.call()
    hub.sns.fail = [sns.SnsError("x", "EndpointDisabled", 400)]
    hub.tick()
    assert hub.svc.state("d1", "pat@example.org")["registered"] is False
    assert hub.rows() == [] and len(hub.sns.deleted) == 1


def test_a_change_while_the_first_is_in_flight_follows_silently(hub):
    hub.phone()
    iid = hub.call()
    held = []
    hub.svc._submit = held.append
    hub.tick()
    hub.cad.store.update_incident(iid, {"address": "14 Example St"}, operator="x")
    hub.tick()
    held.pop(0)()                                 # the first one, with the old words, is accepted
    hub.svc._submit = lambda fn: fn()
    hub.tick()
    assert [p["aps"]["alert"]["body"] for _, p, _ in hub.sns.sent] == ["12 Example St", "14 Example St"]
    assert "sound" not in hub.sns.sent[1][1]["aps"]


def test_the_phone_ringing_then_the_call(hub):
    from sizeup.prealert import PreAlerts
    pa = PreAlerts(hub.cad, "http://127.0.0.1:1", "", "", log=lambda m: None)
    hub.phone()
    pa.ring({"id": "r1", "time": hub.clock.t, "title": "STATION PHONE RINGING", "message": "Incoming call"})
    hub.tick()
    pid = hub.cad.store.one("SELECT id FROM prealerts")["id"]
    pa.dismiss(pid, {"operator": "Jordan Sample", "reason": "a sales call"})
    hub.tick()
    (_, ring, _), (_, gone, _) = hub.sns.sent
    assert ring["aps"]["alert"] == {"title": "Possible call", "body": "Station phone ringing"}
    assert ring["aps"]["interruption-level"] == "critical"
    assert gone["aps"]["alert"]["title"] == "Dismissed: not a call" and "sound" not in gone["aps"]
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
    def broken(cad, now):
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
        assert svc._thread is None and app.health.feeds() == rows
        on["push"] = True
        assert app.health.feeds()[-1]["state"] == "not configured"
        assert not (tmp_path / "hub.sqlite").exists()
    finally:
        service.install(None)
