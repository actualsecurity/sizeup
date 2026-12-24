"""Alerts to the app (#563) against a fake SNS and a real CAD: what is sent, how loud, once, and never private."""
from __future__ import annotations

import http.client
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
    hub.tick()
    assert bodies(hub) == ["12 Example St", "14 Example St"] and sounds(hub) == [True, False]


def test_a_call_over_before_it_could_be_sent_is_counted(hub):
    hub.phone()
    iid = hub.call()
    hub.sns.fail = [sns.SnsError("x", "Network")]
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


def card_and_feed(hub):
    """A page card, pushed; then the feed's incident for the same call takes it."""
    card = hub.call(address="12 Example St", source="60 Control page", geo_label="12 Example St")
    hub.tick()
    return card


@pytest.mark.parametrize("together", [True, False])
def test_a_merged_card_is_carried_over_and_never_says_cancelled(hub, together):
    hub.phone()
    card = card_and_feed(hub)
    kept = hub.call(address="12 Example St Apt 2")
    if not together:
        hub.tick()
    note(hub, card, f"Dismissed: the same call as #{kept}", "dismissed")
    raw(hub, "UPDATE incidents SET status = 'dismissed' WHERE id = ?", (card,))
    hub.tick()
    hub.tick()
    assert "Cancelled" not in titles(hub)
    assert sounds(hub).count(True) == (1 if together else 2)      # carried: no second sound
    if together:
        assert hub.sns.sent[-1][1]["sizeup"]["id"] == f"dispatch:{card}" and not sounds(hub)[-1]
        assert hub.sns.sent[-1][1]["sizeup"]["incident"] == str(kept)


def test_a_feeds_duplicate_closed_into_another_is_not_call_closed(hub):
    hub.phone()
    old = card_and_feed(hub)
    kept = hub.call(address="14 Example St")
    note(hub, old, f"County: merged into #{kept}", "feed")
    raw(hub, "UPDATE incidents SET status = 'closed', disposition = ? WHERE id = ?", (sources.DUPLICATE, old))
    hub.tick()
    assert "Call closed" not in titles(hub)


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
    a = AirportAlert(source="radio", kind="abnormal", subject=kw.pop("subject", "acft:N1EX"),
                     title="HPN ATC: heard: we have smoke, says Jordan", confidence=1.0, **kw)
    return hub.cad.airport_alerts.raise_alert(a)[0]


def test_an_airport_alert_needs_no_ntfy_and_carries_no_words_heard(hub):
    hub.phone()
    assert hub.cad.airport_alerts.notifier is None
    airport(hub)
    airport(hub, subject="other", push=False)          # one not to be told (the county's own feed)
    hub.tick()
    assert titles(hub) == ["Airport pre-alert"] and "smoke" not in json.dumps(hub.sns.sent[0][1])


def test_an_alert_level_declared_later_sounds(hub):
    hub.phone()
    r = airport(hub)
    hub.tick()
    hub.clock.t += 3600
    hub.cad.airport_alerts.update_id(r["id"], data={"alert_level": {"level": 2}})
    hub.cad.airport_alerts.repush(r["id"])
    hub.tick()
    assert titles(hub)[-1] == "Airport alert level 2" and sounds(hub) == [True, True]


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


def test_a_dismissed_then_reopened_call_sounds_again(hub):
    hub.phone()
    card = hub.call(source="60 Control page", geo_label="12 Example St", status="queued")
    hub.tick()
    hub.cad.store.dismiss(card, operator="x")
    hub.tick()
    hub.cad.store.reopen(card, operator="x")
    hub.tick()
    assert titles(hub)[1] == "Cancelled" and titles(hub)[2] != "Cancelled" and sounds(hub) == [True, False, True]


def test_a_flapping_call_stops_updating_but_still_ends(hub):
    hub.phone()
    iid = hub.call()
    hub.tick()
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


def test_a_call_typed_in_that_is_no_emergency_and_a_test_prealert_are_not_sent(hub):
    hub.phone()
    hub.call(emergency=False, source="manual")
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
