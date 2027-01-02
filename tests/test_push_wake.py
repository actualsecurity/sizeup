"""The app's alerts leave when what they report is committed (the watcher is woken), and each send says when it left
(`sizeup.sent_at`). The watcher here is the real thread, with its tick far off unless a test says otherwise; a wait that
passes does so as soon as the thing happens, however loaded the machine."""
from __future__ import annotations

import json
import sqlite3
import threading

import pytest

from sizeup.fence import FencedWrite, GuardedConnection
from sizeup.prealert import PreAlerts
from sizeup.push import payload, service, sns
from tests.test_push import T0, FakeSns, Hub, airport, card_of, intel, mayday, no_street_lists, raw, squawk  # noqa: F401

WAIT = 60.0                                        # only ever run out when the thing is not going to happen


class Sns(FakeSns):
    """Every attempt is kept, a failed one's too."""

    def __init__(self):
        super().__init__()
        self.tries: list[dict] = []
        self.published = threading.Semaphore(0)

    def publish(self, endpoint, message, attributes=None):
        self.tries.append(json.loads(message["APNS"]))
        try:
            return super().publish(endpoint, message, attributes)
        finally:
            self.published.release()


class Watched(Hub):
    def __init__(self, path, **kw):
        sent = Sns()
        super().__init__(path, sns=sent, **kw)
        self.sns = sent
        self.passed = threading.Semaphore(0)
        self.passes = 0
        tick = self.svc.tick

        def counted():
            try:
                tick()
            finally:
                self.passes += 1
                self.passed.release()
        self.svc.tick = counted

    def sent(self, n=1):
        for _ in range(n):
            assert self.sns.published.acquire(timeout=WAIT), "nothing was published"
        return [p for _, p, _ in self.sns.sent]

    def looked(self):
        assert self.passed.acquire(timeout=WAIT), "the watcher did not look"

    def stop(self):
        self.svc.close()
        if self.svc._thread is not None:
            self.svc._thread.join(WAIT)
        self.svc.store.close()


@pytest.fixture
def timing(monkeypatch):
    def timing(tick=3600.0, settle=0.02, at_most=0.5):
        monkeypatch.setattr(service, "TICK_S", tick)
        monkeypatch.setattr(service, "SETTLE_S", settle, raising=False)
        monkeypatch.setattr(service, "SETTLE_MAX_S", at_most, raising=False)
    timing()
    return timing


@pytest.fixture
def hub(tmp_path, timing):
    h = Watched(tmp_path)
    h.phone()
    yield h
    h.stop()


def _ring(h):
    PreAlerts(h.cad, "http://127.0.0.1:1", "", "", log=lambda m: None).ring(
        {"id": "r1", "time": h.clock.t, "title": "STATION PHONE RINGING", "message": "x"})


@pytest.mark.parametrize("make, kind", [
    (lambda h: h.call(), "dispatch"), (_ring, "prealert"), (mayday, "emergency"), (squawk, "aircraft"),
    (airport, "aircraft")], ids=["call", "phone-ringing", "mayday", "squawk", "airport"])
def test_a_commit_wakes_the_watcher(hub, make, kind):
    hub.svc.start()
    make(hub)
    assert hub.sent()[0]["sizeup"]["kind"] == kind


def test_a_radio_prealert_a_change_and_a_close_wake_it_too(tmp_path, timing):
    h = Watched(tmp_path)
    h.phone("d2", "lee@example.org")
    h.svc.set_choices("lee@example.org", {**service.DEFAULT_CHOICES, "radio": "ordinary"})
    h.svc.start()
    try:
        intel(h)
        assert h.sent()[-1]["sizeup"]["kind"] == "radio"
        iid = h.call()
        h.sent()
        while any(r["state"] != "accepted" for r in h.rows()):      # (stamped as sounded: before the clock moves)
            h.looked()
        h.clock.t += 5
        h.cad.store.update_incident(iid, {"address": "14 Example St"}, operator="x")
        assert h.sent()[-1]["aps"]["alert"]["body"] == "14 Example St"
        h.cad.store.close(iid, h.cad.store.lists.disposition_codes[0], operator="x")
        assert h.sent()[-1]["sizeup"]["phase"] == "ended"
    finally:
        h.stop()


