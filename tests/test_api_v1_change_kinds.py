"""The change kinds `responders`, `duty` and `incoming_page` (docs/mobile-api.md sections 4.1 and 10.3): over a real hub
and its own wiring (sizeup/app.py make_server) with two signed-in phones, and the followers over the responder module's
own cases. Invented people and addresses."""
from __future__ import annotations

import json
import queue
import threading
import time
import uuid
from types import SimpleNamespace

import pytest

from sizeup import app as app_mod
from sizeup.api.v1 import changelog
from sizeup.api.v1.tokens import ENV
from sizeup.push import service
from tests import test_responders as TR
from tests.test_api_v1_auth import CASEY, CLIENT, LINK, RIVA, SECRET, FakeAccess
from tests.test_api_v1_changes import Sse
from tests.test_api_v1_push_signin import Hub as SignIns
from tests.test_cloud import hub_cfg
from tests.test_settings import post

KINDS = ("responders", "duty", "incoming_page", "dispatching")


class Real(SignIns):
    """The push sign-in test's hub (its sign_in and api), with these features."""

    def __init__(self, tmp_path, monkeypatch, features):
        monkeypatch.setenv(ENV, f"k1:{SECRET}")
        monkeypatch.setattr(app_mod, "access_verifier", lambda cfg: FakeAccess())
        monkeypatch.setattr(service, "_service", None)
        cfg = hub_cfg(tmp_path, mobile_enabled=True, mobile_features=features, prealert_enabled=True,
                      mobile_clients=((CLIENT, "ios", (LINK,)),))
        self.app = app_mod.make_app(cfg).start()
        self.server = app_mod.make_server(self.app)
        self.push = service.installed()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.httpd.server_address[1]}"
        self.db = tmp_path / "hub" / "hub.sqlite"
        for name, email, role in (("Lee Sample", "lee@example.org", "admin"), ("Riva Stone", RIVA, "viewer"), ("Casey Rivera", CASEY, "dispatcher")):
            self.app.cad.settings.post("users", {"action": "add", "name": name, "email": email, "role": role})
        if "incoming_page" in features:
            post(self.app.cad, "users", action="edit", id=self.app.cad.settings.known_person(CASEY)["id"], can_page=True)
        self.app.cad.auto.set_mode("pcfd", "Lt. Ruiz")

    def stop(self):
        self.server.shutdown()
        if self.push is not None:
            self.push.close()
        self.app.stop()


class Phone:
    """One signed-in phone listening: the changes of these kinds as they come."""

    def __init__(self, hub, email):
        self.hub, self.tok, self.seen = hub, hub.sign_in(email), []
        end = time.monotonic() + 10
        while True:                                                # (503 until the recorders have their baseline)
            self.sse = Sse(hub.server.httpd.server_address[1],
                           headers={"Authorization": f"Bearer {self.tok['access_token']}"})
            if self.sse.status == 200 or time.monotonic() > end:
                break
            self.sse.close()
            time.sleep(0.1)
        assert self.sse.status == 200
        assert self.sse.event()[0] == "hello"
        self.events: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            while (e := self.sse.event(30.0)) is not None:       # (a heartbeat comes every 15 s)
                self.events.put(e)
        except (OSError, ValueError):                            # the test is over
            pass

    def get(self, path):
        status, body = self.hub.api("GET", path, self.tok)
        assert status == 200, body
        return body

    def put(self, path, body=None):
        status, out = self.hub.api("PUT", path, self.tok, body or {})
        assert status == 200, out
        return out

    def next(self, seconds) -> dict | None:
        """The next change of these kinds within `seconds`."""
        end = time.monotonic() + seconds
        while True:
            try:
                e = self.events.get(timeout=max(0.0, end - time.monotonic()))
            except queue.Empty:
                return None
            if e[0] == "change" and e[2]["kind"] in KINDS:
                return e[2]

    def hears(self, kind, id_, timeout=4.0):
        """Waits for the next change of `kind` -> the seconds it took."""
        began = time.monotonic()
        while (c := self.next(began + timeout - time.monotonic())) is not None:
            self.seen.append(c)
            if c["kind"] == kind:
                assert c["id"] == id_, c
                assert set(c) == {"seq", "epoch", "kind", "id", "rev", "at", "server_time"}
                return time.monotonic() - began
        raise AssertionError(f"no {kind} change: {self.seen}")

    def quiet(self, seconds=2.0) -> list:
        """The changes of these kinds that arrive within `seconds`."""
        end, got = time.monotonic() + seconds, []
        while (c := self.next(end - time.monotonic())) is not None:
            got.append(c)
        return got


