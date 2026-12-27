"""How fast alerts reach the phone (#1431, docs/mobile-api.md section 4.3): the log of sends, what a phone may report of
them, what is kept and Health. The hub over HTTP at the end. Invented people and addresses."""
from __future__ import annotations

import json
import sqlite3
import time

import pytest

from sizeup.config import ConfigError, _mobile_with_env
from sizeup.fence import FencedWrite
from sizeup.push import sns, store as store_mod
from tests import test_api_v1_push_signin as push_signin
from tests.test_api_v1_auth import CASEY, RIVA, http
from tests.test_push import Hub, SignIn, mayday, no_street_lists, raw  # noqa: F401

DAY = 86400.0
ADDRESS = "12 Example St"


class Versioned(SignIn):
    def app_version(self, device_id):
        return "1.4.0"


class Timed(Hub):
    def __init__(self, path, **kw):
        kw.setdefault("timing", lambda: True)
        super().__init__(path, signin=Versioned(), **kw)

    def sends(self):
        return self.svc.store.q("SELECT * FROM push_sends ORDER BY device_id, sent_at") \
            if self.svc.store.has("push_sends") else []

    def kept(self):
        return self.svc.store.q("SELECT * FROM push_times ORDER BY rowid") if self.svc.store.has("push_times") else []

    def send(self, address=ADDRESS):
        """A call, sent: what the last phone's payload said of it."""
        self.call(address=address)
        self.tick()
        return self.sns.sent[-1][1]["sizeup"]

    def report(self, info, received=1.0, delivered=None, device="d1", offset=0.0, **change):
        """Times in seconds after sent_at, on the phone's clock (the hub's plus offset)."""
        at = info.get("sent_at", 0.0)
        item = {"push_id": info["id"], "rev": info["rev"], "sent_at": at,
                "received_at": None if received is None else at + offset + received,
                "delivered_at": None if delivered is None else at + offset + delivered, **change}
        self.svc.take_times(device, offset, [item])


@pytest.fixture
def hub(tmp_path):
    h = Timed(tmp_path)
    h.phone()
    return h


# -- the log of sends ---------------------------------------------------------------------------------------------

def test_a_send_sns_took_is_one_row_as_sent(hub):
    info = hub.send()
    [row] = hub.sends()
    assert (row["device_id"], row["push_id"], row["rev"], row["sent_at"]) == ("d1", info["id"], info["rev"], info["sent_at"])
    assert (row["kind"], row["level"], row["drill"], row["test"], row["counted"]) == ("dispatch", "critical", 0, 0, 0)


def test_the_level_is_the_one_sent(tmp_path):
    h = Timed(tmp_path, critical_on=False)
    h.phone()
    h.send()
    assert [r["level"] for r in h.sends()] == ["time-sensitive"]


@pytest.mark.parametrize("error, logged", [
    (sns.SnsError("no answer", "Network"), 1), (sns.SnsError("busy", "InternalError", 500), 1),
    (sns.SnsError("garbled", "BadAnswer"), 1), (sns.SnsError("no", "EndpointDisabled", 400), 0),
    (sns.SnsError("no", "InvalidParameter", 400), 0), (sns.SnsError("slow", "Throttling", 400), 0)],
    ids=["network", "5xx", "bad-answer", "disabled", "message", "throttled"])
def test_only_a_send_that_may_have_arrived_is_logged(hub, error, logged):
    hub.sns.fail = [error]
    hub.call()
    hub.tick()
    assert hub.sns.sent == [] and len(hub.sends()) == logged


def test_a_retry_after_an_unknown_outcome_is_its_own_row_and_both_can_be_reported(hub):
    hub.sns.fail = [sns.SnsError("no answer", "Network")]
    hub.call()
    hub.tick()
    hub.tick(5)
    first, second = hub.sends()
    info = hub.sns.sent[0][1]["sizeup"]
    assert first["sent_at"] < second["sent_at"] == info["sent_at"]
    assert (first["rev"], second["rev"]) == (1, 2) == (1, info["rev"])   # (it may have had the first: a newer rev)
    hub.report({"id": first["push_id"], "rev": first["rev"], "sent_at": first["sent_at"]})
    hub.report(info)
    assert len(hub.kept()) == 2


def test_nothing_is_logged_with_the_flag_off(tmp_path):
    h = Timed(tmp_path, timing=lambda: False)
    h.phone()
    h.send()
    assert h.sends() == [] and h.svc.time_rows() == []


