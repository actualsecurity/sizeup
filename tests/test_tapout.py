"""Tapout posts to the hub (sizeup/cloud/tapout.py, sizeup/prealert.py hub_event, docs/mobile-api.md section 4.2): one
ring heard by two paths is one pre-alert, one phone alert and one Intel row; the key; the routes; the device's health.
Every id, name, address and time is made up."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path

import pytest

from sizeup.cad.api import CadApi
from sizeup.cad.store import TZ
from sizeup.cloud import tapout
from sizeup.cloud.hubstore import MonitorDb
from sizeup.cloud.sttworkers import WorkerRegistry
from sizeup.incoming import IncomingPages
from sizeup.prealert import HUB_STALE_S, PreAlerts, named_time
from tests.test_cad import make_cad
from tests.test_cloud import TOKEN as STATION_TOKEN
from tests.test_cloud import HubRun, hub_cfg
from tests.test_push import Clock, Hub as PushHub
from tests.test_roles import CASEY, JORDAN, people
from tests.test_settings import post

DEVICE = "tapout-test"


def crew_text(at: float) -> str:
    return f"Incoming call on the station line at {datetime.fromtimestamp(at, TZ):%Y-%m-%d %H:%M:%S %Z}."


def body(eid="boot1-1", type="ring", ago_s=0.5, **kw) -> dict:
    return {"v": 1, "id": eid, "type": type, "ago_s": ago_s, **kw}


def event(**kw) -> dict:
    return tapout.parse_event(json.dumps(body(**kw)).encode())


class Rig:
    """The CAD, its pre-alert with the button, the push service with one phone, and the Intel listing."""

    def __init__(self, tmp_path):
        self.path = tmp_path
        self.clock = Clock()
        self.cad = make_cad(tmp_path, clock=self.clock)
        ids = people(self.cad, admin=True)
        self.push = PushHub(tmp_path / "push", cad=self.cad, clock=self.clock)
        self.cad.comms.context_broadcast = True
        self.pa = self.start()
        post(self.cad, "users", action="edit", id=ids["Jordan"], can_page=True)
        self.push.phone()
        self.clock.t += 5
        self.n = 0

    def start(self) -> PreAlerts:
        """A hub start on the same databases."""
        pa = PreAlerts(self.cad, "http://127.0.0.1:9", "example-ring", "example-status", log=lambda m: None)   # never started
        pa.page = IncomingPages(pa)
        pa.hub_key = lambda: DEVICE
        self.cad.prealert = self.pa = pa
        return pa

    def ntfy_msg(self, rang, mid=None, test=False, text=None, sent=None):
        self.n += 1
        return {"id": mid or f"n{self.n}", "topic": "example", "time": int(sent or self.clock()),
                "title": ("[TEST] " if test else "") + "STATION PHONE RINGING",
                "message": crew_text(rang) if text is None else text}

    def ntfy(self, rang=None, **kw):
        msg = self.ntfy_msg(self.clock() if rang is None else rang, **kw)
        self.pa.ring(msg)
        self.look()
        return msg

    def hub(self, rang=None, eid=None, clock=True, test=False):
        self.n += 1
        rang = self.clock() if rang is None else rang
        ev = event(eid=eid or f"b-{self.n}", ago_s=max(0.0, self.clock() - rang), test=test,
                   **({"at": int(rang)} if clock else {}))
        out = self.pa.hub_event(DEVICE, ev)
        self.look()
        return ev, out

    def press(self):
        self.pa.page.raise_page(JORDAN, str(uuid.uuid4()), 0.0)
        self.look()

    def look(self):
        self.push.tick()
        self.push.tick()

    def rows(self):
        return self.cad.store.q("SELECT * FROM prealerts ORDER BY id")

    def alerts(self):
        return self.push.svc.store.q("SELECT * FROM push_alerts WHERE kind = 'prealert'")

    def intel(self):
        return [e for e in self.cad.intel_admin.listing({})["events"] if e["id"] < 0]

    def sounds(self):
        return sum("sound" in p["aps"] for _, p, _ in self.push.sns.sent if p["sizeup"]["kind"] == "prealert")

    def one(self, sounds=1):
        """Exactly one pre-alert row, one phone alert and one Intel row."""
        assert (len(self.rows()), len(self.alerts()), len(self.intel())) == (1, 1, 1), (self.rows(), self.alerts())
        assert self.sounds() == sounds
        return self.rows()[0]


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


# -- one ring, one pre-alert -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("apart", [0, 1, 2, 3])
@pytest.mark.parametrize("order", ["hub-ntfy", "ntfy-hub"])
def test_a_ring_by_both_paths_is_one_pre_alert_whichever_comes_first(rig, order, apart):
    rang = int(rig.clock())
    paths = {"hub": lambda: rig.hub(rang), "ntfy": lambda: rig.ntfy(rang + apart)}
    first, second = order.split("-")
    paths[first]()
    was = rig.rows()[0]
    rig.clock.t += 4
    paths[second]()
    row = rig.one()
    assert row == was                                   # nothing of the row changes, `at` least of all
    assert len([e for e in rig.cad.store.q("SELECT * FROM events WHERE kind = 'prealert'")]) == 1
    view = rig.pa.device_view()["ring"]
    assert view["first"] == first and view["hub_at"] and view["ntfy_at"]


@pytest.mark.parametrize("order", ["hub-ntfy", "ntfy-hub"])
@pytest.mark.parametrize("press", ["before", "between", "after"])
def test_the_button_with_both_copies_is_one_pre_alert(rig, order, press):
    rang = int(rig.clock()) + 2
    paths = {"hub": lambda: rig.hub(rang), "ntfy": lambda: rig.ntfy(rang)}
    first, second = order.split("-")
    if press == "before":
        rig.press()
    rig.clock.t += 2
    paths[first]()
    if press == "between":
        rig.press()
    rig.clock.t += 1
    before = (rig.sounds(), len(rig.push.sns.sent))
    paths[second]()
    assert (rig.sounds(), len(rig.push.sns.sent)) == before      # the second copy: no sound, nothing sent
    if press == "after":
        rig.press()
    assert (len(rig.rows()), len(rig.alerts()), len(rig.intel())) == (1, 1, 1)
    r = rig.cad.store.one("SELECT ring_at FROM incoming_pages")
    assert r["ring_at"] is not None


@pytest.mark.parametrize("first", ["hub", "ntfy"])
@pytest.mark.parametrize("pressed", [False, True])
def test_an_ntfy_message_replayed_after_a_restart_is_not_a_new_ring(rig, first, pressed):
    rang = int(rig.clock()) + 2
    if pressed:
        rig.press()
    rig.clock.t += 2
    if first == "hub":
        ev, _ = rig.hub(rang)
        msg = rig.ntfy(rang)
    else:
        msg = rig.ntfy(rang)
        ev, _ = rig.hub(rang)
    rig.clock.t += 30
    rig.start()
    assert rig.pa.ring(msg) is None
    assert rig.pa.hub_event(DEVICE, ev)[0] is True       # the device's retry too
    rig.look()
    assert (len(rig.rows()), len(rig.alerts()), len(rig.intel())) == (1, 1, 1)


def test_a_retry_after_a_lost_answer_is_the_same_event(rig):
    ev, (dup, pid) = rig.hub()
    rig.clock.t += 20
    again = rig.pa.hub_event(DEVICE, dict(ev, ago_s=ev["ago_s"] + 20))
    rig.look()
    assert (dup, again) == (False, (True, pid))
    rig.one()


@pytest.mark.parametrize("order", [("A-hub", "A-ntfy", "B-hub", "B-ntfy"), ("A-ntfy", "B-ntfy", "A-hub", "B-hub"),
                                   ("A-ntfy", "B-hub", "B-ntfy", "A-hub"), ("A-hub", "B-hub", "B-ntfy", "A-ntfy"),
                                   ("B-hub", "A-ntfy", "A-hub", "B-ntfy")])
@pytest.mark.parametrize("apart", [4, 8, 40])
def test_two_calls_close_together_stay_two(rig, order, apart):
    t = int(rig.clock())
    rang = {"A": t, "B": t + apart}
    rig.clock.t += apart + 1
    for step in order:
        call, path = step.split("-")
        (rig.hub if path == "hub" else rig.ntfy)(rang[call])
    assert len(rig.rows()) == 2 and len(rig.alerts()) == 2 and len(rig.intel()) == 2
    paired = rig.cad.store.q("SELECT * FROM prealert_copies")
    assert all(p["hub_id"] and p["ntfy_id"] for p in paired)


def test_a_second_ring_is_its_own_when_the_first_lost_its_hub_copy(rig):
    t = int(rig.clock())
    rig.ntfy(t)
    rig.clock.t += 30
    rig.hub(t + 30)
    assert len(rig.rows()) == 2


@pytest.mark.parametrize("order", ["hub-ntfy", "ntfy-hub"])
def test_without_a_clock_the_newest_unpaired_one_of_two_minutes(rig, order):
    paths = {"hub": lambda: rig.hub(clock=False), "ntfy": lambda: rig.ntfy(text="Incoming call on the station line.")}
    first, second = order.split("-")
    paths[first]()
    rig.clock.t += 100
    paths[second]()
    # the other path's copy rang 100 s later by the hub's own measure: within the two minutes
    rig.one()
    rig.clock.t += 200
    paths[first]()
    rig.clock.t += 121
    paths[second]()
    assert len(rig.rows()) == 3


def test_without_a_clock_the_newest_one_is_taken(rig):
    rig.ntfy(int(rig.clock()))
    rig.clock.t += 60
    rig.ntfy(int(rig.clock()))
    rig.clock.t += 2
    rig.hub(clock=False)
    got = rig.cad.store.q("SELECT hub_id FROM prealert_copies ORDER BY prealert_id")
    assert [bool(x["hub_id"]) for x in got] == [False, True] and len(rig.rows()) == 2


def test_the_time_is_read_in_the_zone_named_so_the_repeated_hour_is_two_times(rig):
    edt = named_time("Incoming call on the station line at 2026-11-01 01:30:00 EDT.")
    est = named_time("Phone rang ~45s ago at 2026-11-01 01:30:00 EST (alert delayed by network).")
    assert est - edt == 3600
    assert named_time("at 2026-11-01 01:30:00 XYZ.") is None and named_time("at 2026-13-01 01:30:00 EST.") is None
    rig.clock.t = est + 5
    rig.ntfy(edt, sent=edt)                        # the first 01:30
    rig.hub(est)                                    # the second: another call
    assert len(rig.rows()) == 2
    rig.ntfy(est)
    assert len(rig.rows()) == 2


def test_test_rings_pair_only_with_test_rings_and_alert_nobody(rig):
    t = int(rig.clock())
    rig.ntfy(t, test=True)
    rig.hub(t)                                      # a real one
    assert len(rig.rows()) == 2 and len(rig.alerts()) == 1
    rig.hub(t, test=True)
    assert len(rig.rows()) == 2
    rig.ntfy(t)
    assert len(rig.rows()) == 2 and len(rig.alerts()) == 1 and rig.sounds() == 1


@pytest.mark.parametrize("order", ["hub-ntfy", "ntfy-hub"])
def test_a_late_ring_is_recorded_and_alerts_nobody(rig, order):
    rang = int(rig.clock()) - 900
    paths = {"hub": lambda: rig.hub(rang), "ntfy": lambda: rig.ntfy(
        rang, sent=rang, text=crew_text(rang))}
    for p in order.split("-"):
        paths[p]()
    assert [r["status"] for r in rig.rows()] == ["expired"] and rig.rows()[0]["note"] == "received late"
    assert rig.push.sns.sent == []


def test_the_second_copy_of_a_ring_whose_call_is_in_only_records(rig):
    rig.hub()
    rig.cad.create({"type": "STRU", "address": "12 Example Ave", "emergency": True, "operator": "Casey"})
    rig.ntfy()
    assert [r["status"] for r in rig.rows()] == ["matched"]


def test_an_incoming_page_call_joins_from_the_hub_path_alone(rig):
    rig.press()
    rig.clock.t += 3
    rig.hub()
    assert len(rig.rows()) == 1
    assert rig.cad.store.one("SELECT ring_at FROM incoming_pages")["ring_at"] is not None
    assert rig.rows()[0]["ntfy_id"].startswith(f"hub:{DEVICE}:")


def test_the_csv_and_the_ids(rig):
    rig.hub()
    text = rig.pa.csv().decode("utf-8-sig")
    assert "(sent to the hub)" in text and "hub:" not in text
    rig.ntfy(mid="abc123")
    assert "abc123" in rig.pa.csv().decode("utf-8-sig")


# -- health ----------------------------------------------------------------------------------------------------------


def titles(rig):
    return [a["title"] for a in (rig.pa.health_alert() or {}).values()]


def beat(rig, eid, ago=0.0, type="heartbeat", **kw):
    status = {"armed": True, "line": "idle", "version": "9.9.9", "rssi": -60, "seq": 4}
    status.update(kw.pop("status", {}))
    return rig.pa.hub_event(DEVICE, event(eid=eid, type=type, ago_s=ago, status=status, **kw))


def test_silence_warns_after_15_minutes_counted_from_this_start(rig):
    beat(rig, "a-1")
    assert rig.pa.tapout()["state"] == "ok" and not rig.pa.health_alert()
    rig.clock.t += HUB_STALE_S + 30
    assert rig.pa.tapout()["word"].startswith("no heartbeat for")
    assert titles(rig) == ["Tapout silent"]
    rig.start()                                     # a deploy: not raised by it, and one open stays open
    assert rig.pa.tapout()["state"] == "ok" and rig.pa.health_alert() == {}
    assert list(rig.pa.health_alert(on=frozenset({"tapout:silent"}))) == ["tapout:silent"]
    rig.clock.t += HUB_STALE_S + 30
    assert titles(rig) == ["Tapout silent"]
    beat(rig, "a-2")
    assert rig.pa.health_alert(on=frozenset({"tapout:silent"})) == {}


def test_status_messages_that_fall_back_to_ntfy_keep_it_heard(rig):
    beat(rig, "a-1")
    rig.clock.t += HUB_STALE_S - 60
    rig.pa.status({"id": "s1", "time": rig.clock(), "title": "Tapout heartbeat", "message": "seq 2"})
    rig.clock.t += 120
    assert rig.pa.tapout()["state"] == "ok" and not rig.pa.health_alert()


def test_with_no_key_the_health_is_as_it_was(rig):
    rig.pa.status({"id": "s1", "time": rig.clock() - 3600, "title": "Tapout heartbeat", "message": "seq 1"})
    assert rig.pa.tapout()["state"] == "ok"
    beat(rig, "a-1")
    rig.clock.t += HUB_STALE_S + 30
    rig.pa.hub_key = lambda: None
    assert rig.pa.tapout()["state"] == "ok" and not rig.pa.health_alert()
    assert rig.pa.device_row()["why"] == "not set up" and rig.pa.device_view()["in_use"] is False


def test_a_key_the_device_never_used_changes_nothing(rig):
    rig.pa.status({"id": "s1", "time": rig.clock() - 3600, "title": "Tapout heartbeat", "message": "seq 1"})
    assert rig.pa.tapout()["state"] == "ok" and not rig.pa.health_alert()
    assert rig.pa.device_row()["state"] == "starting"


def test_only_armed_with_a_free_line_ends_a_detector_fault(rig):
    beat(rig, "a-1", status={"armed": False})
    assert rig.pa.tapout()["fault"] and "not armed" in rig.pa.tapout()["word"]
    assert titles(rig) == ["Tapout: Ring detector not armed"]
    rig.clock.t += 300
    rig.pa.hub_event(DEVICE, event(eid="a-2", type="heartbeat"))                  # says nothing about it
    rig.pa.status({"id": "s1", "time": rig.clock(), "title": "Tapout heartbeat", "message": "seq 1"})   # nor ntfy's
    assert rig.pa.fault()["code"] == "not_armed"
    beat(rig, "a-3", type="boot")                                                 # nor a restart
    assert rig.pa.fault()["code"] == "not_armed"
    rig.clock.t += 300
    beat(rig, "a-4", status={"line": "stuck"})
    assert rig.pa.fault()["code"] == "line_stuck"
    rig.clock.t += 300
    beat(rig, "a-5")
    assert rig.pa.fault() is None and rig.pa.tapout()["state"] == "ok"
    beat(rig, "a-6", ago=200, status={"armed": False})                            # an old one, retried late
    assert rig.pa.fault() is None


def test_fault_recovered_and_note_events(rig):
    beat(rig, "a-1", type="fault", code="page_failed", title="ALERT DELIVERY FAILED", text="made up")
    assert rig.pa.tapout()["word"].startswith("ALERT DELIVERY FAILED")
    rig.clock.t += 10
    beat(rig, "a-2", type="recovered", code="page_failed", title="Pages going again")
    assert rig.pa.fault() is None
    rig.clock.t += 10
    beat(rig, "a-3", type="fault", code="line_stuck")
    rig.clock.t += 10
    beat(rig, "a-4", type="recovered", code="line_stuck")
    assert rig.pa.fault() is None
    rig.clock.t += 10
    beat(rig, "a-5", type="note", title="Update installed")
    assert rig.pa.fault() is None and rig.pa.tapout()["state"] == "ok"
    rig.clock.t += 10
    beat(rig, "a-6", type="boot", code="restart_unexpected")
    assert "restarted unexpectedly" in rig.pa.tapout()["word"]


def test_the_health_survives_a_restart_and_revoke_forgets_it(rig):
    beat(rig, "a-1", status={"armed": False})
    rig.start()
    assert rig.pa.fault()["code"] == "not_armed" and rig.pa.device_view()["version"] == "9.9.9"
    assert rig.pa.hub_event(DEVICE, event(eid="a-1", type="heartbeat"))[0] is True
    rig.pa.hub_forget()
    assert rig.pa.hub_heard() is None and rig.pa.fault() is None


# -- the event -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("raw", [
    b"", b"not json", b"[]", b"null", b"[" * 4000, b'{"v":1,"id":"a","type":"ring","ago_s":NaN}',
    *(json.dumps(body(**kw)).encode() for kw in (
        {"eid": ""}, {"eid": "a" * 41}, {"eid": "a b"}, {"eid": 7}, {"type": "page"}, {"type": []}, {"ago_s": -1},
        {"ago_s": "1"}, {"ago_s": True}, {"at": "now"}, {"at": 0}, {"test": 1}, {"code": 3}, {"title": "x" * 201},
        {"text": "x" * 1401}, {"title": None}, {"status": []}, {"status": {"armed": 1}}, {"status": {"line": "busy"}},
        {"status": {"rssi": "-60"}}, {"status": {"ntfy": "maybe"}}, {"status": {"version": "x" * 41}})),
    json.dumps({**body(), "v": 2}).encode(), json.dumps({**body(), "v": True}).encode()])
def test_a_bad_event_is_refused(raw):
    with pytest.raises(tapout.BadEvent):
        tapout.parse_event(raw)


def test_unknown_fields_are_ignored_and_an_unknown_code_is_other():
    e = tapout.parse_event(json.dumps(body(code="new_thing", extra=1, status={"newer": [1], "armed": True})).encode())
    assert e["code"] == "other" and e["status"] == {"armed": True} and "extra" not in e


# -- the keys --------------------------------------------------------------------------------------------------------


def keys(tmp_path, clock=None):
    return tapout.TapoutKeys(MonitorDb(tmp_path / "hub.sqlite"), clock=clock or Clock(), log=lambda m: None)


def refused(reg, token):
    with pytest.raises(tapout.Refused) as e:
        reg.resolve(token)
    return e.value.reason


def test_the_table_is_made_by_the_first_add_and_only_a_hash_kept(tmp_path):
    reg = keys(tmp_path)
    assert reg.active_id() is None and reg.rows() == [] and refused(reg, "tp1.x." + "a" * 43) == "token_unknown"
    assert not reg.mdb.db.execute("SELECT 1 FROM sqlite_master WHERE name = 'tapout_keys'").fetchone()
    token = reg.add("tapout-hq", "Headquarters")
    assert reg.resolve(token) == "tapout-hq" == reg.active_id()
    assert token not in json.dumps(reg.rows()) and "hash" not in json.dumps(reg.panel())


def test_rotate_revoke_rename_delete(tmp_path):
    clock, forgot = Clock(), []
    reg = keys(tmp_path, clock)
    reg.on_revoke = lambda: forgot.append(1)
    old = reg.add("tapout-hq")
    with pytest.raises(tapout.TapoutError):
        reg.add("tapout-two")                                   # one device
    new = reg.rotate("tapout-hq")
    newer = reg.rotate("tapout-hq")                             # again before use: the device's old one stays
    assert reg.resolve(old) == reg.resolve(newer) == "tapout-hq" and refused(reg, new) == "token_unknown"
    reg.used("tapout-hq", old)
    assert reg.resolve(old)
    reg.used("tapout-hq", newer)
    assert refused(reg, old) == "token_unknown"
    third = reg.rotate("tapout-hq")
    clock.t += tapout.ROTATE_GRACE_S + 1
    assert refused(reg, newer) == "token_unknown" and reg.resolve(third)
    with pytest.raises(tapout.TapoutError):
        reg.delete("tapout-hq")
    reg.rename("tapout-hq", "Front desk")
    reg.revoke("tapout-hq")
    assert forgot == [1] and refused(reg, third) == "token_revoked" and reg.active_id() is None
    back = reg.rotate("tapout-hq")
    assert reg.resolve(back)
    reg.revoke("tapout-hq")
    reg.delete("tapout-hq")
    assert reg.rows() == [] and refused(reg, back) == "token_unknown"


# -- over HTTP -------------------------------------------------------------------------------------------------------


def http(url, method="GET", data=None, token=None):
    if isinstance(data, dict):
        data = json.dumps(data).encode()
    req = urllib.request.Request(url, method=method, data=data,
                                 headers={"Content-Type": "application/json",
                                          **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


class Fence:
    def __init__(self):
        self.leader = True

    def ok(self):
        return self.leader


def run_hub(tmp_path):
    return HubRun(hub_cfg(tmp_path, prealert_enabled=True))


@pytest.fixture
def hub(tmp_path):
    h = run_hub(tmp_path)
    yield h
    h.close()


def url(h, what="events"):
    return h.url + tapout.API + what


def test_the_routes_and_their_key(hub):
    reg = hub.app.cad.tapout
    assert not reg.mdb.db.execute("SELECT 1 FROM sqlite_master WHERE name = 'tapout_keys'").fetchone()
    assert http(url(hub, "hello"), token="tp1.a." + "a" * 43)[0] == 401
    token = reg.add("tapout-hq")
    assert http(url(hub, "hello"), token=token) == (200, {"ok": True, "device": "tapout-hq"})
    assert hub.app.prealert.hub_heard() is None                          # not counted as heard
    code, out = http(url(hub), "POST", body(), token)
    pid = hub.app.cad.store.one("SELECT id FROM prealerts")["id"]
    assert (code, out) == (200, {"ok": True, "id": "boot1-1", "duplicate": False, "prealert": pid})
    assert http(url(hub), "POST", body(), token)[1]["duplicate"] is True
    assert http(url(hub), "POST", body("boot1-2", "heartbeat"), token)[1]["prealert"] is None
    assert http(url(hub), "POST", b"{", token)[0] == 400
    assert http(url(hub), "POST", body("big", text="x" * 5000), token)[0] == 413
    assert http(url(hub), "GET", token=token)[0] == 404 and http(url(hub, "other"), token=token)[0] == 404
    assert hub.app.cad.store.one("SELECT COUNT(*) AS n FROM prealerts")["n"] == 1
    rows = [r for r in hub.app.health.feeds() if r["key"] == "tapout"]
    assert rows[0]["state"] == "ok"
    reg.revoke("tapout-hq")
    assert http(url(hub), "POST", body("boot1-3"), token) == (401, {
        "error": tapout.REASONS["token_revoked"], "reason": "token_revoked"})
    assert [r for r in hub.app.health.feeds() if r["key"] == "tapout"][0]["why"] == "not set up"


def test_no_other_token_opens_tapout_and_tapouts_opens_nothing_else(hub):
    token = hub.app.cad.tapout.add("tapout-hq")
    worker = WorkerRegistry(hub.app.mdb, log=lambda m: None).add("gpu-1")
    from sizeup.cloud.health import status_token
    for other in (STATION_TOKEN, status_token(STATION_TOKEN), worker, None):
        assert http(url(hub, "hello"), token=other)[0] == 401
        assert http(url(hub), "POST", body(), other)[0] == 401
    for path in ("/api/station/hello", "/api/station/status", "/api/station/stt/hello", "/api/station/jobs",
                 "/api/station/stt/jobs/0123456789abcdef/audio"):
        assert http(hub.url + path, token=token)[0] == 401, path
    for path in ("/api/station/events", "/api/station/state", "/api/station/logs", "/api/station/stt/claim"):
        assert http(hub.url + path, "POST", {}, token)[0] == 401, path
    assert hub.app.cad.store.one("SELECT COUNT(*) AS n FROM prealerts")["n"] == 0


def test_a_tapout_key_is_no_station_anywhere(hub):
    reg = hub.app.hub.stations
    before = (reg.rows(), reg.primary_id(), sorted(hub.app.hub.stations_view()), reg.others())
    token = hub.app.cad.tapout.add("tapout-hq")
    for i, kind in enumerate(("ring", "heartbeat", "boot", "fault")):
        assert http(url(hub), "POST", body(f"b-{i}", kind, status={"version": "9.9.9"}), token)[0] == 200
    assert (reg.rows(), reg.primary_id(), sorted(hub.app.hub.stations_view()), reg.others()) == before
    assert hub.app.hub.connected() is False and hub.app.hub.last_seen is None and hub.app.hub.status is None
    m = hub.app.health.model(hub.app.health.clock())
    assert m["station"]["connected"] is False and m["reported"] is False


def test_refused_attempts_are_limited_but_the_key_is_always_served(hub):
    token = hub.app.cad.tapout.add("tapout-hq")
    codes = [http(url(hub, "hello"), token="tp1.x." + "b" * 43)[0] for _ in range(30)]
    assert codes[0] == 401 and codes[-1] == 429
    assert http(url(hub, "hello"), token=token)[0] == 200


def test_a_standby_answers_503_and_the_leader_takes_the_same_event(tmp_path):
    old = run_hub(tmp_path)
    try:
        token = old.app.cad.tapout.add("tapout-hq")
        fence = old.app.fence = Fence()
        fence.leader = False
        assert http(url(old), "POST", body(), token)[0] == 503
    finally:
        old.close()
    new = run_hub(tmp_path)
    try:
        assert http(url(new), "POST", body(), token)[1]["duplicate"] is False
        assert new.app.cad.store.one("SELECT COUNT(*) AS n FROM prealerts")["n"] == 1
    finally:
        new.close()


def test_a_lease_lost_between_the_commit_and_the_answer_is_no_200(tmp_path):
    old = run_hub(tmp_path)
    try:
        token = old.app.cad.tapout.add("tapout-hq")
        fence = old.app.fence = Fence()
        real = old.app.prealert.hub_event

        def lose(*a):
            out = real(*a)
            fence.leader = False
            return out
        old.app.prealert.hub_event = lose
        assert http(url(old), "POST", body(), token)[0] == 503
    finally:
        old.close()
    new = run_hub(tmp_path)
    try:
        assert http(url(new), "POST", body(ago_s=12), token)[1]["duplicate"] is True
        assert new.app.cad.store.one("SELECT COUNT(*) AS n FROM prealerts")["n"] == 1
    finally:
        new.close()


def test_a_detector_fault_reaches_station_health(hub):
    token = hub.app.cad.tapout.add("tapout-hq")
    assert http(url(hub), "POST", body("a-1", "heartbeat", status={"armed": False}), token)[0] == 200
    hub.app.health.tick()
    assert hub.app.health.active["tapout:detector"]["title"] == "Tapout: Ring detector not armed"
    assert http(url(hub), "POST", body("a-2", "heartbeat", ago_s=0, status={"armed": True, "line": "idle"}), token)[0] == 200
    hub.app.health.tick()
    assert "tapout:detector" not in hub.app.health.active


# -- the admin's -----------------------------------------------------------------------------------------------------


class Who:
    def __init__(self, email):
        self.email = email
        self.person = True


def test_only_a_platform_admin_reads_and_changes_the_key(tmp_path):
    cad = make_cad(tmp_path)
    people(cad)
    cad.tapout = keys(tmp_path)
    api = CadApi(cad)
    add = json.dumps({"action": "add", "id": "tapout-hq"}).encode()
    for who in (None, Who(JORDAN)):
        assert api.get("/api/cad/tapout", "", who)[0] == 403
        assert api.post("/api/cad/tapout", add, who)[0] == 403
    assert cad.tapout.rows() == []
    code, out = api.post("/api/cad/tapout", add, Who(CASEY))[:2]
    token = json.loads(out)["token"]
    assert code == 200 and cad.tapout.resolve(token) == "tapout-hq"
    code, out = api.get("/api/cad/tapout", "", Who(CASEY))[:2]
    assert code == 200 and token not in out.decode() and json.loads(out)["keys"][0]["id"] == "tapout-hq"
    audit = json.dumps(cad.store.q("SELECT * FROM settings_audit"))
    assert "tapout/tapout-hq" in audit and token not in audit


# -- the firmware's own JSON -----------------------------------------------------------------------------------------

# Made once by the firmware's hubBuildJson (tapout repository, hub_core.h), with made-up values: boot, heartbeat,
# restart report, crash report, heartbeat, ring, test ring, asked restart, detector fault, its recovery.
FIRMWARE = (Path(__file__).parent / "fixtures" / "tapout_firmware_events.jsonl").read_bytes().splitlines()
RANG = 1798657401                                       # 2026-12-30 14:03:21 EST, the ring's `at`


def test_the_hub_takes_every_event_the_firmware_builds(rig):
    boot, beat1, report, crash, beat2, ring, test_ring, asked, stuck, clear = [tapout.parse_event(x) for x in FIRMWARE]
    assert len(report["text"]) > 1000 and ring["at"] == RANG and boot["at"] is None

    def send(ev):
        rig.clock.t += 1
        return rig.pa.hub_event(DEVICE, ev)

    rig.clock.t = RANG - 1000
    rig.start()
    send(boot)
    send(beat1)
    assert rig.pa.tapout()["state"] == "ok" and not rig.pa.health_alert()
    send(report)
    assert rig.pa.tapout()["word"].startswith("restarted unexpectedly")
    send(crash)
    assert rig.pa.health_alert()
    rig.clock.t += 300
    send(beat2)                                                     # ends both, as today
    assert rig.pa.tapout()["state"] == "ok" and not rig.pa.health_alert() and rig.pa.fault() is None
    rig.clock.t = RANG + 2
    send(ring)
    send(test_ring)
    send(asked)
    assert rig.pa.fault() is None
    send(stuck)
    assert rig.pa.fault()["code"] == "line_stuck"
    send(clear)
    assert rig.pa.fault() is None
    assert [r["test"] for r in rig.rows()] == [0, 1]


def test_the_answer_is_what_the_firmware_counts(hub):
    """hubAnswerOk: "ok": true and the event's own id as a string, for a duplicate too."""
    token = hub.app.cad.tapout.add("tapout-hq")
    for raw in FIRMWARE:
        for duplicate in (False, True):
            code, out = http(url(hub), "POST", raw, token)
            assert (code, out["ok"], out["id"], out["duplicate"]) == (200, True, json.loads(raw)["id"], duplicate)


