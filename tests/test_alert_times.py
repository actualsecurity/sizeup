"""How fast alerts reach the phone (#1431, docs/mobile-api.md section 4.3): the log of sends, what a phone may report of
them, what is kept and Health. The hub over HTTP at the end. Invented people and addresses."""
from __future__ import annotations

import json
import sqlite3
import threading
import time

import pytest

from sizeup.config import ConfigError, _mobile_with_env
from sizeup.fence import FencedWrite
from sizeup.push import service, sns, store as store_mod
from tests import test_api_v1_push_signin as push_signin
from tests.test_api_v1_auth import CASEY, RIVA, http
from tests.test_push import Hub, SignIn, airport, card_of, intel, mayday, no_street_lists, raw, squawk  # noqa: F401
from tests.test_push_wake import _ring

DAY = 86400.0
MIDNIGHT = 1_799_971_200                             # of the test clock's first day (test_push T0)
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

    def times(self):
        """(received_s, delivered_s) of each kept row."""
        return sorted(((r["received_s"], r["delivered_s"]) for r in self.kept()), key=str)

    def kept(self):
        return self.svc.store.q("SELECT * FROM push_times") if self.svc.store.has("push_times") else []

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
    assert (row["kind"], row["level"], row["drill"], row["test"], row["kept"]) == ("dispatch", "critical", 0, 0, None)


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


def test_a_log_function_that_raises_never_sends_again(hub, monkeypatch):
    def broken(*a, **kw):
        raise OSError("disk full")
    monkeypatch.setattr(hub.svc.store, "run_briefly", broken)
    hub.svc.log = broken
    hub.send()
    for _ in range(3):
        hub.tick(10)
    assert len(hub.sns.sent) == 1 and [r["state"] for r in hub.rows()] == ["accepted"]


def test_the_log_is_written_once_the_slot_is_free(hub, monkeypatch):
    busy, run = [], hub.svc.store.run_briefly

    def seen(sql, *a, **kw):
        if "push_sends" in sql:
            busy.append(dict(hub.svc._busy))
        return run(sql, *a, **kw)
    monkeypatch.setattr(hub.svc.store, "run_briefly", seen)
    hub.send()
    assert busy == [{}] and len(hub.sends()) == 1


def test_a_prune_that_fails_stops_no_send_and_is_tried_again(hub, monkeypatch):
    hub.send()
    run = hub.svc.store.run_briefly

    def broken(sql, *a, **kw):
        if sql.startswith("DELETE"):
            raise sqlite3.OperationalError("database is locked")
        return run(sql, *a, **kw)
    monkeypatch.setattr(hub.svc.store, "run_briefly", broken)
    hub.clock.t += 3 * DAY
    hub.send("14 Example St")
    assert len(hub.sns.sent) == 2 and len(hub.sends()) == 2
    monkeypatch.setattr(hub.svc.store, "run_briefly", run)
    hub.tick(61)
    assert len(hub.sends()) == 1


def test_a_prune_that_finds_the_file_locked_leaves_the_alerts_health_row_ok(hub):
    hub.report(hub.send())
    hub.clock.t += 31 * DAY
    assert hub.svc.health_row()["state"] == "ok"
    other = sqlite3.connect(hub.path / "hub.sqlite", isolation_level=None)
    try:
        other.execute("BEGIN IMMEDIATE")
        hub.svc._prune_times()
    finally:
        other.close()
    assert any("push: prune: OperationalError" in m for m in hub.logs)
    assert hub.svc.health_row()["state"] == "ok" and len(hub.sends()) == 1


def test_old_rows_go_with_push_switched_off_and_only_where_the_hub_may_write(hub):
    hub.report(hub.send())
    hub.svc.active = lambda: False
    hub.leader = False
    hub.tick(31 * DAY)
    assert len(hub.sends()) == 1 and len(hub.kept()) == 1
    hub.leader = True
    hub.tick(3700)
    assert hub.sends() == [] and hub.kept() == []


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
    assert row.pop("id") > 0
    assert row == {"kind": "dispatch", "level": "critical", "app_version": "1.4.0", "day": MIDNIGHT,
                   "received_s": 1.5, "delivered_s": 0.75, "received_by": "wake"}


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