def test_a_test_alert_and_the_cads_yes_wake_it(hub):
    hub.svc.start()
    hub.svc.send_test("abcdefgh-1", "d1", "pat@example.org", "critical")
    assert hub.sent()[0]["sizeup"]["test"] is True
    hub.looked()
    hub.svc.due({"id": 1, "created_at": T0, "source": "radio"}, None)     # Alarms.on_push
    hub.looked()


def test_a_lost_wake_is_found_by_the_tick(tmp_path, timing):
    timing(tick=0.05)
    h = Watched(tmp_path)
    h.phone()
    h.svc.start()
    try:
        h.cad.store.db.watch = None
        h.call()
        assert h.sent()[0]["sizeup"]["kind"] == "dispatch"
    finally:
        h.stop()


def test_wakes_during_a_look_are_one_more_look_and_none_is_lost(hub):
    """The publishes run inline here, so the look is still going while the publish is held."""
    going, release = threading.Event(), threading.Event()

    def held():
        going.set()
        release.wait(WAIT)
    hub.sns.during = held
    hub.svc.start()
    hub.call()
    assert going.wait(WAIT)
    for n in range(10):
        hub.call(address=f"{20 + n} Example St")
    release.set()
    assert len(hub.sent(11)) == 11
    hub.looked()
    assert hub.passes == 1 and not hub.svc._wake.is_set()          # (all in the looks for what is new, and one at the end)


def test_the_changes_of_one_step_are_read_as_one(hub, timing):
    """(A new alert waits for nothing: tests/test_push_first.py.) The test says when the quiet has passed, so it does
    not matter how long the machine takes between the commits."""
    timing(settle=1234.5, at_most=7200.0)
    settling, quiet = threading.Event(), threading.Event()

    class Held(threading.Event):
        def wait(self, timeout=None):
            if timeout != 1234.5:                  # not the wait for quiet
                return super().wait(timeout)
            settling.set()
            quiet.wait(WAIT)
            return self.is_set()                   # a commit meanwhile: quiet starts over
    iid = hub.call()
    hub.svc.tick()
    hub.clock.t += 60
    hub.svc._wake, hub.passes = Held(), 0
    hub.svc.start()
    try:
        hub.cad.store.update_incident(iid, {"address": "13 Example St"}, operator="x")
        assert settling.wait(WAIT), "the watcher did not wait for quiet"
        hub.cad.store.update_incident(iid, {"address": "14 Example St"}, operator="x")
    finally:
        quiet.set()
    assert hub.sent(2)[1]["aps"]["alert"]["body"] == "14 Example St"
    hub.looked()
    hub.looked()
    assert len(hub.sns.sent) == 2 and hub.passes == 1


def test_commits_that_never_pause_still_get_a_look(hub, timing):
    timing(settle=3600.0, at_most=0.2)
    hub.svc.start()
    hub.call()
    assert hub.sent()


@pytest.mark.parametrize("inline", [True, False], ids=["publish-in-the-watcher", "publish-on-a-thread"])
def test_the_cad_does_not_wait_while_a_publish_hangs(tmp_path, timing, inline):
    h = Watched(tmp_path, **({} if inline else {"submit": None}))
    h.phone()
    going, release, done = threading.Event(), threading.Event(), threading.Event()

    def held():
        going.set()
        release.wait(WAIT)
    h.sns.during = held
    h.svc.start()
    try:
        h.call()
        assert going.wait(WAIT)

        def write():
            iid = h.call(address="16 Example St")
            h.cad.store.update_incident(iid, {"address": "18 Example St"}, operator="x")
            _ring(h)
            mayday(h)
            done.set()
        threading.Thread(target=write, daemon=True).start()
        assert done.wait(WAIT / 2) and not release.is_set()
    finally:
        release.set()
        h.stop()