@pytest.mark.parametrize("error", [sqlite3.OperationalError("database is locked"), TimeoutError("busy"),
                                   FencedWrite("not the leader"), RuntimeError("anything")])
def test_a_log_that_cannot_be_written_never_touches_a_send(hub, monkeypatch, error):
    def broken(*a, **kw):
        raise error
    monkeypatch.setattr(hub.svc.store, "run_briefly", broken)
    hub.send()
    for _ in range(3):
        hub.tick(10)
    assert len(hub.sns.sent) == 1 and [r["state"] for r in hub.rows()] == ["accepted"] and hub.sends() == []
    assert any("send not logged" in m for m in hub.logs)


def test_the_log_is_kept_two_days_and_the_times_thirty(hub):
    hub.report(hub.send())
    hub.tick(2 * DAY - 7200)
    assert len(hub.sends()) == 1
    hub.tick(10800)
    assert hub.sends() == [] and len(hub.kept()) == 1
    hub.svc.unregister("d1")                       # (they age with no phone registered too)
    hub.tick(27 * DAY)
    assert len(hub.kept()) == 1
    hub.tick(2 * DAY)
    assert hub.kept() == []


def test_unregistering_takes_the_phones_rows_and_no_others(hub):
    hub.phone("d2")
    hub.send()
    assert [r["device_id"] for r in hub.sends()] == ["d1", "d2"]
    hub.svc.unregister("d1")
    assert [r["device_id"] for r in hub.sends()] == ["d2"]


def test_a_phone_unregistered_while_its_send_was_on_the_wire_gets_no_row(hub):
    hub.sns.during = lambda: hub.svc.unregister("d1")
    hub.send()
    assert hub.sends() == []


def test_a_token_that_moved_takes_the_old_owners_rows(hub):
    hub.send()
    hub.sns.create_endpoint = lambda app, token, user="": hub.svc.store.one("SELECT endpoint FROM push_phones")["endpoint"]
    hub.phone("d2")
    assert hub.sends() == []


# -- what a phone reports -------------------------------------------------------------------------------------------

def test_the_times_are_kept_with_the_phones_clock_taken_off(hub):
    info = hub.send()
    hub.report(info, received=1.5, delivered=0.75, offset=-42.0)
    [row] = hub.kept()
    assert row == {"kind": "dispatch", "level": "critical", "app_version": "1.4.0", "sent_at": int(info["sent_at"]),
                   "received_s": 1.5, "delivered_s": 0.75}


@pytest.mark.parametrize("received, delivered, kept", [
    (-2.0, None, (0.0, None)), (-0.5, 0.0, (0.0, 0.0)), (None, 3600.0, (None, 3600.0)), (-2.01, None, None),
    (3600.01, None, None), (None, None, None), (1.0, -3.0, None), (4000.0, 1.0, None)],
    ids=["slack", "early", "an-hour", "too-early", "too-late", "neither", "one-too-early", "one-too-late"])
def test_a_time_that_makes_no_sense_drops_the_item(hub, received, delivered, kept):
    hub.report(hub.send(), received=received, delivered=delivered)
    assert [(r["received_s"], r["delivered_s"]) for r in hub.kept()] == ([kept] if kept else [])


def test_sent_at_is_found_to_the_millisecond(hub):
    info = hub.send()
    for wrong in ({"sent_at": info["sent_at"] + 0.001}, {"sent_at": info["sent_at"] - 0.001},
                  {"rev": info["rev"] + 1}, {"push_id": "dispatch:999"}):
        hub.report(info, **wrong)
    assert hub.kept() == []
    hub.report(info, sent_at=info["sent_at"] + 0.0001)
    assert len(hub.kept()) == 1


def test_a_phone_cannot_report_another_phones_send(hub):
    hub.phone("d2")
    hub.send()
    # (the hub's clock here stands still: the second phone's row is moved, so only the phone tells them apart)
    hub.svc.store.run("UPDATE push_sends SET sent_at = sent_at + 1 WHERE device_id = 'd2'")
    mine, theirs = (p["sizeup"] for _, p, _ in sorted(hub.sns.sent, key=lambda s: s[0]))
    theirs = {**theirs, "sent_at": theirs["sent_at"] + 1}
    hub.report(theirs, device="d1")
    hub.report(mine, device="d3")
    assert hub.kept() == []
    hub.report(theirs, device="d2")
    assert len(hub.kept()) == 1