@pytest.mark.parametrize("first, later", [((1.5, None), (None, 2.5)), ((None, 2.5), (1.5, None))],
                         ids=["received-first", "delivered-first"])
def test_a_later_report_fills_in_the_missing_time_and_the_send_counts_once(hub, first, later):
    info = hub.send()
    hub.report(info, *first)
    hub.report(info, *later)
    assert hub.times() == [(1.5, 2.5)]


def test_a_later_report_never_overwrites_and_the_version_stays_the_firsts(hub):
    info = hub.send()
    hub.report(info, received=1.5)
    hub.svc.signin.app_version = lambda device: "9.9.9"
    hub.report(info, received=30.0, delivered=2.5)
    hub.report(info, received=40.0, delivered=50.0)
    [row] = hub.kept()
    assert (row["received_s"], row["delivered_s"], row["app_version"]) == (1.5, 2.5, "1.4.0")


def test_a_later_item_with_a_senseless_time_is_dropped_whole(hub):
    info = hub.send()
    hub.report(info, received=1.5)
    hub.report(info, received=-60.0, delivered=2.5)
    assert hub.times() == [(1.5, None)]


def test_a_time_is_filled_in_after_a_restart(hub):
    info = hub.send()
    hub.report(info, received=1.5)
    hub.svc.store.close()
    hub.svc = hub.make()
    hub.report(info, received=None, delivered=2.5)
    assert hub.times() == [(1.5, 2.5)]


@pytest.mark.parametrize("gone", ["unregistered", "pruned"])
def test_nothing_is_added_once_the_log_row_is_gone(hub, gone):
    info = hub.send()
    hub.report(info, received=1.5)
    if gone == "unregistered":
        hub.svc.unregister("d1")
    else:
        hub.tick(2 * DAY + 3700)
    hub.report(info, received=None, delivered=2.5)
    assert hub.sends() == [] and hub.times() == [(1.5, None)]


def test_two_reports_at_once_are_one_row_with_both(hub, monkeypatch):
    monkeypatch.setattr(service, "TIMES_WAIT_S", 60.0)
    info = hub.send()
    for _ in range(20):
        hub.svc.store.run("UPDATE push_sends SET kept = NULL")
        hub.svc.store.run("DELETE FROM push_times")
        go = threading.Barrier(2)

        def report(*times):
            go.wait(60)
            hub.report(info, *times)
        both = [threading.Thread(target=report, args=a) for a in ((1.5, None), (None, 2.5))]
        for t in both:
            t.start()
        for t in both:
            t.join(60)
        assert hub.times() == [(1.5, 2.5)]


def test_a_locked_database_is_a_503_to_try_again(hub):
    info = hub.send()
    other = sqlite3.connect(hub.path / "hub.sqlite", isolation_level=None)
    try:
        other.execute("BEGIN IMMEDIATE")
        with pytest.raises(service.PushError) as e:
            hub.report(info)
        assert (e.value.status, e.value.code, e.value.retry_after) == (503, "busy", 1)
    finally:
        other.close()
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


def _values(path):
    """Every value in every table of the file but push_times."""
    db = sqlite3.connect(path)
    try:
        tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name != 'push_times'")]
        return [v for t in tables for row in db.execute(f'SELECT * FROM "{t}"') for v in row]
    finally:
        db.close()