def test_a_wake_that_fails_never_reaches_the_writer(hub, monkeypatch):
    hub.svc.start()

    def boom():
        raise RuntimeError("no")
    hub.cad.store.db.watch = (hub.cad.store.db.watch[0], boom)
    iid = hub.call()
    assert hub.cad.store.incident(iid)["address"] == "12 Example St"


def test_a_fenced_hub_is_woken_and_sends_nothing(hub):
    hub.svc.start()
    hub.leader = False
    hub.call()
    hub.looked()
    assert hub.sns.tries == [] and hub.rows() == []


def test_woken_a_notice_sends_nothing_until_it_is_an_alarm(hub):
    mayday(hub)
    raw(hub, "UPDATE alarms SET level = 'notice'")
    hub.svc.start()
    raw(hub, "UPDATE alarms SET level = 'notice'")                 # woken: still a notice
    hub.looked()
    assert hub.sns.tries == []
    raw(hub, "UPDATE alarms SET level = 'alarm'")
    assert hub.sent()[0]["sizeup"]["kind"] == "emergency"


def test_the_connection_tells_only_of_a_committed_change_to_a_watched_table():
    db = sqlite3.connect(":memory:", isolation_level=None, factory=GuardedConnection)
    db.execute("CREATE TABLE incidents (a)")
    db.execute("CREATE TABLE radios (a)")
    told: list[bool] = []
    db.watch = (frozenset({"incidents"}), lambda: told.append(db.in_transaction))
    db.execute("INSERT INTO radios VALUES (1)")
    db.execute("UPDATE incidents SET a = 2")                        # (no row)
    db.execute("SELECT * FROM incidents")
    db.execute("BEGIN")
    db.execute("INSERT INTO incidents VALUES (1)")
    db.execute("ROLLBACK")
    db.execute("BEGIN")
    db.execute("COMMIT")
    assert told == []
    db.execute("BEGIN")
    db.execute("INSERT OR IGNORE INTO incidents VALUES (1)")
    db.cursor().execute("UPDATE incidents SET a = 3")
    assert told == []                                              # not before the commit
    db.execute("COMMIT")
    assert told == [False]
    db.executemany("INSERT INTO incidents VALUES (?)", [(1,), (2,)])
    with db:
        db.execute("DELETE FROM incidents")
    assert told == [False, False, False]
    db.may_write = lambda: False
    n = len(told)
    with pytest.raises(FencedWrite):
        db.execute("INSERT INTO incidents VALUES (9)")
    assert len(told) == n


def _watched_db():
    db = sqlite3.connect(":memory:", isolation_level=None, factory=GuardedConnection)
    db.execute("CREATE TABLE incidents (a)")
    told: list[bool] = []
    db.watch = (frozenset({"incidents"}), lambda: told.append(db.in_transaction))
    return db, told


def _rolled_back(db):
    db.execute("BEGIN")
    db.execute("INSERT INTO incidents VALUES (1)")
    db.rollback()


def _failed_with(db):
    with pytest.raises(RuntimeError), db:
        db.execute("BEGIN")
        db.execute("INSERT INTO incidents VALUES (1)")
        raise RuntimeError("no")


def _fenced_commit(db):
    db.execute("BEGIN")
    db.execute("INSERT INTO incidents VALUES (1)")
    db.may_write = lambda: False
    with pytest.raises(FencedWrite):
        db.execute("COMMIT")
    db.may_write = lambda: True


@pytest.mark.parametrize("undone", [_rolled_back, _failed_with, _fenced_commit])
def test_a_write_undone_is_not_told_at_a_later_statement_either(undone):
    db, told = _watched_db()
    undone(db)
    db.execute("SELECT * FROM incidents")
    db.execute("BEGIN")
    db.execute("COMMIT")
    assert told == [] and db.execute("SELECT COUNT(*) FROM incidents").fetchone()[0] == 0


def test_a_write_on_a_cursor_alone_is_told():
    db, told = _watched_db()
    db.cursor().execute("INSERT INTO incidents VALUES (1)")
    assert told == [False]
    db.cursor().executemany("INSERT INTO incidents VALUES (?)", [(2,)])
    assert told == [False, False]