@pytest.fixture
def hub(tmp_path, monkeypatch):
    h = Real(tmp_path, monkeypatch, ("auth", "reads", "stream", "push", "incoming_page", "responders"))
    yield h
    h.stop()


def press(phone, another=False) -> str:
    key = str(uuid.uuid4())
    phone.put(f"/api/v1/me/incoming-pages/{key}", {"age_s": 0, "another_call": another})
    return key


def phones(hub):
    a, b = Phone(hub, CASEY), Phone(hub, RIVA)
    a.quiet(1.5), b.quiet(0.2)
    return a, b


def test_an_incoming_page_is_heard_however_it_changes(hub):
    a, b = phones(hub)
    key = press(a)
    assert b.hears("incoming_page", "current") < 2.0
    assert b.get("/api/v1/incoming-page")["items"][0]["status"] == "open"
    time.sleep(1.1)
    a.put(f"/api/v1/me/incoming-pages/{key}/details", {"note": "smoke showing"})            # ... its note said
    b.hears("incoming_page", "current")
    assert b.get("/api/v1/incoming-page")["items"][0]["details"]["note"] == "smoke showing"
    assert "smoke showing" not in json.dumps(b.seen)
    time.sleep(1.1)
    a.put(f"/api/v1/me/incoming-pages/{key}/cancellation")
    b.hears("incoming_page", "current")
    assert b.get("/api/v1/incoming-page")["items"][0]["status"] == "cancelled"
    press(a, another=True)
    b.hears("incoming_page", "current")
    pid = int(b.get("/api/v1/incoming-page")["items"][0]["id"])
    time.sleep(1.1)
    hub.app.cad.prealert.dismiss(pid, {"operator": "Lt. Ruiz"})            # the console's button
    b.hears("incoming_page", "current")
    assert b.get("/api/v1/incoming-page")["items"][0]["status"] == "dismissed"
    press(a, another=True)
    b.hears("incoming_page", "current")
    time.sleep(1.1)
    hub.app.cad.create({"type": "STRU", "address": "12 Example St", "operator": "Lt. Ruiz"})
    b.hears("incoming_page", "current")
    assert b.get("/api/v1/incoming-page")["items"][0]["status"] == "matched"


def ring(hub, mid="m1"):
    hub.app.cad.prealert.ring({"id": mid, "topic": "example", "time": time.time(), "title": "STATION PHONE RINGING",
                               "message": "Incoming call."})


def test_the_phone_ringing_alone_is_heard_by_one_who_may_not_send(hub):
    _, b = phones(hub)                                                   # (b: a viewer, no permission to send)
    ring(hub)
    assert b.hears("incoming_page", "current") < 2.0
    listed = b.get("/api/v1/incoming-page")
    assert listed["can_raise"] is False and [s["kind"] for s in listed["items"][0]["sources"]] == ["phone"]
    time.sleep(1.1)
    hub.app.cad.create({"type": "STRU", "address": "12 Example St", "operator": "Lt. Ruiz"})
    b.hears("incoming_page", "current")
    assert b.get("/api/v1/incoming-page")["items"][0]["status"] == "matched"
    time.sleep(1.1)
    ring(hub, "m2")
    b.hears("incoming_page", "current")
    time.sleep(1.1)
    pid = int(b.get("/api/v1/incoming-page")["items"][0]["id"])
    hub.app.cad.prealert.dismiss(pid, {"operator": "Lt. Ruiz"})
    b.hears("incoming_page", "current")