def test_what_is_kept_matches_no_call_alert_or_phone_once_the_log_is_gone(hub):
    hub.phone("d2")
    for n in range(3):
        info = hub.send(f"{20 + n} Example St")
        hub.report(info, received=1.234, delivered=2.345)
    columns = [r["name"] for r in hub.svc.store.q("PRAGMA table_info(push_times)")]
    assert columns == ["id", "kind", "level", "app_version", "day", "received_s", "delivered_s", "received_by"]
    assert len(hub.kept()) == 3
    hub.tick(2 * DAY + 3700)
    assert hub.sends() == []
    others = _values(hub.path / "hub.sqlite") + _values(hub.path / "cad.sqlite")
    numbers = [v for v in others if isinstance(v, (int, float))]
    text = " ".join(str(v) for v in others)
    assert numbers and "Example St" in text                                  # (there is something to match against)
    ids = [r["id"] for r in hub.kept()]
    assert len(set(ids)) == 3
    for row in hub.kept():
        assert row["day"] == MIDNIGHT and row["app_version"] == "1.4.0"
        assert not [v for v in numbers if abs(v - row["day"]) < 3600]        # no time of a call, an alert or a sound
        for mine in (row["id"], row["received_s"], row["delivered_s"]):
            assert mine not in numbers and str(mine) not in text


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


# -- on screen as it came, or woken (#1764) ------------------------------------------------------------------------------

@pytest.mark.parametrize("reports, kept", [
    ([(9.0, None)], (9.0, "wake")), ([(9.0, "wake")], (9.0, "wake")), ([(0.5, "screen")], (0.5, "screen")),
    ([(9.0, "wake"), (0.5, "screen")], (0.5, "screen")), ([(0.5, "screen"), (9.0, "wake")], (0.5, "screen")),
    ([(0.5, "screen"), (0.7, "screen")], (0.5, "screen")), ([(0.5, "screen"), (None, None)], (0.5, "screen")),
    ([(None, None), (0.5, "screen")], (0.5, "screen")), ([(0.5, "siri")], (None, "wake")),
    ([(0.5, "siri"), (9.0, "wake")], (9.0, "wake"))])
def test_a_time_on_screen_replaces_a_wake_up_never_the_other_way(hub, reports, kept):
    info = hub.send()
    for received, by in reports:
        hub.report(info, received=received, delivered=0.25, **({} if by is None else {"received_by": by}))
    [row] = hub.kept()
    assert (row["received_s"], row["received_by"], row["delivered_s"]) == (*kept, 0.25)


def test_health_counts_only_screens_as_arrived(hub):
    for n, by in enumerate(["screen", "wake", "screen"]):
        hub.report(hub.send(f"{20 + n} Example St"), received=1.0 + n, received_by=by)
    [row] = hub.svc.time_rows()
    assert row["why"] == "arrived 2.0 / 3.0 s (2) · woken 2.0 / 2.0 s (1)"


def test_times_from_before_count_as_wake_ups(tmp_path):
    old = sqlite3.connect(tmp_path / "hub.sqlite")
    for stmt in store_mod.SCHEMA:
        if "push_steps" not in stmt:
            old.execute(stmt)
    old.execute("INSERT INTO push_times VALUES (1, 'dispatch', 'critical', '1', ?, 2.0, NULL)", (MIDNIGHT,))
    old.commit()
    old.close()
    h = Timed(tmp_path)
    assert [r["why"] for r in h.svc.time_rows()] == ["woken 2.0 / 2.0 s (1)"]         # (not written to yet)
    h.phone()
    h.report(h.send(), received=0.5, received_by="screen")
    assert [r["why"] for r in h.svc.time_rows()] == ["arrived 0.5 / 0.5 s (1) · woken 2.0 / 2.0 s (1)"]


# -- every step of an alert (#1764) -----------------------------------------------------------------------------------------

def _steps(hub, after=31):
    hub.tick(after)
    return hub.svc.store.q("SELECT * FROM push_steps") if hub.svc.store.has("push_steps") else []