# -- sent_at -------------------------------------------------------------------------------------------------------

@pytest.fixture
def plain(tmp_path):
    h = Watched(tmp_path)
    h.phone()
    yield h
    h.stop()


def test_each_attempt_says_when_it_left_and_at_stays(plain):
    plain.sns.fail = [sns.SnsError("x", "Throttling", 400)]
    plain.call()
    plain.clock.t += 1.2345678
    plain.svc.tick()
    first = round(plain.clock.t, 3)
    plain.clock.t += 7.0004
    plain.svc.tick()
    a, b = (p["sizeup"] for p in plain.sns.tries)
    assert (a["sent_at"], b["sent_at"]) == (first, round(plain.clock.t, 3))
    assert a["at"] == b["at"] == T0


def test_it_is_taken_just_before_the_publish(plain, monkeypatch):
    plain.call()
    plain.svc.store.run("UPDATE push_phones SET disabled = 1")

    def slow(arn, attrs):
        plain.clock.t += 3.0                       # the call SNS is asked before the publish
    monkeypatch.setattr(plain.sns, "set_attributes", slow)
    plain.svc.tick()
    assert plain.sns.tries[0]["sizeup"]["sent_at"] == round(plain.clock.t, 3)


def test_the_largest_payload_with_it_fits_apns():
    row = {"title": "\U0001F692" * 120, "body": "\U0001F692" * 200, "kind": "emergency", "push_id": "x" * 64,
           "rev": 10 ** 9, "at": 1234567890.123456, "sent_at": 1234567890.123, "expires": 1234567890.123456,
           "drill": False, "test": "", "incident": "9" * 19, "ended": False, "sound": 2}
    body = payload.message(row, payload.CRITICAL, "production")["APNS"]
    assert '"sent_at":1234567890.123' in body and len(body.encode()) <= payload.APNS_MAX


# -- a silent send never follows one with a sound closely ---------------------------------------------------------

def _shape(p):
    return p["aps"]["alert"]["body"], p["sizeup"]["phase"], "sound" in p["aps"]


def _bodies(h, device=None):
    return [_shape(p) for e, p, _ in h.sns.sent if device is None or e.endswith(device)]


def _edit(h, iid, address):
    h.cad.store.update_incident(iid, {"address": address}, operator="x")


def _close(h, iid):
    h.cad.store.close(iid, h.cad.store.lists.disposition_codes[0], operator="x")


def _at(h, t):
    h.clock.t = t
    h.svc.tick()


def _new_call(h):
    """A call sounded to every phone: (its id, when)."""
    iid = h.call()
    _at(h, h.clock.t + 1)
    assert _bodies(h)[-1] == ("12 Example St", "new", True)
    return iid, h.clock.t


def test_a_silent_change_waits_out_the_sound_and_goes_once_as_things_stand(plain):
    iid, loud = _new_call(plain)
    _edit(plain, iid, "14 Example St")
    _at(plain, loud + 0.2)
    _edit(plain, iid, "16 Example St")
    _at(plain, loud + 2.9)
    assert len(plain.sns.sent) == 1 and plain.rows()[0]["state"] == "queued"
    _at(plain, loud + 3.0)
    _at(plain, loud + 9.0)
    assert _bodies(plain)[1:] == [("16 Example St", "changed", False)]


def test_a_silent_change_looked_at_just_before_the_sound_was_noted_waits_too(plain):
    """The look read the clock, and another thread sent the sound before it got here."""
    iid, loud = _new_call(plain)
    _edit(plain, iid, "14 Example St")
    _at(plain, loud - 0.1)
    assert len(plain.sns.sent) == 1 and plain.rows()[0]["state"] == "queued"
    _at(plain, loud + 3.0)
    assert _bodies(plain)[1:] == [("14 Example St", "changed", False)]


def test_a_silent_change_long_after_the_sound_is_not_held(plain):
    iid, loud = _new_call(plain)
    plain.clock.t = loud + 10
    _edit(plain, iid, "14 Example St")
    plain.svc.tick()
    assert _bodies(plain)[-1] == ("14 Example St", "changed", False) and len(plain.sns.sent) == 2