def test_answers_and_duty_are_heard_and_name_nobody(hub):
    a, b = phones(hub)
    iid = str(hub.app.cad.create({"type": "STRU", "address": "12 Example St", "operator": "Lt. Ruiz"})["id"])
    path = f"/api/v1/me/incidents/{iid}/response"
    a.put(path, {"status": "responding", "to": "station", "seq": 1, "age_s": 0})
    assert b.hears("responders", iid) < 2.0
    assert [x["status"] for x in b.get(f"/api/v1/incidents/{iid}/responders")["items"]] == ["responding"]
    time.sleep(1.1)
    a.put(path, {"status": "not_coming", "seq": 2, "age_s": 0})          # an Undo is another answer
    b.hears("responders", iid)
    a.put("/api/v1/me/duty", {"on": True, "seq": 3, "age_s": 0})
    assert b.hears("duty", "roster") < 2.0
    assert len(b.get("/api/v1/duty")["items"]) == 1
    time.sleep(1.1)
    a.put("/api/v1/me/duty", {"on": False, "seq": 4, "age_s": 0})
    b.hears("duty", "roster")
    time.sleep(1.1)
    a.put("/api/v1/me/duty", {"on": True, "until": time.time() + 2.5, "seq": 5, "age_s": 0})
    b.hears("duty", "roster")
    assert 1.0 < b.hears("duty", "roster", timeout=6.0)                   # ... and again when its time runs out
    assert b.get("/api/v1/duty")["items"] == []
    time.sleep(1.1)
    hub.app.cad.close(int(iid), {"operator": "Lt. Ruiz", "disposition": "COMPLETE"})
    b.hears("responders", iid)
    assert b.get(f"/api/v1/incidents/{iid}/responders")["open"] is False
    import sqlite3
    with sqlite3.connect(hub.db) as db:
        rows = db.execute("SELECT * FROM mobile_changelog WHERE kind IN ('responders', 'duty', 'incoming_page')").fetchall()
    said = json.dumps([rows, b.seen])
    assert rows and not any(word in said for word in ("Casey", "Riva", "example.org", "Example St"))


def test_many_changes_at_once_go_out_as_one(hub):
    a, b = phones(hub)
    a.put("/api/v1/me/duty", {"on": True, "seq": 1, "age_s": 0})
    b.hears("duty", "roster")
    for seq in range(2, 8):                                              # (within the second after)
        a.put("/api/v1/me/duty", {"on": bool(seq % 2), "seq": seq, "age_s": 0})
    assert len([c for c in b.quiet(3.0) if c["kind"] == "duty"]) <= 1


def test_a_write_stands_when_telling_fails(hub):
    a = Phone(hub, CASEY)

    def broken():
        raise RuntimeError("made up")

    hub.app.cad.responders.responders.on_change = broken
    assert a.put("/api/v1/me/duty", {"on": True, "seq": 1, "age_s": 0})["result"] == "applied"


def test_a_hub_with_the_features_off_announces_nothing(tmp_path, monkeypatch):
    hub = Real(tmp_path, monkeypatch, ("auth", "reads", "stream"))
    try:
        b = Phone(hub, RIVA)
        hub.app.cad.create({"type": "STRU", "address": "12 Example St", "operator": "Lt. Ruiz"})
        hub.app.cad.prealert.ring({"id": "m1", "topic": "example", "time": time.time(),
                                   "title": "STATION PHONE RINGING", "message": "Incoming call."})
        assert b.quiet(3.0) == []
    finally:
        hub.stop()


# -- what changes a call's answers without anyone answering ---------------------------------------------------------