def test_a_pages_steps_are_kept_once_and_shown(hub):
    hub.phone("d2")
    iid = hub.call(source="60 Control page", status="queued", geo_label=ADDRESS)
    t = hub.clock.t
    raw(hub, "INSERT INTO radio_traffic (id, start, end, channel, updated_at, text_at) VALUES ('p1', ?, ?, 'x', ?, ?)",
        (t - 20, t - 6, t, t - 1))
    raw(hub, "INSERT INTO radio_links (traffic_id, incident_id, why, unit) VALUES ('p1', ?, 'page', '')", (iid,))
    hub.clock.t += 0.02
    hub.sns.during = lambda: setattr(hub.clock, "t", hub.clock.t + 0.1)
    hub.tick(0)
    assert _steps(hub, 1) == []                                          # (its page may not be on it yet)
    [row] = _steps(hub)
    assert row.pop("id") > 0
    assert {k: v if isinstance(v, (str, int)) else v and round(v, 2) for k, v in row.items()} == {
        "kind": "dispatch", "day": MIDNIGHT, "heard_s": 6.0, "text_s": 1.0, "app_sent_s": 0.02, "app_taken_s": 0.12,
        "ntfy_sent_s": None, "ntfy_taken_s": None, "held_s": None}
    assert [r["why"] for r in hub.svc.time_rows()] == [
        "heard to text 5.0 s, to raised 1.0 s (1) · app alone sent 0.02, taken 0.12 s (1)"]
    hub.phone("d3")
    assert len(_steps(hub)) == 1


@pytest.mark.parametrize("push", [True, False])
def test_a_squawk_refreshes_the_consoles_with_its_ntfy_push_or_without(hub, push):
    seen = []
    hub.cad.alarms.on_change = lambda: seen.append(1)
    hub.cad.alarms.on_aircraft({"hex": "a00001", "code": "7700", "at": hub.clock.t, "callsign": "N1EX",
                                "meaning": "general emergency"}, push=push)
    assert seen


def test_what_a_station_heard_is_put_on_the_hubs_clock(hub):
    """The station's clock is 40 s behind."""
    hub.cad.station_skew = lambda: 40.0
    hub.phone("d2")
    iid, t = hub.call(source="60 Control page", status="queued", geo_label=ADDRESS), hub.clock.t
    raw(hub, "INSERT INTO radio_traffic (id, start, end, channel, updated_at, text_at) VALUES ('p1', ?, ?, 'x', ?, ?)",
        (t - 60, t - 46, t, t - 1))
    raw(hub, "INSERT INTO radio_links (traffic_id, incident_id, why, unit) VALUES ('p1', ?, 'page', '')", (iid,))
    hub.tick(0)
    [row] = _steps(hub)
    assert (row["heard_s"], row["text_s"]) == (6.0, 1.0)


def _row(**kw):
    return {**dict.fromkeys(("heard_s", "text_s", "app_sent_s", "app_taken_s", "ntfy_sent_s", "ntfy_taken_s", "held_s")), **kw}


def test_the_app_and_ntfy_are_compared_over_the_alerts_both_sent():
    both = _row(app_sent_s=0.02, app_taken_s=0.1, ntfy_sent_s=0.04, ntfy_taken_s=0.2)
    held = _row(app_sent_s=20.05, app_taken_s=20.1, held_s=20.0)
    alone = _row(app_sent_s=3.0, app_taken_s=3.1)
    assert service.PushService._steps_line([dict(both) for _ in range(3)] + [dict(held) for _ in range(4)] + [alone]) == [
        "app sent 0.02, taken 0.10 s (3)", "ntfy sent 0.04, answered 0.20 s (3)", "app alone sent 3.00, taken 3.10 s (1)",
        "held 20.0 s, sent 0.05 s after (4)"]


def test_a_held_pages_hold_is_kept_as_one(hub):
    hub.phone("d2")
    hub.cad.second_owed, hub.cad.sources.may_be_a_county_call = lambda ref: True, lambda inc: True
    hub.call(source="60 Control page", status="queued", source_ref="monitor:p1")
    for _ in range(25):
        hub.tick()
    [row] = _steps(hub)
    assert 18 <= row["held_s"] < 20 and row["app_sent_s"] - row["held_s"] <= 1.1