def test_an_ending_is_held_no_longer_than_that(plain):
    iid, loud = _new_call(plain)
    _close(plain, iid)
    _at(plain, loud + 2.9)
    assert len(plain.sns.sent) == 1
    _at(plain, loud + 3.0)
    assert _bodies(plain)[-1][1:] == ("ended", False)


def test_a_held_change_that_becomes_one_that_sounds_goes_at_once(plain):
    iid = plain.call(emergency=False)
    _at(plain, plain.clock.t + 1)
    loud = plain.clock.t
    _edit(plain, iid, "14 Example St")
    _at(plain, loud + 0.5)
    assert len(plain.sns.sent) == 1
    plain.cad.store.update_incident(iid, {"emergency": True}, operator="x")
    _at(plain, loud + 0.6)
    assert _bodies(plain)[-1] == ("14 Example St", "new", True)
    _edit(plain, iid, "16 Example St")                             # and the three seconds count from this sound
    _at(plain, loud + 3.3)
    assert len(plain.sns.sent) == 2
    _at(plain, loud + 3.6)
    assert _bodies(plain)[-1] == ("16 Example St", "changed", False)


def test_one_phone_or_alert_held_holds_no_other(plain):
    plain.sns.fail = [sns.SnsError("x", "Throttling", 400)]        # one phone is refused at first: nothing has sounded
    plain.phone("d2", "lee@example.org")
    iid = plain.call()
    _at(plain, plain.clock.t + 1)
    loud = plain.clock.t
    assert len(plain.sns.sent) == 1
    heard = plain.sns.sent[0][0]
    _edit(plain, iid, "14 Example St")
    other = plain.call(address="20 Example St")
    _at(plain, loud + 1.0)
    got = [(e == heard, p["sizeup"]["id"], p["sizeup"]["phase"]) for e, p, _ in plain.sns.sent[1:]]
    assert (False, f"dispatch:{iid}", "new") in got                # the other phone hears the first, at once
    assert (True, f"dispatch:{other}", "new") in got and (True, f"dispatch:{iid}", "changed") not in got


@pytest.mark.parametrize("error", [sns.SnsError("x", "Network"), sns.SnsError("x", "InternalError", 500)],
                         ids=["timeout", "server-error"])
def test_a_sound_not_known_to_have_gone_counts_as_made(plain, error):
    plain.sns.fail = [error]
    iid = plain.call()
    _at(plain, plain.clock.t + 1)
    loud = plain.clock.t
    _close(plain, iid)                                             # what follows is silent
    _at(plain, loud + 2.9)
    assert len(plain.sns.tries) == 1
    _at(plain, loud + 3.0)
    assert [p["sizeup"]["phase"] for p in plain.sns.tries] == ["new", "ended"]


def test_a_refused_sound_holds_nothing(plain):
    plain.sns.fail = [sns.SnsError("x", "Throttling", 400)]
    iid = plain.call()
    _at(plain, plain.clock.t + 1)
    _edit(plain, iid, "14 Example St")
    _at(plain, plain.clock.t + 0.1)
    assert _bodies(plain) == [("14 Example St", "new", True)]


def test_the_hold_survives_a_restart(plain):
    iid, loud = _new_call(plain)
    _edit(plain, iid, "14 Example St")
    plain.svc.store.close()
    plain.svc = plain.make()                                       # the next leader, from hub.sqlite alone
    _at(plain, loud + 1)
    assert len(plain.sns.sent) == 1
    _at(plain, loud + 3)
    assert _bodies(plain)[-1] == ("14 Example St", "changed", False)


def test_a_table_from_before_gets_the_column_at_the_first_write(plain):
    iid, loud = _new_call(plain)
    plain.svc.store.run("ALTER TABLE push_given DROP COLUMN loud_at")
    plain.svc.store.close()
    plain.svc = plain.make()
    _edit(plain, iid, "14 Example St")
    _at(plain, loud + 1)
    assert _bodies(plain)[-1] == ("14 Example St", "changed", False) and not plain.svc.problem
    assert plain.svc.store.one("SELECT loud_at FROM push_given")["loud_at"] == 0