def test_each_send_counts_once_also_after_a_restart(hub):
    info = hub.send()
    hub.report(info, received=1.0)
    hub.report(info, received=1.0, delivered=2.0)
    hub.svc.store.close()
    hub.svc = hub.make()
    hub.report(info)
    assert len(hub.kept()) == 1


def test_a_restart_between_the_send_and_the_report_loses_nothing(hub):
    info = hub.send()
    hub.svc.store.close()
    hub.svc = hub.make()
    hub.report(info)
    assert len(hub.kept()) == 1


def test_a_drill_and_a_test_are_not_kept(hub):
    mayday(hub)
    raw(hub, "UPDATE alarms SET drill = 1")
    hub.tick()
    drill = hub.sns.sent[-1][1]["sizeup"]
    hub.svc.send_test("12345678", "d1", "pat@example.org", "ordinary")
    hub.tick()
    test = hub.sns.sent[-1][1]["sizeup"]
    assert sorted((r["drill"], r["test"]) for r in hub.sends()) == [(0, 1), (1, 0)]
    hub.report(drill)
    hub.report(test)
    assert hub.kept() == []


def test_what_is_kept_names_nobody_and_no_call(hub):
    info = hub.send()
    hub.report(info, delivered=2.0)
    columns = [r["name"] for r in hub.svc.store.q("PRAGMA table_info(push_times)")]
    assert columns == ["kind", "level", "app_version", "sent_at", "received_s", "delivered_s"]
    [row] = hub.kept()
    text = json.dumps(row).lower()
    for secret in ("pat@", "example", "d1", info["id"].lower(), ADDRESS.lower(), "stru", "jordan", "endpoint", "arn:"):
        assert secret not in text, secret
    assert row["sent_at"] == int(info["sent_at"])                # (not the millisecond the short log is matched by)


# -- a database from before -------------------------------------------------------------------------------------

def test_a_database_with_todays_tables_gains_the_new_ones(tmp_path):
    old = sqlite3.connect(tmp_path / "hub.sqlite")
    for stmt in store_mod.SCHEMA:
        if "push_sends" not in stmt and "push_times" not in stmt:
            old.execute(stmt)
    old.commit()
    old.close()
    h = Timed(tmp_path)
    assert h.svc.store.q("SELECT * FROM push_phones") == []          # a read first: it finds the old tables
    assert h.svc.time_rows() == [] and not h.svc.store.has("push_times")
    h.svc.take_times("d1", 0.0, [{"push_id": "x", "rev": 1, "sent_at": 1.0, "received_at": 2.0, "delivered_at": None}])
    assert not h.svc.store.has("push_sends")                          # (a report of nothing creates nothing)
    h.phone()
    h.report(h.send())
    assert len(h.sends()) == 1 and len(h.kept()) == 1


# -- Health -----------------------------------------------------------------------------------------------------------

def test_health_says_median_and_slowest_per_kind_for_seven_days(hub):
    assert hub.svc.time_rows() == []
    for n, (received, delivered) in enumerate([(1.0, None), (2.0, 4.0), (9.0, None)]):
        hub.report(hub.send(f"{20 + n} Example St"), received=received, delivered=delivered)
    [row] = hub.svc.time_rows()
    assert row["label"] == "Alert time: dispatch" and row["state"] == "ok" and row["title"]
    assert row["why"] == "received 2.0 / 9.0 s (3) · delivered 4.0 / 4.0 s (1)"
    hub.clock.t += 7 * DAY + 60
    assert hub.svc.time_rows() == []


def test_health_shows_nothing_with_the_flag_off(hub):
    hub.report(hub.send())
    hub.svc.timing = lambda: False
    assert hub.svc.time_rows() == []


@pytest.mark.parametrize("features, ok", [(["alert_times"], False), (["auth", "alert_times"], False),
                                          (["auth", "push", "alert_times"], True)])
def test_the_flag_needs_push_and_auth(features, ok):
    data = {"mobile": {"enabled": True, "features": features}}
    if ok:
        assert _mobile_with_env(data, "all", False)["mobile_features"] == tuple(features)
    else:
        with pytest.raises(ConfigError):
            _mobile_with_env(data, "all", False)


# -- over HTTP ------------------------------------------------------------------------------------------------------