def test_ntfys_steps_stand_next_to_the_apps(hub, monkeypatch):
    from sizeup import notify
    monkeypatch.setattr(notify, "publish", lambda *a, **kw: {"id": "x"})
    monkeypatch.setattr(notify, "on_told", hub.svc.ntfy_told)
    monkeypatch.setattr(notify.time, "time", hub.clock)
    hub.cad.alarms.notifier = n = notify.Notifier("http://127.0.0.1:1", "made-up-topic-000", log=lambda m: None)
    mayday(hub)
    while n._q.unfinished_tasks:
        threading.Event().wait(0.01)
    hub.tick()
    [row] = _steps(hub)
    assert row["kind"] == "emergency" and None not in (row["app_sent_s"], row["app_taken_s"], row["ntfy_sent_s"],
                                                       row["ntfy_taken_s"])
    why = hub.svc.time_rows()[0]["why"]
    assert "app sent" in why and "ntfy sent" in why and "answered" in why


@pytest.mark.parametrize("make, kind", [(mayday, "emergency"), (squawk, "aircraft"), (airport, "aircraft"),
                                        (intel, "radio"), (_ring, "prealert"), (card_of, "dispatch")])
def test_every_kind_has_its_steps(hub, make, kind):
    from sizeup.push.sources import moments
    hub.phone("d2", "lee@example.org")                    # (may have radio alerts)
    hub.svc.set_choices("lee@example.org", {**service.DEFAULT_CHOICES, "radio": "ordinary"})
    make(hub)
    hub.tick()
    [alert] = hub.svc.store.q("SELECT id FROM push_alerts")
    if make is airport:                         # (told by the test without the hub's own path: ntfy's time stands in)
        hub.svc.ntfy_told(alert["id"], hub.clock.t - 1, hub.clock.t, hub.clock.t)
    assert moments(hub.cad, alert["id"]) is not None
    [row] = _steps(hub)
    assert row["kind"] == kind and row["app_sent_s"] is not None and row["app_taken_s"] >= row["app_sent_s"]
    assert not any("not kept" in m for m in hub.logs)


@pytest.mark.parametrize("kind", ["county", "mayday", "squawk", "airport"])
def test_an_ntfy_push_says_which_alert_it_is_about(hub, monkeypatch, kind):
    from sizeup import notify
    seen = []

    class Note:
        enabled = True

        def send(self, *a, **kw):
            seen.append(getattr(notify._about, "alert", ""))
            return True
    cad = hub.cad
    if kind == "county":
        iid = hub.call()
        cad.sources.on_new_feed = lambda *a: Note().send()
        cad.sources._announce(iid)
        assert seen == [f"dispatch:{iid}"]
    elif kind == "airport":
        from sizeup.cad.airport_alerts import AirportAlert
        cad.airport_alerts.notifier = Note()
        row, _ = cad.airport_alerts.raise_alert(AirportAlert(source="atc", kind="emergency", subject="acft:N1EX", title="x"))
        assert seen == [f"aircraft:{row['id']}"]
    else:
        cad.alarms.notifier = Note()
        if kind == "mayday":
            mayday(hub)
        else:
            cad.alarms.on_aircraft({"hex": "a00001", "code": "7700", "at": hub.clock.t, "callsign": "N1EX",
                                    "meaning": "general emergency"}, push=True)
        [a] = cad.store.q("SELECT id FROM alarms")
        assert seen == [f"emergency:{a['id']}" if kind == "mayday" else f"aircraft:squawk-{a['id']}"]
    assert not getattr(notify._about, "alert", "")


