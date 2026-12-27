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
from tests.test_push import T0, FakeSns, Hub, airport, intel, mayday, no_street_lists, raw, squawk  # noqa: F401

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
    hub.looked()
    assert hub.passes == 2 and not hub.svc._wake.is_set()


def test_the_commits_of_one_step_are_read_as_one(hub, timing):
    timing(settle=2.0, at_most=30.0)
    hub.svc.start()
    iid = hub.call()
    hub.cad.store.update_incident(iid, {"address": "14 Example St"}, operator="x")
    assert hub.sent()[0]["aps"]["alert"]["body"] == "14 Example St"
    hub.looked()
    assert len(hub.sns.sent) == 1 and hub.passes == 1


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