class Served(push_signin.Hub):
    def __init__(self, tmp_path, monkeypatch, features=("auth", "push", "alert_times")):
        real = push_signin.hub_cfg
        monkeypatch.setattr(push_signin, "hub_cfg",
                            lambda path, **kw: real(path, **{**kw, "mobile_features": features}))
        super().__init__(tmp_path, monkeypatch)

    def times(self, tok, items, offset=0.0, **more):
        return self.put(tok, {"clock_offset": offset, "items": items, **more})

    def put(self, tok, body):
        s, _, got = http(self.url, "/api/v1/me/alert-times", "PUT", {"Authorization": f"Bearer {tok['access_token']}"},
                         json.dumps(body).encode())
        return s, json.loads(got) if got else None

    def kept(self):
        store = self.push.store
        return store.q("SELECT * FROM push_times") if store.has("push_times") else []


@pytest.fixture
def served(tmp_path, monkeypatch):
    h = Served(tmp_path, monkeypatch)
    yield h
    h.stop()


def _item(payload, **kw):
    info = payload["sizeup"]
    return {"push_id": info["id"], "rev": info["rev"], "sent_at": info["sent_at"],
            "received_at": info["sent_at"] + 1.25, "delivered_at": None, **kw}


def _settled(hub):
    """The log is written after the send is recorded: wait for it."""
    end = time.monotonic() + 60
    while not (hub.push.store.has("push_sends") and hub.push.store.q("SELECT 1 FROM push_sends")):
        assert time.monotonic() < end
        time.sleep(0.02)


def test_a_phone_is_sent_an_alert_and_says_when_it_came(served):
    casey, riva = served.sign_in(CASEY), served.sign_in(RIVA)
    assert served.register(casey)[0] == 200
    assert served.ring() == 1
    _settled(served)
    item = _item(served.sns.sent[0][1])
    assert served.times(riva, [item]) == (204, None) and served.kept() == []        # not her phone's send
    assert served.times(casey, [item]) == (204, None)
    [row] = served.kept()
    assert (row["app_version"], row["received_s"], row["delivered_s"]) == ("1.2.0", 1.25, None)
    assert served.times(casey, [item]) == (204, None) and len(served.kept()) == 1
    rows = {r["label"]: r.get("why") for r in served.app.health.feeds()}             # Health's row, from the wiring
    assert rows["Alert time: dispatch"] == "received 1.2 / 1.2 s (1)"


def test_a_body_that_is_not_the_schemas_is_a_400_and_the_longest_fits(served):
    tok = served.sign_in()
    good = {"push_id": "x" * 64, "rev": 10, "sent_at": 1800000000.123, "received_at": 1800000001.1234567,
            "delivered_at": 1800000001.1234567}
    assert served.times(tok, [good] * 20, offset=-1234.5678) == (204, None)
    for body in ({"clock_offset": 0, "items": []}, {"clock_offset": 0, "items": [good] * 21},
                 {"clock_offset": None, "items": [good]}, {"items": [good]},
                 {"clock_offset": 0, "items": [{**good, "incident": "412"}]},
                 {"clock_offset": 0, "items": [{**good, "rev": 0}]},
                 {"clock_offset": 0, "items": [{**good, "sent_at": float("nan")}]},
                 {"clock_offset": 0, "items": [{**good, "push_id": "\ud800"}]}):
        s, out = served.put(tok, body)
        assert s == 400 and out["error"]["code"] == "bad_request", body


def test_no_token_is_a_401(served):
    assert served.put({"access_token": "nope"}, {"clock_offset": 0, "items": []})[0] == 401


@pytest.mark.parametrize("how, code", [("draining", "updating"), ("fenced", "updating")])
def test_a_hub_handing_over_answers_as_for_other_writes(served, how, code):
    tok = served.sign_in()
    served.register(tok)
    served.ring()
    _settled(served)
    item = _item(served.sns.sent[0][1])
    if how == "draining":
        served.server.gate.draining.set()
    else:
        served.push.store._may_write = lambda: False
    s, out = served.times(tok, [item])
    assert s == 503 and out["error"]["code"] == code, out
    served.server.gate.draining.clear()


def test_with_the_flag_off_the_path_is_not_there(tmp_path, monkeypatch):
    h = Served(tmp_path, monkeypatch, features=("auth", "push"))
    try:
        tok = h.sign_in()
        s, out = h.times(tok, [])
        assert s == 404 and out["error"]["code"] == "not_found"
        assert h.api("GET", "/api/v1/meta", tok)[1]["features"]["alert_times"] is False
    finally:
        h.stop()