def follower(rig, hub, clock):
    service_ = SimpleNamespace(responders=hub.r)
    reads = SimpleNamespace(responders=lambda: service_, _cad=rig.cad)
    follow = changelog.RespondersFollow(reads, lambda f: True, clock=clock)
    heads: dict = {}

    def look() -> set:
        """The calls announced by this look."""
        out = follow(dict(heads))
        changed = {i for i, rev in out.items() if rev is not None and heads.get(i) != rev}
        for i, rev in out.items():
            heads.pop(i, None) if rev is None else heads.__setitem__(i, rev)
        return changed
    return follow, look


def test_a_merge_and_an_undone_merge_are_announced(tmp_path):
    rig, hub, page, county = TR._two_cards(tmp_path)
    _, look = follower(rig, hub, rig.clock)
    assert look() == set()                                               # nobody has answered: nothing to tell
    hub.answer(page, "val", seq=1)
    hub.answer(county, "casey", seq=1)
    assert look() == {str(page), str(county)} and look() == set()
    rig.cad.sources.merge_page(page, county, "Lt. Test")
    assert str(county) in look()
    rig.cad.sources.unmerge_page(page, "Lt. Test")
    assert str(county) in look()


def test_an_answer_that_runs_out_is_announced(tmp_path):
    rig, hub, page, county = TR._two_cards(tmp_path)
    follow, look = follower(rig, hub, rig.clock)
    hub.answer(county)
    assert look() == {str(county)}
    assert follow.again() == pytest.approx(changelog.RESPONDING_S, abs=5)
    rig.clock.t += changelog.RESPONDING_S + 1
    assert look() == {str(county)} and follow.again() is None


# -- the recorder behind them ----------------------------------------------------------------------------------------

class Looks(changelog._Timed):
    """A follower with one thing, whose rev and next due time the test sets; `broken` makes a look raise."""

    def __init__(self, kind, clock):
        super().__init__(None, lambda f: True, clock=clock)
        self.kind, self.rev, self.until, self.broken = kind, "a", None, False

    def look(self, heads, due):
        if self.broken:
            raise OSError("no")
        if self.until is not None:
            due.append(self.until)
        return {"x": "expired" if self.until is not None and self.clock() >= self.until else self.rev}


def recorded(tmp_path, *follows, version, again=None):
    r = changelog.Recorder(changelog.ChangeLog(tmp_path / "hub.sqlite"), [(f.kind, f) for f in follows], lambda: True,
                           lambda out: None, version=lambda: version[0], prunes=False, again=again)
    r.flush()                                                            # the baseline
    return r


def kinds_of(changes) -> list:
    return [c.kind for c in changes]


def test_a_failed_look_is_made_again_and_holds_nothing_else_up(tmp_path):
    version = [1]
    duty, page = Looks("duty", lambda: 0.0), Looks("incoming_page", lambda: 0.0)
    r = recorded(tmp_path, duty, page, version=version)
    duty.rev, duty.broken, page.rev, version[0] = "b", True, "b", 2
    assert kinds_of(r.flush()) == ["incoming_page"]
    assert r._next_wait() is not None                                    # a retry is set, with no further commit
    duty.broken = False
    assert kinds_of(r.flush(timed=True)) == ["duty"] and r._next_wait() is None


def test_a_failed_looks_change_goes_out_with_the_next_commit_that_moves_nothing(tmp_path):
    version = [1]
    duty = Looks("duty", lambda: 0.0)
    r = recorded(tmp_path, duty, version=version)
    duty.rev, duty.broken, version[0] = "b", True, 2
    assert r.flush() == []
    duty.broken = False
    assert kinds_of(r.flush()) == ["duty"]


def test_a_time_that_has_come_is_looked_at_on_a_commits_flush(tmp_path):
    now, version = [0.0], [1]
    duty = Looks("duty", lambda: now[0])
    duty.until = 10.0
    r = recorded(tmp_path, duty, version=version, again=duty.again)
    assert r.flush() == []                                               # not yet: nothing moved, nothing looked at
    now[0] = 11.0
    assert kinds_of(r.flush()) == ["duty"]                               # a poke, the version where it was