def test_the_hold_goes_with_a_merge(plain):
    """A card that sounded, merged into a call no phone has yet: the call takes its notification, and its sound."""
    card = card_of(plain)
    _at(plain, plain.clock.t + 1)
    loud = plain.clock.t
    keep = plain.call(address="20 Example St")
    plain.cad.store.dismiss(card, operator="x", into=keep)
    _at(plain, loud + 1)
    _at(plain, loud + 2.9)
    assert len(plain.sns.sent) == 1                                # nothing silent over the card's sound
    _at(plain, loud + 3)
    _, p, attrs = plain.sns.sent[-1]
    assert len(plain.sns.sent) == 2 and "sound" not in p["aps"] and p["aps"]["alert"]["body"] == "20 Example St"
    assert attrs["AWS.SNS.MOBILE.APNS.COLLAPSE_ID"] == f"dispatch:{card}"


def test_the_watcher_wakes_when_the_hold_ends(tmp_path, timing, monkeypatch):
    """The tick is an hour off: only the hold's own time can bring the second send."""
    monkeypatch.setattr(service, "QUIET_AFTER_LOUD_S", 0.3)
    h = Watched(tmp_path)
    h.phone()
    h.svc.start()
    try:
        iid = h.call()
        h.sent()
        h.looked()
        _edit(h, iid, "14 Example St")
        h.looked()
        h.looked()                                 # (the hold's own wake too: from here only its time is left)
        assert len(h.sns.sent) == 1
        h.clock.t += 1
        assert h.sent()[-1]["aps"]["alert"]["body"] == "14 Example St"
    finally:
        h.stop()


def test_the_three_seconds_count_from_when_a_slow_sns_took_it(plain):
    def slow():
        plain.clock.t += 4.0
        _edit(plain, iid, "14 Example St")
        plain.svc.tick()
    iid = plain.call()
    plain.sns.during = slow
    _at(plain, plain.clock.t + 1)
    took = plain.clock.t
    plain.svc.tick()
    _at(plain, took + 2.9)
    assert len(plain.sns.sent) == 1
    _at(plain, took + 3.0)
    assert _bodies(plain)[-1] == ("14 Example St", "changed", False)


def test_a_sound_that_times_out_late_counts_from_then(plain):
    def lost():
        plain.clock.t += 5.0
        raise sns.SnsError("x", "Network")
    iid = plain.call()
    plain.sns.during = lost
    _at(plain, plain.clock.t + 1)
    known = plain.clock.t
    _close(plain, iid)
    _at(plain, known + 2.9)
    assert len(plain.sns.tries) == 1
    _at(plain, known + 3.0)
    assert [p["sizeup"]["phase"] for p in plain.sns.tries] == ["new", "ended"]


def test_a_merge_while_the_phone_is_asked_about_keeps_the_hold(plain, monkeypatch):
    """A disabled phone is enabled again between the stamp and the publish: the card is merged just then."""
    card = card_of(plain)

    def merge(arn, attrs):
        keep = plain.call(address="20 Example St")
        plain.cad.store.dismiss(card, operator="x", into=keep)
        plain.svc.tick()
    plain.svc.store.run("UPDATE push_phones SET disabled = 1")
    monkeypatch.setattr(plain.sns, "set_attributes", merge)
    _at(plain, plain.clock.t + 1)
    took = plain.clock.t
    _at(plain, took + 2.9)
    assert len(plain.sns.sent) == 1
    _at(plain, took + 3.0)
    assert _bodies(plain)[-1] == ("20 Example St", "changed", False)


def test_a_refused_upgrade_leaves_no_hold(plain):
    iid = plain.call(emergency=False)
    _at(plain, plain.clock.t + 1)
    plain.clock.t += 10
    plain.sns.fail = [sns.SnsError("x", "Throttling", 400)]
    plain.cad.store.update_incident(iid, {"emergency": True}, operator="x")
    plain.svc.tick()
    assert len(plain.sns.tries) == 2 and len(plain.sns.sent) == 1
    plain.cad.store.update_incident(iid, {"emergency": False, "address": "14 Example St"}, operator="x")
    _at(plain, plain.clock.t + 0.5)
    assert _bodies(plain)[-1] == ("14 Example St", "changed", False) and len(plain.sns.sent) == 2