@pytest.mark.parametrize("first", ["hub", "ntfy"])
def test_a_ring_sent_again_under_a_new_id_after_a_restart_is_the_same_ring(rig, first):
    t = int(rig.clock())
    (rig.hub if first == "hub" else rig.ntfy)(t)
    rig.clock.t += 2
    (rig.ntfy if first == "hub" else rig.hub)(t)
    rig.clock.t += 150                                  # past the 2 min a device still sends a ring (it drops older ones)
    rig.start()
    _, (dup, pid) = rig.hub(t + 2, eid="after-restart-1")
    rig.ntfy(t, mid="n-again")
    assert dup is True and pid == rig.rows()[0]["id"]
    rig.one()


def test_without_a_key_two_ntfy_messages_are_two_as_before(rig):
    rig.pa.hub_key = lambda: None
    t = int(rig.clock())
    rig.ntfy(t)
    rig.ntfy(t)
    assert len(rig.rows()) == 2


def test_an_ntfy_heartbeat_does_not_bring_back_the_long_window_or_a_second_last_heard(rig):
    beat(rig, "a-1")
    rig.clock.t += 600
    rig.pa.status({"id": "s1", "time": rig.clock(), "title": "Tapout heartbeat", "message": "seq 1"})
    assert rig.pa.device_view()["heard_at"] == rig.clock() and rig.pa.tapout()["at"] == rig.clock()
    rig.clock.t += HUB_STALE_S + 30
    assert titles(rig) == ["Tapout silent"] and rig.pa.tapout()["state"] == "warn"


def test_a_device_whose_clock_stands_still_never_hides_a_later_call(rig):
    """Two calls 20 minutes apart that name the same time (a wrong clock) are two calls."""
    named = int(rig.clock())
    rig.pa.hub_event(DEVICE, event(eid="b-1", ago_s=0.5, at=named))
    rig.look()
    rig.clock.t += 1200
    rig.pa.hub_event(DEVICE, event(eid="b-2", ago_s=0.5, at=named))
    rig.look()
    assert (len(rig.rows()), len(rig.alerts())) == (2, 2)


def test_a_ring_by_ntfy_never_waits_for_the_key_database(rig):
    """The key is in another database: reading it under the CAD's lock would hold up the pre-alert and every page."""
    rig.hub(eid="b-0")
    rig.clock.t += 60
    def busy():
        raise AssertionError("the key was read")
    rig.pa.hub_key, rig.pa.on_change = busy, lambda: None
    assert rig.pa.ring(rig.ntfy_msg(rig.clock())) is not None
    assert len(rig.rows()) == 2