def test_ntfy_is_done_whatever_becomes_of_its_times(monkeypatch):
    from sizeup import notify

    def broken(*a):
        raise RuntimeError("x")
    monkeypatch.setattr(notify, "publish", lambda *a, **kw: {"id": "x"})
    monkeypatch.setattr(notify, "on_told", broken)
    logs, done = [], []
    n = notify.Notifier("http://127.0.0.1:1", "made-up-topic-000", log=logs.append)
    with notify.about("emergency:1"):
        n.send("secret title", "b", done=done.append)
    assert n.flush() and done[0]["ok"] and n.sent == 1 and logs == ["notify: times: RuntimeError"]


def test_no_steps_of_a_drill_or_with_the_flag_off(hub):
    mayday(hub)
    raw(hub, "UPDATE alarms SET drill = 1")
    hub.tick()
    assert _steps(hub) == []
    hub.svc.timing = lambda: False
    hub.send()
    assert _steps(hub) == []


def test_a_step_names_nothing(hub):
    hub.send()
    assert len(_steps(hub)) == 1
    assert [r["name"] for r in hub.svc.store.q("PRAGMA table_info(push_steps)")] == [
        "id", "kind", "day", "heard_s", "text_s", "app_sent_s", "app_taken_s", "ntfy_sent_s", "ntfy_taken_s",
        "held_s"]
    hub.tick(31 * DAY)
    assert hub.svc.store.q("SELECT * FROM push_steps") == []


# -- Health -----------------------------------------------------------------------------------------------------------

def test_health_says_median_and_slowest_per_kind_for_seven_days(hub):
    assert hub.svc.time_rows() == []
    for n, (received, delivered) in enumerate([(1.0, None), (2.0, 4.0), (9.0, None)]):
        hub.report(hub.send(f"{20 + n} Example St"), received=received, delivered=delivered)
    [row] = hub.svc.time_rows()
    assert row["label"] == "Alert time: dispatch" and row["state"] == "ok" and row["title"]
    assert row["why"] == "at Apple 4.0 / 4.0 s (1) · woken 2.0 / 9.0 s (3)"
    assert row["at"] is None and row["untimed"] is True
    hub.clock.t += 6 * DAY
    assert len(hub.svc.time_rows()) == 1
    hub.clock.t += DAY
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
    assert rows["Alert time: dispatch"] == "woken 1.2 / 1.2 s (1)"


def test_a_body_that_is_not_the_schemas_is_a_400_and_the_longest_fits(served):
    tok = served.sign_in()
    good = {"push_id": "x" * 64, "rev": 10, "sent_at": 1800000000.123, "received_at": 1800000001.1234567,
            "delivered_at": 1800000001.1234567, "received_by": "screen"}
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


def test_a_locked_database_answers_503_with_retry_after(served):
    tok = served.sign_in()
    served.register(tok)
    served.ring()
    _settled(served)
    item = _item(served.sns.sent[0][1])
    other = sqlite3.connect(served.push.store.path, isolation_level=None)
    try:
        other.execute("BEGIN IMMEDIATE")
        s, headers, raw_body = http(served.url, "/api/v1/me/alert-times", "PUT",
                                    {"Authorization": f"Bearer {tok['access_token']}"},
                                    json.dumps({"clock_offset": 0, "items": [item]}).encode())
    finally:
        other.close()
    assert s == 503 and headers["Retry-After"] == "1" and json.loads(raw_body)["error"]["code"] == "busy"
    assert served.times(tok, [item]) == (204, None) and len(served.kept()) == 1


def test_with_the_flag_off_the_path_is_not_there(tmp_path, monkeypatch):
    h = Served(tmp_path, monkeypatch, features=("auth", "push"))
    try:
        tok = h.sign_in()
        s, out = h.times(tok, [])
        assert s == 404 and out["error"]["code"] == "not_found"
        assert h.api("GET", "/api/v1/meta", tok)[1]["features"]["alert_times"] is False
        assert h.api("GET", "/api/v1/meta", tok)[1]["features"]["alert_arrivals"] is False
    finally:
        h.stop()