def test_the_hold_never_outlasts_the_sends_life(plain):
    iid, loud = _new_call(plain)
    _edit(plain, iid, "14 Example St")
    _at(plain, loud + 0.2)
    plain.svc.store.run("UPDATE push_outbox SET expires = ?, next_at = 0", (loud + 2.5,))
    _at(plain, loud + 0.4)
    assert len(plain.sns.sent) == 1 and plain.rows()[0]["next_at"] == pytest.approx(loud + 1.5)
    _at(plain, loud + 1.6)
    assert _bodies(plain)[-1] == ("14 Example St", "changed", False)


def test_a_clock_set_back_holds_nothing(plain):
    iid, loud = _new_call(plain)
    _edit(plain, iid, "14 Example St")
    _at(plain, loud - 100)
    assert _bodies(plain)[-1] == ("14 Example St", "changed", False)


def test_the_stamp_never_goes_back(plain):
    _, loud = _new_call(plain)
    row = plain.svc.store.one("SELECT device_id, call, loud_at FROM push_given")
    plain.svc._loud(row["device_id"], row["call"], loud - 50)
    assert plain.svc.store.one("SELECT loud_at FROM push_given")["loud_at"] == row["loud_at"] == loud


def test_a_hold_wakes_the_watcher(plain):
    """It may be made on a publish thread, with the watcher already waiting out its tick."""
    iid, loud = _new_call(plain)
    _edit(plain, iid, "14 Example St")
    plain.svc._wake.clear()
    _at(plain, loud + 0.5)
    assert len(plain.sns.sent) == 1 and plain.svc._wake.is_set()


def _upgrade_on_a_disabled_phone(h, monkeypatch, error):
    """A phone that has the call, since marked disabled, and SNS failing where it is enabled again: (the call, the
    phone's stamp before)."""
    iid = h.call(emergency=False)
    _at(h, h.clock.t + 1)
    had = h.svc.store.one("SELECT loud_at FROM push_given")["loud_at"]
    h.clock.t += 10
    h.svc.store.run("UPDATE push_phones SET disabled = ?", (h.clock.t,))

    def fail(arn, attrs):
        raise error
    monkeypatch.setattr(h.sns, "set_attributes", fail)
    h.cad.store.update_incident(iid, {"emergency": True}, operator="x")
    h.svc.tick()
    assert len(h.sns.tries) == 1                                   # the upgrade never got as far as the publish
    assert h.svc.store.one("SELECT loud_at FROM push_given")["loud_at"] == had > 0
    return iid


@pytest.mark.parametrize("code", sorted(service.STALE))
def test_a_disabled_phone_refused_before_the_publish(plain, monkeypatch, code):
    _upgrade_on_a_disabled_phone(plain, monkeypatch, sns.SnsError("x", code, 400))
    row, = plain.rows()
    assert (row["state"], row["attempts"], row["error"]) == ("queued", 1, code)          # tried again, as ever
    assert plain.svc.store.one("SELECT refused FROM push_phones")["refused"] == plain.clock.t
    assert plain.svc.problem == f"not accepted: {code}"


def test_enabling_a_phone_that_times_out_sent_no_sound(plain, monkeypatch):
    iid = _upgrade_on_a_disabled_phone(plain, monkeypatch, sns.SnsError("x", "Network"))
    assert [(r["state"], r["attempts"]) for r in plain.rows()] == [("queued", 1)]
    monkeypatch.setattr(plain.sns, "set_attributes", lambda arn, attrs: None)     # SNS answers again
    plain.cad.store.update_incident(iid, {"emergency": False, "address": "14 Example St"}, operator="x")
    _at(plain, plain.clock.t + 0.5)                                # silent again, and nothing to wait for
    assert _bodies(plain)[-1] == ("14 Example St", "changed", False) and len(plain.sns.tries) == 2
