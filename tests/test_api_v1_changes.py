"""The change log, /api/v1/changes and /api/v1/stream (#561). The CAD is a real one (a file database, the board's units,
an incident taken and dispatched); the people and values are invented. Every principal is a test resolver's."""
from __future__ import annotations

import hashlib
import http.client
import json
import socket
import sqlite3
import threading
import time
from pathlib import Path

import numpy as np
import pytest
from jsonschema import Draft202012Validator

from sizeup.api.v1 import changelog
from sizeup.api.v1 import reads as changelog_reads
from sizeup.api.v1 import stream as stream_mod
from sizeup.api.v1.changelog import Change, ChangeLog, Feed, Subscription, alarm_follow, cad_follow
from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.rev import rev_of
from sizeup.api.v1.switches import Switches
from sizeup.cad import dispatcher
from sizeup.cad import comms as comms_mod
from sizeup.cad.api import CadApi
from sizeup.fence import FencedWrite
from sizeup.prealert import PreAlerts
from sizeup.web.server import WebServer
from tests import openapi_spec as oas
from tests.test_alarms import tx
from tests.test_radios import Clock, cad, uid
from tests.test_radios import tx as radio_tx

DOC = oas.spec()
ME = Principal("dev-0001", "member@example.org")
OTHER = Principal("dev-0002", "other@example.org")


@pytest.fixture(autouse=True)
def _a_voice_that_takes_no_time(monkeypatch):
    """Dispatches here are rendered without macOS `say`: on a loaded Mac one took longer than the tests wait."""
    monkeypatch.setattr(dispatcher, "tts", lambda text, voice="", rate_wpm=0: np.zeros(1600, np.float32))


class Box:
    def __init__(self, enabled=True, **flags):
        self.enabled, self.flags = enabled, {"stream": True, **flags}

    def switches(self, **kw):
        return Switches(lambda: self.enabled, lambda: self.flags, **kw)


def signed_in(principal) -> bool:
    """A device check that accepts every device (the real one is AuthService.valid)."""
    return True


def everyone(principal, change) -> bool:
    """A visibility predicate that shows every reference (the real one is changelog.reads_visible)."""
    return True


class Rig:
    """A CAD, a change log in hub.sqlite beside it, and a V1 on them. The recorder is driven by hand (`settle()`) unless
    a test starts the real thing."""

    def __init__(self, tmp_path: Path, box: Box | None = None, live: bool = False, **feed_kw):
        from sizeup.api.v1.reads import Reads
        self.clock = Clock()
        self.cad = cad(tmp_path, self.clock)
        self.store = self.cad.store
        self.cad.auto.set_mode("pcfd", "Lt. Ruiz")           # dispatching by hand is a PCFD-mode action
        self.cad.channel_record = lambda label: True          # (as the hub wires it: a row's audio is what may be played)
        self.box = box or Box()
        self.fence = [True]
        self.log = ChangeLog(tmp_path / "hub.sqlite", lambda: self.fence[0], clock=self.clock)
        kw = dict(batch_s=0.02, heartbeat_s=0.3, tick_s=0.05, fence_ok=lambda: self.fence[0], visible=everyone,
                  valid=signed_in)
        self.reads = Reads(self.cad)
        kw.update(alarms=alarm_follow(self.reads), alarms_changed=self.reads.alarms_changed,
                  lists_changed=lambda: self.v1.reads.lists_changed())       # (the V1's: what a GET is served from)
        kw.update(feed_kw)
        self.feed = Feed(self.log, cad_follow(self.reads), lambda: self.box.switches().allows("stream"), **kw)
        self.feed.bind(self.store)
        if live:
            self.feed.attach(self.store)                # (else the recorder runs when a test says: settle())
        self.v1 = V1(switches=self.box.switches(), resolver=lambda h: ME, cad=self.cad, changes=self.feed,
                     log=lambda m: None)
        self.path = tmp_path

    def settle(self):
        """What the recorders do after a burst of commits, now."""
        return [c for r in self.feed.recorders for c in r.flush()]

    def touch(self):
        """A commit that really writes a row (the CAD counts a transaction that wrote nothing as no change, so the
        recorder would not look): what any real CAD action does."""
        self.touched = getattr(self, "touched", 0) + 1
        with self.store.tx():
            self.store.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('test_touch', ?)", (str(self.touched),))

    def incident(self, units=("E63",), address="209 Westchester Ave"):
        inc = self.cad.create({"type": "STRU", "address": address, "operator": "Lt. Ruiz"})
        self.cad.dispatch(inc["id"], {"unit_ids": [uid(self.cad, u) for u in units], "operator": "Lt. Ruiz"})
        return inc

    def get(self, query="", headers=None, path="/api/v1/changes", epoch=True):
        if epoch and "after=" in query and "epoch=" not in query:     # (a cursor always comes with its epoch)
            query += f"&epoch={self.log.epoch}"
        status, body, ctype, h = self.v1.respond("GET", path, query, headers or {})
        return status, (json.loads(body) if isinstance(body, bytes) else body), h

    def close(self):
        self.feed.close()
        self.store.shutdown()


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    r.settle()                      # the baseline: what is on the board when the log is first made
    yield r
    r.close()


def conforms(body, status, path="/api/v1/changes"):
    schema = oas.response_schema(DOC, "GET", path, str(status))
    assert schema is not None
    errs = list(Draft202012Validator(schema).iter_errors(body))
    assert not errs, [e.message for e in errs]


# -- rev -------------------------------------------------------------------

def test_rev_is_the_designs_content_hash():
    obj = {"b": 2, "a": {"z": "é", "y": [1, 2.5]}}
    want = hashlib.sha256(b'{"a":{"y":[1,2.5],"z":"\xc3\xa9"},"b":2}').hexdigest()[:16]
    assert rev_of(obj) == want and len(want) == 16
    assert rev_of({"a": 1, "b": 2}) == rev_of({"b": 2, "a": 1}) != rev_of({"a": 1, "b": 3})


# -- the log: references, ordering, no payload -----------------------------

def test_a_dispatched_call_is_logged_as_references_in_order(rig):
    inc = rig.incident(("E63", "L31"))
    out = rig.settle()
    assert [c.seq for c in out] == sorted(c.seq for c in out) and len({c.seq for c in out}) == len(out)
    kinds = {(c.kind, c.id) for c in out}
    assert ("incident", str(inc["id"])) in kinds
    assert {("unit", str(uid(rig.cad, "E63"))), ("unit", str(uid(rig.cad, "L31")))} <= kinds
    status, body, _ = rig.get("after=0")
    assert status == 200 and [c["seq"] for c in body["changes"]] == sorted(c["seq"] for c in body["changes"])
    assert body["head"] == out[-1].seq and body["cursor"] == body["head"] and body["more"] is False
    conforms(body, 200)


def test_an_entry_is_exactly_a_reference_and_no_payload_leaks(rig):
    rig.incident(address="17 Invented Ct")
    rig.cad.record_traffic({"id": "FG1-9", "start": rig.clock.t, "end": rig.clock.t + 2, "source": "FG1", 
                            "talkgroup": None,
                            "unit": "", "rig": "E63", "radio_id": "RID-6301", "text": "made-up words on the radio",
                            "status": "done"})
    rig.settle()
    status, body, _ = rig.get("after=0")
    text = json.dumps(body)
    for leak in ("17 Invented Ct", "Westchester", "STRU", "made-up words", "Ruiz", "E63", "lat", "lon",
                 "RID-6301"):                                        # (bare digits turn up in a timestamp by chance)
        assert leak not in text, leak
    for c in body["changes"]:
        assert set(c) == {"seq", "epoch", "kind", "id", "rev", "at"}
        assert c["kind"] in ("incident", "unit") and len(c["rev"]) == 16
    rows = sqlite3.connect(rig.path / "hub.sqlite").execute("SELECT * FROM mobile_changelog").fetchall()
    assert all(len(r) == 5 for r in rows)                       # seq, kind, id, rev, at: nothing else is stored


def test_radio_traffic_is_not_a_change(rig):
    rig.cad.record_traffic({"id": "FG1-1", "start": rig.clock.t, "end": rig.clock.t + 2, "source": "FG1", 
                            "talkgroup": None,
                            "unit": "", "rig": "", "radio_id": "", "text": "words", "status": "done"})
    assert rig.settle() == []


def test_a_commit_that_changes_nothing_logs_nothing_and_a_real_change_logs_once(rig):
    rig.incident()
    rig.settle()
    head = rig.log.head()
    rig.store.meta_put("noise", "1")
    with rig.store.tx() as db:                                   # a commit that rewrites a row as it was
        db.execute("UPDATE units SET notes = notes")
    assert rig.settle() == [] and rig.log.head() == head
    e63 = uid(rig.cad, "E63")
    rig.store.set_unit_status(e63, "OL", "Lt. Ruiz")
    out = rig.settle()
    # (its event is on the call too)
    assert {(c.kind, c.id) for c in out} == {("unit", str(e63)), ("incident", "1")}
    assert rig.settle() == []


def test_a_closed_call_is_logged_once_more_and_then_left_alone(rig):
    inc = rig.incident()
    rig.settle()
    rig.cad.close(inc["id"], {"disposition": "FALSE", "operator": "Lt. Ruiz"})
    out = rig.settle()
    assert ("incident", str(inc["id"])) in {(c.kind, c.id) for c in out}
    key = ("incident", str(inc["id"]))
    # closed, still in the reads' list: kept as a head, no further entry
    assert key in rig.log.heads() and rig.settle() == []
    rig.clock.t += 2 * 86400                                                  # it leaves the list (closed long ago)
    # (the next real write: the recorder looks)
    rig.touch()
    head = rig.log.head()
    assert rig.settle() == [] and key not in rig.log.heads() and rig.log.head() == head   # dropped: not a deletion


def test_a_deleted_object_is_a_row_with_no_rev(rig):
    rig.log.append([("unit", "999", "aaaaaaaaaaaaaaaa")])
    rig.touch()                                                              # (a commit, so the recorder looks)
    out = rig.settle()                                                       # the scan does not find unit 999
    assert [(c.kind, c.id, c.rev) for c in out] == [("unit", "999", "")]


def test_the_cad_is_untouched_by_the_log(rig):
    # (no dispatch: no async render)
    rig.cad.create({"type": "STRU", "address": "5 Sample Way", "operator": "Lt. Ruiz"})
    before, rev = tables_of(rig.store), rig.store.rev
    rig.settle()
    assert tables_of(rig.store) == before and rig.store.rev == rev          # every row of every table, as it was
    assert not [t for t in before if "changelog" in t]
    assert {r[0] for r in sqlite3.connect(rig.path / "hub.sqlite").execute("SELECT name FROM sqlite_master")} >= {
        "mobile_changelog", "mobile_changelog_head", "mobile_changelog_meta"}


# -- /changes --------------------------------------------------------------

def test_no_cursor_answers_the_head_and_no_changes(rig):
    rig.incident()
    rig.settle()
    status, body, _ = rig.get("")
    assert status == 200 and body["changes"] == [] and body["cursor"] == body["head"] == rig.log.head() > 0
    assert body["epoch"] == rig.log.epoch
    conforms(body, 200)


@pytest.mark.parametrize("path", ["/api/v1/changes", "/api/v1/stream"])
def test_a_request_that_waited_past_the_logs_close_is_busy_not_an_internal_error(rig, path):
    """A deploy's drain closes the change log while a request still waits for its slot: 503, so the app tries again."""
    rig.log.close()
    status, body, headers = rig.get("after=0", path=path)             # (a cursor: the log is read at once)
    assert (status, body["error"]["code"], headers["Retry-After"]) == (503, "busy", "1")


def test_paging_by_limit_and_the_cursor(rig):
    rig.incident(("E63", "L31", "E60"))
    rig.settle()
    head = rig.log.head()
    seen, after = [], 0
    for _ in range(20):
        status, body, _ = rig.get(f"after={after}&limit=2&epoch={rig.log.epoch}")
        assert status == 200 and len(body["changes"]) <= 2
        seen += [c["seq"] for c in body["changes"]]
        after = body["cursor"]
        if not body["more"]:
            break
    assert seen == sorted(set(seen)) and seen[-1] == head and after == head


@pytest.mark.parametrize("query,code", [("after=x", "bad_cursor"), ("after=-1", "bad_cursor"),
                                        ("after=1.5", "bad_cursor"),
                                        ("after=0&limit=0", "bad_limit"), ("after=0&limit=501", "bad_limit"),
                                        ("after=0&limit=abc", "bad_limit")])
def test_bad_input_is_a_400(rig, query, code):
    status, body, _ = rig.get(query)
    assert status == 400 and body["error"]["code"] == code
    conforms(body, 400)


def test_an_epoch_that_is_not_the_logs_is_a_409_and_so_is_a_cursor_from_the_future(rig):
    rig.incident()
    rig.settle()
    status, body, _ = rig.get("after=1&epoch=deadbeef0000")
    assert status == 409 and body["error"]["code"] == "epoch_changed" and body["error"]["epoch"] == rig.log.epoch
    conforms(body, 409)
    status, body, _ = rig.get(f"after={rig.log.head() + 5}&epoch={rig.log.epoch}")
    assert status == 409


def test_a_reset_is_a_new_epoch_and_the_old_cursor_is_refused(rig):
    rig.incident()
    rig.settle()
    old = (rig.log.epoch, rig.log.head())
    new = rig.log.reset()
    assert new != old[0]
    status, body, _ = rig.get(f"after={old[1]}&epoch={old[0]}")
    assert status == 409 and body["error"]["epoch"] == new
    rig.settle()                                                              # the log goes on from a new baseline
    assert rig.get(f"after=0&epoch={new}")[0] == 410                          # (the earlier entries are never served)
    assert rig.get(f"after={old[1]}&epoch={new}")[0] == 200


def test_retention_expiry_is_a_410_with_the_oldest_cursor_served(tmp_path):
    r = Rig(tmp_path)
    try:
        r.log.retention_s = 100.0
        r.settle()
        inc = r.incident()
        r.settle()
        old_head = r.log.head()
        r.clock.t += 500
        r.store.set_unit_status(uid(r.cad, "E63"), "OL", "Lt. Ruiz")
        r.settle()
        assert r.log.prune(force=True) == old_head                            # everything up to then is past retention
        status, body, _ = r.get("after=0")
        assert status == 410 and body["error"]["code"] == "cursor_too_old" and body["error"]["oldest"] == old_head
        conforms(body, 410)
        assert r.get(f"after={old_head}")[0] == 200                           # the oldest cursor is still served
        assert [c["seq"] for c in r.get(f"after={old_head}")[1]["changes"]][-1] == r.log.head()
    finally:
        r.close()


def test_the_log_is_bounded_in_rows_too(tmp_path):
    r = Rig(tmp_path)
    try:
        r.log.max_rows = 3
        r.settle()
        r.incident(("E63", "L31", "E60"))
        r.settle()
        assert r.log.head() > 3
        r.log.prune(force=True)
        assert len(r.log.since(0, 100)) == 3 and r.log.floor() == r.log.head() - 3
    finally:
        r.close()


# -- who sees what ---------------------------------------------------------

def test_the_kinds_and_a_per_person_predicate_narrow_what_is_returned(tmp_path):
    r = Rig(tmp_path, visible=lambda p, c: not (p == ME and c.kind == "unit"))
    try:
        r.settle()
        r.incident()
        r.settle()
        status, body, _ = r.get("after=0")
        assert body["changes"] and {c["kind"] for c in body["changes"]} == {"incident"}
        # the cursor still moves past the hidden
        assert body["cursor"] == body["head"]
        r.v1.resolver = lambda h: OTHER
        assert {c["kind"] for c in r.get("after=0")[1]["changes"]} == {"incident", "unit"}
        # another consumer's kinds (the machine feed)
        r.feed.kinds = frozenset({"unit"})
        assert {c["kind"] for c in r.get("after=0")[1]["changes"]} == {"unit"}
    finally:
        r.close()


# -- switches, auth, flags -------------------------------------------------

def test_switch_off_and_flag_off_are_404_and_no_resolver_or_log_runs(rig):
    for box in (Box(enabled=False), Box(stream=False)):
        resolved = []
        v1 = V1(switches=box.switches(), resolver=lambda h: resolved.append(1) or ME, changes=rig.feed)
        for path in ("/api/v1/changes", "/api/v1/stream"):
            assert v1.respond("GET", path, "after=0", {})[0] == 404
        assert resolved == []


def test_no_token_is_a_401_and_the_other_methods_are_405(rig):
    anon = V1(switches=rig.box.switches(), changes=rig.feed)
    for path in ("/api/v1/changes", "/api/v1/stream"):
        assert anon.respond("GET", path, "", {})[0] == 401
        assert rig.v1.respond("POST", path, "", {})[0] == 405


def test_the_routes_need_the_read_role_and_the_stream_flag():
    from sizeup.api.v1.routes import ROUTES
    got = {r.path: r for r in ROUTES}
    for p in ("/api/v1/changes", "/api/v1/stream"):
        assert (got[p].need, got[p].flag, got[p].role) == ("device", "stream", "read")


def test_a_fenced_task_answers_with_the_handover_signal_and_writes_nothing(rig):
    rig.incident()
    rig.settle()
    head = rig.log.head()
    rig.fence[0] = False
    with pytest.raises(FencedWrite):
        rig.get("after=0")                                                    # the server answers it as the 503
    with pytest.raises(FencedWrite):
        rig.get("", path="/api/v1/stream")
    rig.store.set_unit_status(uid(rig.cad, "L31"), "RS", "Lt. Ruiz")     # (the CAD's own fence is not this fence)
    assert rig.settle() == []
    rig.fence[0] = True
    assert rig.log.head() == head


def test_a_log_that_cannot_be_written_is_said_once_and_never_reaches_the_cad(tmp_path):
    said = []
    r = Rig(tmp_path, report=said.append)
    try:
        r.settle()
        r.log.append = lambda *a: (_ for _ in ()).throw(sqlite3.OperationalError("disk I/O error"))
        r.incident()
        assert r.settle() == [] and r.settle() == []
        assert said == ["api v1: the change log could not be written (OperationalError)"]
        assert r.store.q("SELECT count(*) AS n FROM incidents")[0]["n"] == 1
    finally:
        r.close()


# -- nothing at startup, nothing while the flag is off, lazily -------------

def test_nothing_is_made_or_written_until_the_flag_is_on(tmp_path):
    r = Rig(tmp_path, Box(stream=False), live=True)
    try:
        r.incident()
        r.store.set_unit_status(uid(r.cad, "E63"), "OL", "Lt. Ruiz")
        # no thread, either (a poke is synchronous)
        assert r.feed.recorder._thread is None
        assert not (tmp_path / "hub.sqlite").exists()
        assert r.feed.recorder.flush() == []
        assert not (tmp_path / "hub.sqlite").exists()
    finally:
        r.close()


def test_the_recorder_thread_writes_a_burst_of_commits_as_one_transaction(tmp_path):
    r = Rig(tmp_path, live=True, batch_s=1.0)
    try:
        # (the baseline's transaction is counted out)
        r.settle()
        before = r.log.commits
        # a burst of commits, well inside the window
        for _ in range(3):
            r.store.set_unit_status(uid(r.cad, "E63"), "RS", "Lt. Ruiz")
            r.store.set_unit_status(uid(r.cad, "E63"), "OL", "Lt. Ruiz")
        wait_for(lambda: r.log.head())
        assert [c.kind for c in r.log.since(0, 50)] == ["unit"]                # the last state, once: not six entries
        assert r.log.commits == before + 1                                     # and one transaction, not one a commit
        assert r.feed.recorder._thread.name == "v1-changelog"
    finally:
        r.close()


def test_a_cad_commit_never_waits_on_the_log(tmp_path):
    r = Rig(tmp_path, live=True)
    try:
        r.settle()
        t = time.time()
        for i in range(30):
            r.store.set_unit_status(uid(r.cad, "E63"), "RS" if i % 2 else "OL", "Lt. Ruiz")
        assert time.time() - t < 5                                              # (a poke is an Event.set)
    finally:
        r.close()


# -- the stream ------------------------------------------------------------

class Sse:
    """A client of /api/v1/stream over a real socket: events parsed as they come."""

    def __init__(self, port, path="/api/v1/stream", headers=None):
        self.conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        self.conn.request("GET", path, headers=headers or {})
        self.sock = self.conn.sock
        self.resp = self.conn.getresponse()
        self.status = self.resp.status
        self.buf = b""

    def event(self, timeout=5.0):
        """The next event as (name, id, data), skipping comments; None at the end of the stream."""
        self.sock.settimeout(timeout)
        while True:
            while b"\n\n" not in self.buf:
                chunk = self.resp.fp.read1(4096) if hasattr(self.resp.fp, "read1") else self.resp.read(1)
                if not chunk:
                    return None
                self.buf += chunk
            raw, self.buf = self.buf.split(b"\n\n", 1)
            fields = {}
            for line in raw.decode().split("\n"):
                if line.startswith(":") or not line:
                    continue
                k, _, v = line.partition(":")
                fields[k] = v.strip() if k != "data" else json.loads(v)
            if "event" in fields:
                return fields["event"], fields.get("id"), fields.get("data")

    def until(self, name, timeout=5.0):
        end = time.time() + timeout
        while time.time() < end:
            e = self.event(timeout)
            if e is None or e[0] == name:
                return e
        raise AssertionError(f"no {name} event")

    def close(self):
        self.resp.close()                       # (the response holds the socket too)
        self.conn.close()


@pytest.fixture
def hub(tmp_path):
    """A real WebServer over a real CAD, mobile on with the stream flag, a test resolver (the person is the
    X-Test-Device header). Its change feed is fast."""
    box = Box()
    clock = Clock()
    c = cad(tmp_path, clock)
    c.auto.set_mode("pcfd", "Lt. Ruiz")
    srv = WebServer("127.0.0.1", 0, {}, lambda: {}, lambda x: None, lambda i: False, cad=CadApi(c), role="hub",
                    mobile=box.switches(max_streams=3),
                    mobile_resolver=lambda h: Principal(h.get("X-Test-Device"), f"{h.get('X-Test-Device')}@example.org")
                    if h.get("X-Test-Device") else None)
    v1 = srv.httpd.RequestHandlerClass.v1
    v1.changes.heartbeat_s, v1.changes.tick_s, v1.changes.recorder.batch_s = 0.3, 0.05, 0.02
    v1.changes.visible, v1.changes.valid = everyone, signed_in
    v1.changes.prepare()                      # the recorders' first run (a reader is told 503 until it has been)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    h = type("Hub", (), {})()
    h.srv, h.box, h.cad, h.v1, h.feed, h.port = srv, box, c, v1, v1.changes, srv.httpd.server_address[1]
    h.path, h.clock = tmp_path, clock
    h.head = lambda: h.feed.log.head()
    yield h
    srv.shutdown()
    h.feed.close()


def dev(name="dev-1"):
    return {"X-Test-Device": name}


def wait_for(fn, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.02)
    raise AssertionError("timed out")


def test_the_stream_says_hello_then_each_change_with_its_cursor_and_server_time(hub):
    s = Sse(hub.port, headers=dev())
    assert s.status == 200 and s.resp.getheader("Content-Type") == "text/event-stream"
    name, id_, hello = s.event()
    assert name == "hello" and id_ == f"{hello['epoch']}-{hello['head']}" and hello["epoch"] == hub.feed.log.epoch and hello["server_time"] > 0
    inc = hub.cad.create({"type": "STRU", "address": "209 Westchester Ave", "operator": "Lt. Ruiz"})
    hub.cad.dispatch(inc["id"], {"unit_ids": [uid(hub.cad, "E63")], "operator": "Lt. Ruiz"})
    got = []
    while len(got) < 2:
        name, id_, d = s.event()
        if name == "change":
            got.append((id_, d))
    s.close()
    assert [d["seq"] for _, d in got] == sorted(d["seq"] for _, d in got)
    for id_, d in got:
        assert id_ == f"{d['epoch']}-{d['seq']}" and d["server_time"] > 0
        assert set(d) == {"seq", "epoch", "kind", "id", "rev", "at", "server_time"}
    assert {"incident", "unit"} & {d["kind"] for _, d in got}


def test_a_stream_resumes_from_last_event_id_with_what_it_missed_and_nothing_twice(hub):
    s = Sse(hub.port, headers=dev())
    s.event()
    hub.cad.create({"type": "STRU", "address": "5 Sample Way", "operator": "Lt. Ruiz"})
    first = s.until("change")
    s.close()
    wait_for(lambda: hub.v1.limits.streams() == 0)
    hub.cad.create({"type": "ALARM", "address": "8 Example Rd", "operator": "Lt. Ruiz"})        # while it was away
    wait_for(lambda: hub.head() > int(first[1].split("-")[1]))
    s2 = Sse(hub.port, headers={**dev(), "Last-Event-ID": first[1]})
    assert s2.status == 200
    name, _, hello = s2.event()
    assert name == "hello"
    nxt = s2.until("change")
    assert int(nxt[1].split("-")[1]) == int(first[1].split("-")[1]) + 1                         # the very next one
    s2.close()
    wait_for(lambda: hub.v1.limits.streams() == 0)
    # ?after= and ?epoch= do the same for a client that cannot set a header
    s3 = Sse(hub.port, f"/api/v1/stream?after={first[1].split('-')[1]}&epoch={hub.feed.log.epoch}", dev())
    assert s3.until("change")[1] == nxt[1]
    s3.close()


def test_resume_with_the_wrong_epoch_or_too_old_is_refused_before_the_stream_opens(hub):
    hub.cad.create({"type": "STRU", "address": "5 Sample Way", "operator": "Lt. Ruiz"})
    wait_for(lambda: hub.head())
    s = Sse(hub.port, headers={**dev(), "Last-Event-ID": f"badepoch0000-{hub.head()}"})
    assert s.status == 409 and json.loads(s.resp.read())["error"]["code"] == "epoch_changed"
    s = Sse(hub.port, headers={**dev(), "Last-Event-ID": "garbage"})
    assert s.status == 400
    hub.feed.log.max_rows = 1
    hub.cad.create({"type": "STRU", "address": "6 Sample Way", "operator": "Lt. Ruiz"})
    wait_for(lambda: hub.head() >= 2)
    hub.feed.log.prune(force=True)
    s = Sse(hub.port, f"/api/v1/stream?after=0&epoch={hub.feed.log.epoch}", dev())
    body = json.loads(s.resp.read())
    assert s.status == 410 and body["error"]["code"] == "cursor_too_old" and body["error"]["oldest"] >= 1


def test_a_reset_ends_an_open_stream_so_the_app_resnapshots(hub):
    s = Sse(hub.port, headers=dev())
    s.event()
    hub.feed.log.reset()
    e = s.until("close")
    assert e[2]["reason"] == "epoch_changed"
    assert s.event() is None
    s.close()


def test_a_heartbeat_comes_when_idle_and_moves_no_cursor(hub):
    s = Sse(hub.port, headers=dev())
    s.event()
    t = time.time()
    name, id_, d = s.event(3)
    assert name == "heartbeat" and id_ is None and d["server_time"] > 0 and time.time() - t < 2
    name2, _, _ = s.event(3)
    assert name2 == "heartbeat"
    s.close()


def test_the_default_heartbeat_is_fifteen_seconds_and_nothing_else_is_pushed_idle():
    from sizeup.api.v1.changelog import Feed as F
    assert F(ChangeLog(":memory:")).heartbeat_s == 15.0


def test_a_stream_holds_no_request_slot_and_the_console_still_answers(hub):
    s = [Sse(hub.port, headers=dev(f"dev-{i}")) for i in range(2)]
    for x in s:
        x.event()
    c = http.client.HTTPConnection("127.0.0.1", hub.port, timeout=5)
    c.request("GET", "/api/v1/meta")
    assert c.getresponse().status == 200
    assert hub.v1.limits.enter() and (hub.v1.limits.leave() or True)
    for x in s:
        x.close()


def test_a_slow_clients_queue_is_bounded_at_256_and_it_is_dropped_not_buffered(tmp_path):
    r = Rig(tmp_path, queue=256)
    try:
        r.settle()
        assert Feed(r.log).queue == 256                                                      # the real bound
        sub = r.feed.subscribe()
        r.feed._notify([Change(i, "unit", "1", "a" * 16, 1.0) for i in range(1, 257)])       # exactly the bound: kept
        assert not sub.dropped and len(sub.get(0.01)) == 256
        r.feed._notify([Change(i, "unit", "1", "a" * 16, 1.0) for i in range(257, 514)])     # one more than it holds
        assert sub.dropped and sub.get(0.01) == []
    finally:
        r.close()


def test_a_dropped_stream_ends_with_a_reason_and_resumes_from_the_database(hub):
    s = Sse(hub.port, headers=dev())
    s.event()
    wait_for(lambda: hub.feed._subs)
    # a burst past 256: no manual flag
    hub.feed._notify([Change(i, "unit", "1", "a" * 16, 1.0) for i in range(1, 300)])
    e = s.until("close")
    assert e[2]["reason"] == "slow"
    s.close()
    wait_for(lambda: hub.v1.limits.streams() == 0)
    for i in range(1, 5):
        hub.cad.create({"type": "STRU", "address": f"{i} Sample Way", "operator": "Lt. Ruiz"})
    wait_for(lambda: hub.head() >= 4)
    s2 = Sse(hub.port, headers={**dev(), "Last-Event-ID": f"{hub.feed.log.epoch}-0"})
    assert s2.status == 200
    assert s2.until("change")                                # everything it missed is served
    s2.close()


def test_a_fenced_hub_refuses_a_stream_with_the_503_and_an_open_one_ends_cleanly(hub):
    lease = [True]
    hub.srv.gate.fence = type("F", (), {"ok": staticmethod(lambda: lease[0])})()
    hub.feed.fence_ok = lambda: lease[0]
    s = Sse(hub.port, headers=dev())
    assert s.status == 200
    s.event()
    lease[0] = False
    e = s.until("close")
    assert e[2]["reason"] == "handover"
    assert s.event() is None
    s.close()
    wait_for(lambda: hub.v1.limits.streams() == 0)
    s = Sse(hub.port, headers=dev())
    body = json.loads(s.resp.read())
    assert s.status == 503 and body["error"]["code"] == "updating" and s.resp.getheader("Retry-After") == "2"
    c = http.client.HTTPConnection("127.0.0.1", hub.port, timeout=5)
    c.request("GET", "/api/v1/changes?after=0", headers=dev())
    assert c.getresponse().status == 503


def test_a_drain_ends_the_streams(hub):
    s = Sse(hub.port, headers=dev())
    s.event()
    hub.cad.create({"type": "STRU", "address": "5 Sample Way", "operator": "Lt. Ruiz"})
    hub.srv.drain(2)
    e = s.until("close")
    assert e[2]["reason"] == "stopping"
    s.close()


def test_turning_the_flag_or_the_switch_off_ends_an_open_stream_and_the_route_is_a_404(hub):
    s = Sse(hub.port, headers=dev())
    s.event()
    hub.box.flags["stream"] = False
    assert s.until("close")[2]["reason"] == "stopping"
    s.close()
    assert Sse(hub.port, headers=dev()).status == 404
    c = http.client.HTTPConnection("127.0.0.1", hub.port, timeout=5)
    c.request("GET", "/api/v1/changes", headers=dev())
    assert c.getresponse().status == 404
    hub.box.flags["stream"] = True
    s = Sse(hub.port, headers=dev())
    s.event()
    hub.box.enabled = False
    assert s.until("close")[2]["reason"] == "stopping"
    s.close()


def test_the_stream_carries_only_what_the_person_may_see(hub):
    hub.feed.visible = lambda p, c: c.kind == "incident"
    s = Sse(hub.port, headers=dev())
    s.event()
    inc = hub.cad.create({"type": "STRU", "address": "209 Westchester Ave", "operator": "Lt. Ruiz"})
    hub.cad.dispatch(inc["id"], {"unit_ids": [uid(hub.cad, "E63")], "operator": "Lt. Ruiz"})
    kinds, raw = set(), ""
    end = time.time() + 1.5
    while time.time() < end:
        e = s.event(1.0)
        if e and e[0] == "change":
            kinds.add(e[2]["kind"])
            raw += json.dumps(e[2])
    s.close()
    assert kinds == {"incident"} and "Westchester" not in raw


def test_head_and_the_station_and_no_token(hub):
    c = http.client.HTTPConnection("127.0.0.1", hub.port, timeout=5)
    c.request("GET", "/api/v1/stream")
    assert c.getresponse().status == 401
    c = http.client.HTTPConnection("127.0.0.1", hub.port, timeout=5)
    c.request("HEAD", "/api/v1/stream", headers=dev())
    r = c.getresponse()
    assert r.status == 200 and r.getheader("Content-Type") == "text/event-stream" and r.read() == b""
    wait_for(lambda: hub.v1.limits.streams() == 0)


def test_changes_through_the_server_validates_against_the_spec(hub):
    hub.cad.create({"type": "STRU", "address": "5 Sample Way", "operator": "Lt. Ruiz"})
    wait_for(lambda: hub.head())
    c = http.client.HTTPConnection("127.0.0.1", hub.port, timeout=5)
    c.request("GET", f"/api/v1/changes?after=0&epoch={hub.feed.log.epoch}", headers=dev())
    r = c.getresponse()
    body = json.loads(r.read())
    assert r.status == 200 and r.getheader("Cache-Control") == "no-store"
    conforms(body, 200)


def test_a_stream_that_raises_is_a_clean_end_and_gives_its_slot_back(tmp_path):
    r = Rig(tmp_path)
    try:
        r.settle()
        status, body, ctype, h = r.v1.respond("GET", "/api/v1/stream", "", {})
        assert status == 200 and ctype == "text/event-stream" and r.v1.limits.streams() == 1

        def write(b):
            raise BrokenPipeError
        with pytest.raises(BrokenPipeError):
            body.run(write)
        body.close()
        body.close()                                                                  # once, however many times
        assert r.v1.limits.streams() == 0 and not r.feed._subs
    finally:
        r.close()


# -- cost and startup ------------------------------------------------------

def test_the_log_costs_a_few_wal_frames_per_batch_and_startup_writes_nothing(tmp_path, capsys):
    """Litestream ships each WAL frame (a 4 KB page): the cost of N changes on a seeded hub.sqlite, in one batch and one
    change at a time, and a hub start afterwards (init_state) still writes next to nothing."""
    from sizeup.app import init_state
    from sizeup.cloud.hubstore import MonitorDb
    from tests.test_startup_writes import STEADY_FRAMES, hub_with_a_radio_log, wal_frames_written
    cfg, paths = hub_with_a_radio_log(tmp_path)
    hub = paths[1]
    assert hub.name == "hub.sqlite"
    clock = Clock()
    log = ChangeLog(hub, clock=clock)
    # the three tables, made on first use
    first = wal_frames_written([hub], lambda: log.head())["hub"]
    assert first <= 12
    log.baseline([("unit", str(i), "0" * 16) for i in range(250)], ["unit"])                  # a board's heads, once
    n = 100
    entries = [("unit", str(i), f"{i:016x}") for i in range(n)]
    batch = wal_frames_written([hub], lambda: log.append(entries))["hub"]
    rev = [0]

    def one_by_one():
        for i in range(n):
            rev[0] += 1
            log.append([("unit", str(i), f"{rev[0] + 1000:016x}")])
    single = wal_frames_written([hub], one_by_one)["hub"]
    print(f"WAL frames on a seeded hub.sqlite: first use {first}; {n} changes in one batch {batch} "
          f"({batch / n:.2f} per change); {n} changes one transaction each {single} ({single / n:.2f} per change)")
    # a batch shares pages; alone: a few
    assert batch <= n // 4 + 6 and single <= 4 * n
    log.close()
    assert wal_frames_written(paths, lambda: init_state(cfg))["hub"] <= STEADY_FRAMES      # a start writes nothing
    # an older release opens it as before
    MonitorDb(hub).db.close()
    names = {r[0] for r in sqlite3.connect(hub).execute("SELECT name FROM sqlite_master")}
    assert names >= {"traffic", "mobile_changelog"}


def test_a_hub_start_with_mobile_off_makes_no_table_and_writes_nothing(tmp_path):
    from sizeup.app import init_state
    from tests.test_startup_writes import hub_with_a_radio_log, wal_frames_written
    cfg, paths = hub_with_a_radio_log(tmp_path)
    before = {r[0] for r in sqlite3.connect(paths[1]).execute("SELECT name FROM sqlite_master")}
    wal_frames_written(paths, lambda: init_state(cfg))
    assert {r[0] for r in sqlite3.connect(paths[1]).execute("SELECT name FROM sqlite_master")} == before
    assert not [n for n in before if "changelog" in n]


def test_the_server_makes_the_feed_only_for_a_file_database_and_never_for_a_station(tmp_path):
    c = cad(tmp_path, Clock())
    mem = cad(None, Clock())
    for role, cd, want in (("hub", c, True), ("station", c, False), ("hub", mem, False)):
        srv = WebServer("127.0.0.1", 0, {}, lambda: {}, lambda x: None, lambda i: False, cad=CadApi(cd), role=role)
        assert (srv.httpd.RequestHandlerClass.v1.changes is not None) is want, (role, cd.store.path)
        srv.httpd.server_close()
    assert not (tmp_path / "hub.sqlite").exists()                  # (and a server that only started made no file)


# -- review round 1: locks, restores, fail closed, cursors -----------------

def test_a_commit_while_the_baseline_scans_never_deadlocks_the_cad(tmp_path):
    """A request-side baseline waits for the CAD's lock inside its scan while a CAD commit (which holds that lock) pokes
    the recorder: the poke must never wait on anything the baseline holds. Both threads must finish."""
    r = Rig(tmp_path, live=True)
    in_scan = threading.Event()
    r.feed.recorder.follow = [(k, lambda heads, scan=scan: (in_scan.set(), scan(heads))[1])
                              for k, scan in r.feed.recorder.follow]
    prepare = r.feed.recorder.prepare

    holds_cad_lock = threading.Event()

    def commit():
        with r.store.tx() as db:                      # holds the CAD's lock...
            db.execute("UPDATE units SET notes = notes")
            holds_cad_lock.set()
            assert in_scan.wait(10)                   # ...until the baseline is about to call into the CAD...
            time.sleep(0.3)                           # ...and is blocked on that lock. (The one sleep: nothing outside
            #                                           sqlite can say "blocked on a lock"; the commit's poke follows.)
    b = threading.Thread(target=commit, daemon=True)
    a = threading.Thread(target=prepare, daemon=True)
    b.start()
    assert holds_cad_lock.wait(10)                    # the baseline starts only once the commit holds the CAD's lock
    a.start()
    a.join(10)
    b.join(10)
    stuck = a.is_alive() or b.is_alive()
    if not stuck:
        r.close()                                     # (a deadlocked rig is left: closing waits on its locks)
    assert not stuck, "the CAD's commit and the baseline wait on each other"


def make_old_copy(hub_path: Path, to: Path) -> None:
    """A consistent copy of hub.sqlite as it is now (what a Litestream restore of an older point would give back)."""
    src, dst = sqlite3.connect(hub_path), sqlite3.connect(to)
    src.backup(dst)
    src.close()
    dst.close()


def swap_in(new: Path, hub_path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        Path(f"{hub_path}{suffix}").unlink(missing_ok=True)
    new.rename(hub_path)


def next_task(r: Rig) -> Rig:
    """The next task on the same CAD and the (possibly restored) hub.sqlite: a new log, feed and V1, prepared."""
    r.log = ChangeLog(r.path / "hub.sqlite", clock=r.clock)
    r.feed = Feed(r.log, cad_follow(r.reads), lambda: True, visible=everyone, valid=signed_in)
    r.feed.bind(r.store)
    r.v1 = V1(switches=r.box.switches(), resolver=lambda h: ME, cad=r.cad, changes=r.feed, log=lambda m: None)
    r.feed.recorder.prepare()
    return r


def test_the_feed_fails_closed_until_a_visibility_predicate_is_supplied(tmp_path):
    r = Rig(tmp_path, visible=None)
    try:
        r.settle()
        r.incident()
        r.settle()
        assert not r.feed.serving() and not r.feed.allowed(ME, Change(1, "unit", "1", "a" * 16, 1.0))
        for path in ("/api/v1/changes", "/api/v1/stream"):
            status, body, h = r.get("after=0", path=path)
            assert status == 503 and body["error"]["code"] == "unavailable" and h["Retry-After"] == "30"
        r.feed.visible = everyone
        assert r.get("after=0")[0] == 200
    finally:
        r.close()


def test_the_first_reader_is_told_to_retry_while_the_recorder_makes_the_baseline(tmp_path):
    r = Rig(tmp_path, live=True)
    try:
        status, body, h = r.get("after=0")
        assert status == 503 and body["error"]["code"] == "unavailable" and h["Retry-After"] == "1"
        assert body["error"]["retry_after_s"] == 1                                  # the header says what the body says
        wait_for(lambda: r.feed.recorder.ready)
        assert r.get("")[0] == 200
    finally:
        r.close()


@pytest.mark.parametrize("after", ["1_0", "+5", "%205", "5%20", "%EF%BC%95", "1e2", "0x10", "9" * 19])
def test_a_cursor_is_digits_and_nothing_else(rig, after):
    status, body, _ = rig.get(f"after={after}")
    assert status == 400 and body["error"]["code"] == "bad_cursor"
    assert rig.get(f"after=0&limit={after}")[0] == 400


def test_limits_the_largest_and_the_default(rig):
    rig.incident(("E63", "L31", "E60"))
    rig.settle()
    assert rig.get("after=0&limit=500")[0] == 200 and rig.get("after=0&limit=501")[0] == 400
    status, body, _ = rig.get("after=0")
    assert status == 200 and len(body["changes"]) <= 100 and body["head"] == rig.log.head()


def test_an_open_stream_is_cut_off_when_its_device_is_no_longer_valid(hub, monkeypatch):
    import sizeup.api.v1.stream as stream
    monkeypatch.setattr(stream, "VALID_EVERY_S", 0.05)
    s = Sse(hub.port, headers=dev())
    s.event()
    hub.feed.valid = lambda p: False                                                # revoked in Settings, mid-stream
    assert s.until("close")[2]["reason"] == "revoked"
    s.close()


def test_a_long_replay_looks_at_its_stop_conditions_between_pages(rig, monkeypatch):
    import sizeup.api.v1.stream as stream
    monkeypatch.setattr(stream, "BACKLOG_ROWS", 1)
    rig.incident(("E63", "L31", "E60"))
    rig.settle()
    assert rig.log.head() >= 4
    status, body, _, _ = rig.v1.respond("GET", "/api/v1/stream", f"after=0&epoch={rig.log.epoch}", {})
    written = []
    why = body.run(lambda raw: written.append(raw), lambda: len([w for w in written if b"event: change" in w]) >= 2)
    body.close()
    assert why == "stopping" and len([w for w in written if b"event: change" in w]) == 2     # not the whole log


def test_the_recorder_reads_nothing_when_the_cad_has_not_committed(rig):
    scans = []
    rig.feed.recorder.follow = [(k, lambda heads, scan=scan: (scans.append(k), scan(heads))[1])
                                for k, scan in rig.feed.recorder.follow]
    # (no dispatch: no voice render)
    rig.cad.create({"type": "STRU", "address": "5 Sample Way", "operator": "Lt. Ruiz"})
    rig.settle()
    n = len(scans)
    assert n >= 2 and rig.settle() == [] and rig.settle() == [] and len(scans) == n           # no commit: no scan
    rig.store.set_unit_status(uid(rig.cad, "E63"), "OL", "Lt. Ruiz")
    rig.settle()
    assert len(scans) > n


def test_a_prune_pass_deletes_at_most_its_batch_and_goes_on_at_the_next(tmp_path, monkeypatch):
    import sizeup.api.v1.changelog as cl
    monkeypatch.setattr(cl, "PRUNE_ROWS", 3)
    log = ChangeLog(tmp_path / "hub.sqlite", max_rows=2)
    log.append([("unit", str(i), f"{i:016x}") for i in range(10)])
    got = [log.prune(force=True) for _ in range(4)]
    assert got == [3, 3, 2, 0] and log.floor() == 8 and len(log.since(0, 100)) == 2
    log.close()


def test_a_closed_log_is_not_reopened(tmp_path):
    from sizeup.api.v1.changelog import ChangeLogClosed
    log = ChangeLog(tmp_path / "hub.sqlite")
    assert log.head() == 0
    log.close()
    with pytest.raises(ChangeLogClosed):
        log.head()
    log.close()                                                                     # (again: nothing)


def test_commit_listeners_never_fail_a_commit_and_a_rollback_calls_none(tmp_path):
    c = cad(tmp_path, Clock())
    store = c.store
    calls = []

    def boom():
        calls.append("boom")
        raise RuntimeError("a listener's bug")
    store.commit_listeners.extend([boom, lambda: calls.append("second")])
    with store.tx() as db:
        db.execute("UPDATE units SET notes = notes")
    assert calls == ["boom", "second"]                                              # later listeners still run
    calls.clear()
    with pytest.raises(ValueError):
        with store.tx() as db:
            db.execute("UPDATE units SET notes = notes")
            raise ValueError("rolled back")
    assert calls == []
    store.commit_listeners.clear()
    with store.tx() as db:                                                          # no listeners: nothing to call
        db.execute("UPDATE units SET notes = notes")
    store.shutdown()


def test_an_unavailable_answer_carries_a_retry_after_header_that_matches_its_body(rig):
    v1 = V1(switches=Box().switches(), resolver=lambda h: ME, cad=rig.cad, changes=None)
    status, body, _, h = v1.respond("GET", "/api/v1/changes", "", {})
    assert status == 503 and h["Retry-After"] == str(json.loads(body)["error"]["retry_after_s"]) == "30"


def test_the_feed_is_served_only_with_both_a_visibility_predicate_and_a_device_check(tmp_path):
    r = Rig(tmp_path, valid=None)
    try:
        r.settle()
        assert not r.feed.serving()                                   # visible without valid: still closed
        for path in ("/api/v1/changes", "/api/v1/stream"):
            status, body, h = r.get("after=0", path=path)
            assert status == 503 and body["error"]["code"] == "unavailable"
        r.feed.valid = signed_in
        assert r.feed.serving() and r.get("after=0")[0] == 200
        r.feed.visible = None
        assert not r.feed.serving()
    finally:
        r.close()


def test_extra_fields_are_in_the_envelope_by_keyword_only(rig):
    from sizeup.api.v1.errors import body, envelope
    assert envelope("epoch_changed", "m", extra={"epoch": "abc"}) == {"error": {"code": "epoch_changed", "message": "m",
                                                                                 "epoch": "abc"}}
    with pytest.raises(TypeError):
        envelope("c", "m", 5, {"epoch": "abc"})                       # not positional: a merge cannot misplace it
    assert json.loads(body("cursor_too_old", "m", extra={"oldest": 7}))["error"]["oldest"] == 7
    _, b, _ = rig.get("after=1&epoch=deadbeef0000")
    assert b["error"]["epoch"] == rig.log.epoch
    rig.incident()
    rig.settle()
    rig.log.retention_s = 1.0
    rig.clock.t += 10
    rig.store.set_unit_status(uid(rig.cad, "E63"), "OL", "Lt. Ruiz")
    rig.settle()
    rig.log.prune(force=True)
    _, b, _ = rig.get("after=0")
    assert b["error"]["code"] == "cursor_too_old" and b["error"]["oldest"] == rig.log.floor() > 0


def test_a_stream_whose_feed_is_closed_under_it_says_stopping(rig):
    status, body, _, _ = rig.v1.respond("GET", "/api/v1/stream", "", {})
    written = []

    def write(raw):
        written.append(raw)
        if b"event: hello" in raw:
            rig.feed.log.close()                                      # the drain closes the log under the open stream
    why = body.run(write)
    body.close()
    assert why == "stopping" and b'"reason":"stopping"' in written[-1]


# -- the log's rev is the rev the reads serve (phase B) --------------------------------------------------------------

def read(hub, path):
    c = http.client.HTTPConnection("127.0.0.1", hub.port, timeout=10)
    c.request("GET", path, headers=dev())
    r = c.getresponse()
    return r.status, json.loads(r.read())


def quiet(hub):
    """The CAD has stopped committing and the recorder has caught up with it."""
    wait_for(lambda: hub.feed.recorder._seen_version == hub.cad.store.state_rev)
    time.sleep(0.1)
    return hub.feed.recorder._seen_version == hub.cad.store.state_rev


def test_the_logs_rev_is_the_rev_the_reads_serve_for_units_and_incidents(hub):
    hub.box.flags["reads"] = True
    e63 = uid(hub.cad, "E63")
    inc = hub.cad.create({"type": "STRU", "address": "209 Westchester Ave", "operator": "Lt. Ruiz"})
    hub.cad.store.assign(inc["id"], [e63], "Lt. Ruiz")                      # (no dispatch: no async voice render)
    hub.cad.store.set_unit_status(uid(hub.cad, "L31"), "RS", "Lt. Ruiz")
    assert quiet(hub)
    hub.clock.t += 2.0                                                       # past reads' 1 s list-cache floor
    status, units = read(hub, "/api/v1/units?limit=500")
    assert status == 200 and len(units["items"]) > 100
    heads = hub.feed.log.heads()
    for u in units["items"]:
        assert heads[("unit", u["id"])] == u["rev"], u["name"]              # every unit, the ones that changed included
    status, incs = read(hub, "/api/v1/incidents")
    assert status == 200 and incs["items"]
    for i in incs["items"]:
        assert heads[("incident", i["id"])] == i["rev"]
    changed = {(c.kind, c.id): c.rev for c in hub.feed.log.since(0, 100)}
    assert changed[("incident", str(inc["id"]))] == next(i["rev"] for i in incs["items"] if i["id"] == str(inc["id"]))
    assert changed[("unit", str(e63))] == next(u["rev"] for u in units["items"] if u["id"] == str(e63))
    # the snapshot's items carry the same revs
    status, snap = read(hub, "/api/v1/snapshot")
    assert status == 200 and snap["incidents"] and snap["units"]
    for i in snap["incidents"]:
        assert heads[("incident", i["id"])] == i["rev"]
    for u in snap["units"]:
        assert heads[("unit", u["id"])] == u["rev"]


def test_a_field_the_api_does_not_show_is_not_a_change_and_the_log_never_hashes_a_raw_row(hub):
    hub.box.flags["reads"] = True
    e63 = uid(hub.cad, "E63")
    inc = hub.cad.create({"type": "STRU", "address": "209 Westchester Ave", "operator": "Lt. Ruiz"})
    assert quiet(hub)
    head, entries = hub.head(), len(hub.feed.log.since(0, 1000))
    with hub.cad.store.tx() as db:                                           # raw columns reads' output leaves out
        db.execute("UPDATE units SET notes = 'bring the key' WHERE id = ?", (e63,))
        db.execute("UPDATE incidents SET caller_name = 'A. Caller', phone = '555-0100' WHERE id = ?", (inc["id"],))
    assert quiet(hub)
    assert hub.head() == head and len(hub.feed.log.since(0, 1000)) == entries     # no entry: the output is the same
    hub.clock.t += 2.0
    _, units = read(hub, "/api/v1/units?limit=500")
    assert hub.feed.log.heads()[("unit", str(e63))] == next(u["rev"] for u in units["items"] if u["id"] == str(e63))
    with hub.cad.store.tx() as db:                                           # a field it does show is
        db.execute("UPDATE units SET title = 'Duty Officer' WHERE id = ?", (e63,))
    assert quiet(hub)
    assert hub.head() == head + 1


def test_a_note_on_a_seeded_incident_is_a_new_log_entry_with_the_reads_rev(hub):
    hub.box.flags["reads"] = True
    first = hub.cad.create({"type": "STRU", "address": "209 Westchester Ave", "operator": "Lt. Ruiz"})
    other = hub.cad.create({"type": "ALARM", "address": "8 Example Rd", "operator": "Lt. Ruiz"})
    assert quiet(hub)
    seen = len(hub.feed.log.since(0, 1000))
    hub.cad.store.note(first["id"], "Primary search under way", "Lt. Ruiz")
    assert quiet(hub)
    hub.clock.t += 2.0                                                       # past reads' 1 s list-cache floor
    new = hub.feed.log.since(0, 1000)[seen:]
    assert [(c.kind, c.id) for c in new] == [("incident", str(first["id"]))]  # that incident only, and one entry
    status, incs = read(hub, "/api/v1/incidents")
    revs = {i["id"]: i["rev"] for i in incs["items"]}
    assert status == 200 and new[0].rev == revs[str(first["id"])]
    assert hub.feed.log.heads()[("incident", str(other["id"]))] == revs[str(other["id"])]


def test_an_incident_deleted_outright_is_dropped_from_the_heads_without_an_entry(rig):
    inc = rig.cad.create({"type": "STRU", "address": "209 Westchester Ave", "operator": "Lt. Ruiz"})
    rig.settle()
    key = ("incident", str(inc["id"]))
    assert key in rig.log.heads()
    head = rig.log.head()
    with rig.store.tx() as db:                             # (not a CAD operation: the rows are simply gone)
        db.execute("DELETE FROM events WHERE incident_id = ?", (inc["id"],))
        db.execute("DELETE FROM assignments WHERE incident_id = ?", (inc["id"],))
        db.execute("DELETE FROM incidents WHERE id = ?", (inc["id"],))
    # dropped, and no "gone" entry (an incident that leaves the list is not a deletion)
    assert rig.settle() == [] and key not in rig.log.heads() and rig.log.head() == head


# -- a new epoch at every start; the log only reads cad.sqlite -------------------------------------------------------

def test_every_start_of_the_log_is_a_new_epoch_and_an_old_cursor_is_a_409(tmp_path):
    r = Rig(tmp_path)
    r.settle()
    r.incident()
    r.settle()
    epoch, head = r.log.epoch, r.log.head()
    assert head > 0 and r.get(f"after={head}")[0] == 200
    r.feed.close()
    r.log.close()
    try:
        next_task(r)                                          # the same databases, a new start
        assert r.log.epoch != epoch
        status, body, _ = r.get(f"after={head}&epoch={epoch}")
        assert status == 409 and body["error"]["code"] == "epoch_changed" and body["error"]["epoch"] == r.log.epoch
        # a new cursor starts at the head: nothing of before is served
        assert r.get("")[1]["cursor"] >= head
        assert r.get("after=0")[0] == 410    # (old rows are never served)
    finally:
        r.close()


def test_a_hub_database_restored_behind_after_a_crash_cannot_hand_out_a_seq_twice(tmp_path):
    """Litestream gives back hub.sqlite about a second behind, with a lower sqlite_sequence, and the new process would
    have numbered new entries from there: a phone at an old seq must be refused, not told "nothing new"."""
    r = Rig(tmp_path)
    r.settle()
    u1, u2, u5 = (uid(r.cad, n) for n in ("E63", "L31", "E60"))
    r.store.set_unit_status(u1, "RS", "Lt. Ruiz")
    r.settle()                                                # A logs u1 -> seq 1
    make_old_copy(tmp_path / "hub.sqlite", tmp_path / "behind.sqlite")      # ...what the replica has when A crashes
    r.store.set_unit_status(u1, "OL", "Lt. Ruiz")
    r.store.set_unit_status(u2, "RS", "Lt. Ruiz")
    r.settle()                                                # u1 -> 2, u2 -> 3
    epoch_a, cursor = r.log.epoch, r.log.head()
    assert cursor == 3
    r.feed.close()
    r.log.close()
    swap_in(tmp_path / "behind.sqlite", tmp_path / "hub.sqlite")             # B starts on the restored file
    try:
        next_task(r)
        r.store.set_unit_status(u1, "AV", "Lt. Ruiz")
        r.store.set_unit_status(u5, "RS", "Lt. Ruiz")        # a dispatcher changes u5 after the failover
        r.settle()
        assert r.log.epoch != epoch_a
        status, body, _ = r.get(f"after={cursor}&epoch={epoch_a}")                # the phone resumes with <A>-3
        # ...and resnapshots: it does not miss u5
        assert status == 409 and body["error"]["code"] == "epoch_changed"
        status, body, _ = r.get("after=0&epoch=" + r.log.epoch)
        # (nothing of A's or the restored file's rows is served)
        assert status == 410
    finally:
        r.close()


def tables_of(store) -> dict:
    """Every table of the CAD's database, every row in rowid order: its whole content, to compare."""
    out = {}
    for t in [r["name"] for r in store.q("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]:
        try:
            out[t] = store.q(f'SELECT * FROM "{t}" ORDER BY rowid')
        except sqlite3.OperationalError:                      # (a WITHOUT ROWID table)
            out[t] = store.q(f'SELECT * FROM "{t}"')
    return out


def test_the_log_only_reads_cad_sqlite_nothing_is_ever_written_to_it(tmp_path):
    r = Rig(tmp_path, live=True, batch_s=0.05)
    try:
        # (the CAD's own writes first: the log is not running)
        r.box.flags["stream"] = False
        for n in ("E63", "L31"):
            r.store.set_unit_status(uid(r.cad, n), "RS", "Lt. Ruiz")
        r.cad.create({"type": "STRU", "address": "5 Sample Way", "operator": "Lt. Ruiz"})
        before, rev = tables_of(r.store), r.store.rev              # before the log is created, started or has flushed
        assert not r.feed.recorder.ready and r.feed.recorder._thread is None
        r.box.flags["stream"] = True
        r.feed.recorder.prepare()                                  # the log's first run: tables, baseline
        r.settle()                                                 # its first flush
        r.store.q("SELECT 1")                                      # (a read)
        r.get("after=0")
        r.get("")
        status, body, _, _ = r.v1.respond("GET", "/api/v1/stream", "", {})
        body.run(lambda raw: None, lambda: True)                   # opens and ends at once
        body.close()
        r.feed.close()                                             # the drain: the last batch, the end
        names = {x[0] for x in sqlite3.connect(tmp_path / "hub.sqlite").execute("SELECT name FROM sqlite_master")}
        assert "mobile_changelog" in names                         # (the log did run: its tables exist)
        assert tables_of(r.store) == before and r.store.rev == rev     # no row of cad.sqlite written, under any key
        assert not [t for t in before if "changelog" in t]
    finally:
        r.store.shutdown()


@pytest.mark.parametrize("query", ["after=57", "after=0", "after=1&epoch="])
def test_a_cursor_without_its_epoch_is_a_400(rig, query):
    status, body, _ = rig.get(query, epoch=False, path="/api/v1/changes")
    assert status == 400 and body["error"]["code"] == "bad_cursor"
    status, body, _ = rig.get(query, epoch=False, path="/api/v1/stream")
    assert status == 400 and body["error"]["code"] == "bad_cursor"
    conforms(body, 400, "/api/v1/stream")


def test_last_event_id_without_an_epoch_is_a_400(rig):
    for raw in ("57", "0"):
        status, body, _ = rig.get("", headers={"Last-Event-ID": raw}, path="/api/v1/stream")
        assert status == 400 and body["error"]["code"] == "bad_cursor"
    status, _, _ = rig.get("", headers={"Last-Event-ID": f"{rig.log.epoch}-0"}, path="/api/v1/stream")
    assert status == 200


def test_a_device_over_its_two_streams_gets_the_newest_and_its_oldest_is_closed(hub):
    a, b = Sse(hub.port, headers=dev("dev-1")), Sse(hub.port, headers=dev("dev-1"))
    assert (a.status, b.status) == (200, 200)
    a.event(), b.event()
    c = Sse(hub.port, headers=dev("dev-1"))                                  # a phone that came back on another network
    assert c.status == 200
    assert a.until("close")[2]["reason"] == "superseded"                    # the oldest ends, with its reason
    assert a.event() is None
    c.event()
    assert hub.v1.limits.streams() == 2                                       # b and c: the slot was handed over
    hb = b.until("heartbeat")                                                 # the middle one is untouched
    assert hb[0] == "heartbeat"
    for s in (a, b, c):
        s.close()
    wait_for(lambda: hub.v1.limits.streams() == 0)


def test_newest_wins_never_goes_past_the_global_cap(hub):
    d1 = [Sse(hub.port, headers=dev("dev-1")) for _ in range(2)]
    other = Sse(hub.port, headers=dev("dev-2"))                               # the global cap is 3
    assert other.status == 200 and hub.v1.limits.streams() == 3
    full = Sse(hub.port, headers=dev("dev-3"))
    body = json.loads(full.resp.read())
    assert full.status == 429 and body["error"]["code"] == "too_many_streams"
    assert full.resp.getheader("Retry-After") == "10"
    third = Sse(hub.port, headers=dev("dev-1"))                               # over its own two: replaces its oldest
    assert third.status == 200 and hub.v1.limits.streams() == 3
    assert d1[0].until("close")[2]["reason"] == "superseded"
    # eviction is per device: dev-2 is untouched
    assert other.until("heartbeat")[0] == "heartbeat"
    for s in (*d1, other, third):
        s.close()
    wait_for(lambda: hub.v1.limits.streams() == 0)


def test_a_scan_costs_the_same_however_long_the_calls_are_and_keeps_the_reads_rev(tmp_path):
    """20 open calls: the scan's SQLite work (counted, not timed) is the same at 10 chronology events each as at 2000,
    and its revs are the ones the reads serve."""
    from sizeup.api.v1.reads import Reads
    r = Rig(tmp_path)
    try:
        ids = [r.cad.create({"type": "STRU", "address": f"{n} Sample Way", "operator": "Lt. Ruiz"})["id"]
               for n in range(20)]

        def add(count, at):
            with r.store.tx() as db:
                db.executemany("INSERT INTO events (incident_id, unit_id, at, kind, text, operator, units, places) "
                               "VALUES (?, NULL, ?, 'note', 'a note', '', '', '')",
                               [(i, at + n) for i in ids for n in range(count)])

        def work():
            steps = [0]

            def tick():
                steps[0] += 1
            r.store.db.set_progress_handler(tick, 10)
            try:
                return dict(cad_follow(r.reads))["incident"]({}), steps[0]
            finally:
                r.store.db.set_progress_handler(None, 0)
        add(10, 1_791_400_000.0)
        _, short = work()
        add(1990, 1_791_400_100.0)
        add(1, 1.0)                        # entered last with the oldest time: still the newest id
        scan, long = work()
        assert long <= short * 1.1 + 10, (short, long)
        served = Reads(r.cad).incidents_all()
        assert scan == {v["id"]: v["rev"] for _, v in served}
        newest = r.store.one("SELECT MAX(id) AS m FROM events WHERE incident_id = ?", (ids[0],))["m"]
        assert next(v for _, v in served if v["id"] == str(ids[0]))["last_event_id"] == newest
    finally:
        r.close()


def test_radio_traffic_off_any_call_does_not_wake_the_scan(rig):
    scans = []
    rig.feed.recorder.follow = [("incident", lambda heads: scans.append(1) or {})]
    rig.touch()
    rig.settle()
    assert scans == [1]
    before = rig.store.rev
    with rig.store.tx() as db:
        rig.store.quiet_for_state()
        db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('test_quiet', '1')")
    assert rig.store.rev > before
    rig.settle()
    assert scans == [1]


def test_a_stopped_recorder_writes_nothing_more(rig):
    rig.incident()
    head = rig.log.head()
    rig.feed.recorder.poke()
    rig.feed.recorder.stop()
    assert rig.log.head() == head


def test_a_client_that_drops_before_its_first_change_resumes_from_the_hello(hub):
    s = Sse(hub.port, headers=dev())
    _, id_, _ = s.event()
    s.close()
    wait_for(lambda: hub.v1.limits.streams() == 0)
    hub.cad.create({"type": "STRU", "address": "5 Sample Way", "operator": "Lt. Ruiz"})        # while it was away
    wait_for(lambda: hub.head())
    s = Sse(hub.port, headers={**dev(), "Last-Event-ID": id_})
    assert s.until("change")[2]["seq"] == int(id_.split("-")[1]) + 1
    s.close()


@pytest.mark.parametrize("path", ["/api/v1/changes", "/api/v1/stream"])
def test_a_deactivated_person_is_told_nothing(hub, path):
    """The same 403 as the reads, from the next request on."""
    hub.cad.store.db.execute("INSERT INTO operators (name, email, role, active, created_at, updated_at) "
                             "VALUES ('Sample Person', 'dev-1@example.org', 'viewer', 0, 0, 0)")
    c = http.client.HTTPConnection("127.0.0.1", hub.port, timeout=5)
    c.request("GET", path, headers=dev())
    r = c.getresponse()
    assert r.status == 403 and json.loads(r.read())["error"]["code"] == "user_inactive"
    conforms_at = oas.response_schema(DOC, "GET", path, "403")
    assert conforms_at is not None


def test_deactivating_a_person_ends_their_open_stream(hub, monkeypatch):
    monkeypatch.setattr("sizeup.api.v1.stream.VALID_EVERY_S", 0.05)
    s = Sse(hub.port, headers=dev())
    s.event()
    hub.cad.store.db.execute("INSERT INTO operators (name, email, role, active, created_at, updated_at) "
                             "VALUES ('Sample Person', 'dev-1@example.org', 'viewer', 0, 0, 0)")
    assert s.until("close")[2]["reason"] == "revoked"
    s.close()


def test_a_stream_slot_is_released_exactly_once_when_evict_and_the_streams_own_end_race(tmp_path):
    """evict() (another request's thread) and the stream's own close() both reach close(): one release, never two."""
    from sizeup.api.v1.stream import Body
    barrier = threading.Barrier(2)
    released = []

    class Racy(Body):
        """Both threads read `_closed` together, as the old check-then-set let them: if the check and the set are not
        one step, both see False. (Under the fix the second waits on the lock, and the barrier times out.)"""
        @property
        def _closed(self):
            seen = self._c                          # read first, then wait for the other thread to have read
            try:
                barrier.wait(0.5)
            except threading.BrokenBarrierError:
                pass
            return seen

        @_closed.setter
        def _closed(self, v):
            self._c = v

    plan = stream_mod.StreamPlan(type("F", (), {"max_age_s": 1800})(), ME, None)
    body = Racy(plan, lambda: released.append(1), lambda: False)
    t = [threading.Thread(target=body.close), threading.Thread(target=body.evict)]
    for x in t:
        x.start()
    for x in t:
        x.join(10)
    assert not any(x.is_alive() for x in t) and released == [1]


# -- alarms: a mayday on the stream --------------------------------------------------------------------------------

def mayday(rig_or_cad, clock, tid="FG1-9", text="Engine 64 mayday mayday", **kw):
    return rig_or_cad.alarms.on_traffic(tx(tid, text, rig="E64", radio_id="6401", at=clock() - 5, **kw))


def listed(reads) -> dict:
    """What GET /api/v1/alarms lists now: id -> rev."""
    reads.alarms_changed()
    return {a["id"]: a["rev"] for a in reads.alarms_all()}


def test_an_alarms_entries_are_the_alarm_lists_own_ids_and_revs_from_raised_to_gone(rig):
    said: dict = {}

    def step() -> list:
        out = [c for c in rig.settle() if c.kind == "alarm"]
        for c in out:
            said[c.id] = c.rev
        assert {i: r for i, r in said.items() if r} == listed(rig.reads)
        return out

    inc = rig.incident(("E63",))
    step()
    a = mayday(rig.cad, rig.clock)
    aid = str(a["id"])
    assert [c.id for c in step()] == [aid]                                          # raised
    rig.cad.alarm_ack(a["id"], {"operator": "Lt. Ruiz"})
    assert [c.id for c in step()] == [aid]                                          # acknowledged
    rig.cad.alarm_clear(a["id"], {"operator": "Lt. Ruiz"})
    assert [c.id for c in step()] == [aid]                                          # cleared
    rig.clock.t += 13 * 3600                                                       # gone by time alone: no commit
    assert rig.settle() == [] or "alarm" not in {c.kind for c in rig.settle()}      # (a commit-gated look sees nothing)
    gone = rig.feed.alarm_recorder.flush(timed=True)
    assert [(c.id, c.rev) for c in gone] == [(aid, "")]
    said[aid] = ""
    step()
    assert inc


def test_an_alarm_linked_to_a_call_and_its_call_ending_stay_the_lists(rig):
    a = mayday(rig.cad, rig.clock)
    rig.settle()
    aid = str(a["id"])
    before = listed(rig.reads)[aid]
    inc = rig.incident(("E64",))
    with rig.store.tx() as db:
        db.execute("UPDATE alarms SET incident_id = ? WHERE id = ?", (inc["id"], a["id"]))
    out = {(c.kind, c.id): c.rev for c in rig.settle()}
    assert out[("alarm", aid)] == listed(rig.reads)[aid] != before
    rig.cad.alarm_ack(a["id"], {"operator": "Lt. Ruiz"})
    rig.cad.close(inc["id"], {"operator": "Lt. Ruiz", "disposition": "COMPLETE"})
    rig.settle()
    heads = {i: r for (k, i), r in rig.log.heads().items() if k == "alarm"}
    assert heads == listed(rig.reads)


def test_an_alarm_list_that_cannot_be_built_is_never_read_as_no_alarms(rig, monkeypatch):
    mayday(rig.cad, rig.clock)
    rig.settle()
    head = rig.log.head()
    monkeypatch.setattr(rig.cad, "alarms_state", lambda now=None: None)
    rig.touch()
    assert [c for c in rig.feed.alarm_recorder.flush()] == [] and rig.log.head() == head
    assert rig.feed.alarm_recorder._failures
    monkeypatch.undo()
    assert rig.feed.alarm_recorder.flush() == [] and not rig.feed.alarm_recorder._failures


def test_the_alarm_scan_writes_nothing_to_cad_sqlite(rig):
    mayday(rig.cad, rig.clock)

    def rows():
        names = [r[0] for r in rig.store.db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        return rig.store.db.total_changes, {n: [tuple(r) for r in rig.store.db.execute(f'SELECT * FROM "{n}"')]
                                            for n in names}
    before = rows()
    assert any(c.kind == "alarm" for c in rig.settle())
    rig.feed.alarm_recorder.flush(timed=True)
    assert rows() == before


def test_a_mayday_reaches_a_listener_in_a_second_with_the_unit_scan_stuck_and_the_get_is_fresh(hub):
    stuck, release = threading.Event(), threading.Event()

    def never(heads):
        stuck.set()
        release.wait(20)
        return {}
    hub.box.flags["reads"] = True
    hub.feed.recorder.follow, hub.feed.recorder.batch_s = [("incident", never)], 1.0
    try:
        s = Sse(hub.port, headers=dev())
        s.event()
        hub.cad.create({"type": "STRU", "address": "5 Sample Way", "operator": "Lt. Ruiz"})
        assert stuck.wait(5)
        assert read(hub, "/api/v1/alarms")[1]["items"] == []          # (the reads' cache now holds "no alarms")
        started = time.monotonic()
        a = mayday(hub.cad, hub.cad.clock)
        while True:
            e = s.until("change", timeout=1.0)
            if e[2]["kind"] == "alarm":
                break
        assert time.monotonic() - started < 1.0
        items = read(hub, "/api/v1/alarms")[1]["items"]
        assert [(i["id"], i["rev"]) for i in items] == [(str(a["id"]), e[2]["rev"])]
        s.close()
    finally:
        release.set()


def test_the_alarm_recorder_looks_again_by_itself_while_an_alarm_is_listed(tmp_path, monkeypatch):
    monkeypatch.setattr("sizeup.api.v1.changelog.ALARM_GAP_S", 0.01)
    monkeypatch.setattr("sizeup.api.v1.changelog.EXPIRY_S", 0.05)
    r = Rig(tmp_path, live=True)
    try:
        r.feed.prepare()
        a = mayday(r.cad, r.clock)
        wait_for(lambda: ("alarm", str(a["id"])) in r.log.heads())
        r.cad.alarm_clear(a["id"], {"operator": "Lt. Ruiz"})
        wait_for(lambda: r.feed.alarm_recorder._seen_version == r.store.state_rev)
        r.clock.t += 13 * 3600                                       # no commit from here on
        wait_for(lambda: ("alarm", str(a["id"])) not in r.log.heads())
        assert r.log.since(0, 500)[-1][1:4] == ("alarm", str(a["id"]), "")
    finally:
        r.close()


def test_an_acknowledged_mayday_is_not_gone_until_it_is_over(rig):
    """#1226: acknowledged with no all clear it stays listed (here: not held until All clear, on no call, for
    UNLINKED_S), so the log says nothing at 10 minutes and says it is gone when the list drops it."""
    from sizeup.cad import alarms as alarms_mod
    a = mayday(rig.cad, rig.clock)
    with rig.store.tx() as db:                                               # (as a button's with no words)
        db.execute("UPDATE alarms SET held = 0 WHERE id = ?", (a["id"],))
    rig.settle()
    rig.cad.alarm_ack(a["id"], {"operator": "Lt. Ruiz"})
    rig.settle()
    rig.clock.t += alarms_mod.RECENT_S + 60                                    # past the console's "just acknowledged"
    rig.feed.alarm_recorder.flush(timed=True)
    aid = str(a["id"])
    assert listed(rig.reads)[aid] == rig.log.heads()[("alarm", aid)]
    rig.clock.t += alarms_mod.UNLINKED_S
    assert [(c.id, c.rev) for c in rig.feed.alarm_recorder.flush(timed=True)] == [(aid, "")]
    assert listed(rig.reads) == {}


@pytest.mark.parametrize("answer", ["not an email", "below the role", "it fails"])
def test_an_open_stream_ends_when_the_handler_would_no_longer_let_the_request_in(hub, monkeypatch, answer):
    """The re-check is the handler's own rule (_forbidden: reads.standing, the route's role), not one of the stream's."""
    monkeypatch.setattr("sizeup.api.v1.stream.VALID_EVERY_S", 0.05)
    s = Sse(hub.port, headers=dev())
    s.event()

    def standing(principal):
        if answer == "it fails":
            raise RuntimeError("Settings cannot be read")
        return None if answer == "not an email" else {"active": True, "may": "nobody", "bootstrap": False,
                                                     "role": "viewer", "email": principal.email}
    monkeypatch.setattr(hub.v1.reads, "standing", standing)
    if answer == "below the role":
        monkeypatch.setattr("sizeup.rbac.allows", lambda st, need: False)
    assert s.until("close")[2]["reason"] == "revoked"
    s.close()


def test_a_stream_nobody_said_who_may_hold_is_closed(rig, monkeypatch):
    from sizeup.api.v1.stream import Body, StreamPlan
    monkeypatch.setattr("sizeup.api.v1.stream.VALID_EVERY_S", 0.0)
    written = []
    assert Body(StreamPlan(rig.feed, ME, None), lambda: None, lambda: False).run(written.append) == "revoked"


# -- what is announced is what the next read serves -----------------------------------------------------------------

@pytest.mark.parametrize("kind", ["incident", "unit"])
def test_a_read_after_a_change_is_never_the_older_list_even_with_another_rebuild_under_way(rig, kind):
    """In this order: phone B starts rebuilding the list (from the CAD as it was); two commits; the recorder's flush for
    them; B's build ends; phone A, told of the change, reads at once. The reads' clock is frozen, so without the drop
    A gets B's list for the whole rebuild floor."""
    reads = rig.v1.reads
    inc = rig.incident(("E63",))
    rig.settle()
    cache, read = {"incident": (reads._incidents, reads.incidents_all),
                   "unit": (reads._units, reads.units_all)}[kind]
    real, built, release = cache.build, threading.Event(), threading.Event()

    def slow():
        out = real()                                                      # what the CAD held before the commits
        cache.build = real
        built.set()
        assert release.wait(5)
        return out
    cache.build = slow
    b = threading.Thread(target=read)
    b.start()
    assert built.wait(5)
    sub = rig.feed.subscribe()
    if kind == "incident":
        rig.cad.note(inc["id"], {"text": "first", "operator": "Lt. Ruiz"})
        rig.cad.note(inc["id"], {"text": "second", "operator": "Lt. Ruiz"})
    else:
        rig.store.set_unit_status(uid(rig.cad, "L31"), "RS", "Lt. Ruiz")
        rig.store.set_unit_status(uid(rig.cad, "L31"), "OL", "Lt. Ruiz")
    flush = threading.Thread(target=rig.feed.recorder.flush)
    flush.start()
    early = sub.get(0.3)                                                  # nothing is said while B still builds
    release.set()
    b.join(5)
    flush.join(5)
    told = {c.id: c.rev for c in early + sub.get(1.0) if c.kind == kind}
    assert told and not early
    served = {v["id"]: v["rev"] for _, v in read()}
    assert {i: served[i] for i in told} == told


def test_the_server_drops_both_lists_before_it_announces(hub):
    assert hub.feed.recorder.before == hub.v1.reads.lists_changed
    assert hub.feed.alarm_recorder.before == hub.v1.reads.alarms_changed


def test_the_consoles_streams_are_not_counted_in_the_apps(hub):
    c = http.client.HTTPConnection("127.0.0.1", hub.port, timeout=5)
    c.request("GET", "/api/cad/stream")
    assert c.getresponse().status == 200 and hub.v1.limits.streams() == 0
    c.close()


def test_the_port_queues_a_fleet_of_phones_reconnecting_also_on_a_listener_handed_over(tmp_path, monkeypatch):
    """Python's backlog of 5 resets connections when every phone comes back at once, the console's among them."""
    import socket
    from sizeup.web import server as server_mod
    asked = []
    listener = socket.create_server(("127.0.0.1", 0), backlog=5)
    real = socket.socket.listen
    monkeypatch.setattr(socket.socket, "listen", lambda self, *a: asked.append(a) or real(self, *a))
    args = ("127.0.0.1", listener.getsockname()[1], {}, lambda: {}, lambda x: None, lambda i: False)
    srv = WebServer(*args, listener=listener)
    assert asked[-1] == (server_mod.LISTEN_BACKLOG,) and server_mod.LISTEN_BACKLOG >= 128
    assert srv.httpd.request_queue_size == server_mod.LISTEN_BACKLOG
    srv.httpd.server_close()


def test_the_console_answers_at_once_while_the_apps_requests_wait_for_a_slot(hub):
    lim, got = hub.v1.limits, []
    while lim.enter(wait=False):
        pass                                                             # the app's share is all taken
    ts = [threading.Thread(target=lambda: got.append(lim.enter())) for _ in range(20)]
    for t in ts:
        t.start()
    c = http.client.HTTPConnection("127.0.0.1", hub.port, timeout=5)
    t0 = time.monotonic()
    c.request("GET", "/api/cad/state")
    r = c.getresponse()
    r.read()
    assert r.status == 200 and time.monotonic() - t0 < 0.4 and not got    # (the waiters are still waiting)
    c.close()
    for t in ts:
        t.join(2)
    assert got == [False] * 20


# -- a write that fails is tried again with no further commit ------------------------------------------------------

def test_a_failed_incident_write_is_tried_again_with_no_further_commit(tmp_path, monkeypatch):
    """On a quiet night no other commit comes: an open app still hears of the new call."""
    monkeypatch.setattr(changelog, "RETRY_S", 0.05)
    r = Rig(tmp_path, live=True)
    try:
        r.feed.prepare()
        real, fails = r.log.append, []

        def append(entries):
            if len(fails) < 3:
                fails.append(1)
                raise sqlite3.OperationalError("database is locked")
            return real(entries)
        r.log.append = append
        sub = r.feed.subscribe()
        inc = r.incident(("E63",))                                 # the last commit
        got = []
        wait_for(lambda: got.extend(sub.get(0.1)) or any(c.kind == "incident" and c.id == str(inc["id"]) for c in got))
        assert len(fails) == 3 and r.feed.recorder._failures == 0
    finally:
        r.close()


def test_a_fenced_write_is_tried_again_too(tmp_path, monkeypatch):
    monkeypatch.setattr(changelog, "RETRY_S", 0.05)
    r = Rig(tmp_path, live=True)
    try:
        r.feed.prepare()
        r.fence[0] = False
        sub = r.feed.subscribe()
        r.incident(("E63",))
        time.sleep(0.2)
        r.fence[0] = True                                          # the lease is fresh again: no commit follows
        got = []
        wait_for(lambda: got.extend(sub.get(0.1)) or any(c.kind == "incident" for c in got))
    finally:
        r.close()


def test_the_retry_backs_off_and_a_failure_that_goes_on_is_said_again(rig, monkeypatch):
    said, now = [], [1000.0]
    rec = rig.feed.recorder
    rec.report = said.append
    monkeypatch.setattr(changelog.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(rig.log, "heads", lambda: (_ for _ in ()).throw(sqlite3.OperationalError("disk I/O error")))
    waits = []
    for _ in range(9):
        rec.flush(timed=True)
        waits.append(rec._next_wait())
        now[0] += 10
    assert waits == [1, 2, 4, 8, 16, 32, 60, 60, 60]
    assert len(said) == 2 and "7 in a row" in said[1] and "incident, unit" in said[1]     # 1000 s, then 60 s on


# -- a call's rev is what its detail returns ------------------------------------------------------------------------

def one_call(rig) -> tuple[int, str]:
    """A dispatched call with one radio row on it, settled."""
    rig.box.flags["reads"] = True
    inc = rig.incident(("E63",))
    rig.cad.comms.record(radio_tx("fg-1", rig.clock.t + 1, rig="E63", text="engine on location"))
    rig.settle()
    return inc["id"], str(inc["id"])


def views(rig, iid: str) -> tuple[dict, str, str]:
    """(the detail without its rev and clock, its rev in the list, the log's)."""
    rig.clock.t += 10                                     # past every list's floor and the radio rows' spell
    rig.v1.reads.lists_changed()
    status, detail, _ = rig.get(path=f"/api/v1/incidents/{iid}", epoch=False)
    assert status == 200, detail
    listed = {v["id"]: v["rev"] for _, v in rig.v1.reads.incidents_all()}[iid]
    return {k: v for k, v in detail.items() if k not in ("rev", "server_time")}, listed, detail["rev"]


def test_the_lists_rev_moves_when_the_detail_does_and_not_otherwise(rig):
    """Every column of the call's row, its dispatches and its radio row is changed in turn: the rev in the lists (and
    the log) moves exactly when GET /incidents/{id} returns something else. A field added to the detail and not to
    the rev fails here (serialize.incident_revs)."""
    iid, key = one_call(rig)
    rig.feed.recorder.follow[0][1].clock = rig.clock             # (views() moves it past a radio rows' spell)
    rig.v1.limits.admit = lambda *a, **k: 0                       # (hundreds of reads: not the rate limit's test)
    store = rig.store
    did = store.one("SELECT id FROM dispatches WHERE incident_id = ?", (iid,))["id"]
    keep = {"id", "incident_id", "number", "status", "created_at", "accepted_at", "closed_at", "until_at",
            "geo", "map_layers"}                                 # (ids, the lifecycle, a column read as JSON)
    moved, still = set(), set()
    for table, where, arg in (("incidents", "id", iid), ("dispatches", "id", did), ("radio_traffic", "id", "fg-1")):
        for col in store.q(f"PRAGMA table_info({table})"):
            name, kind = col["name"], col["type"].upper()
            if table != "radio_traffic" and name in keep or table == "radio_traffic" and name in ("id", "system"):
                continue
            old = store.one(f"SELECT \"{name}\" AS v FROM {table} WHERE {where} = ?", (arg,))["v"]
            new = ("[7]" if name == "unit_ids" else 7 if "INT" in kind else 7.5 if "REAL" in kind else "made-up")
            if new == old:
                continue
            before = views(rig, key)
            rig.feed.recorder.flush(timed=True)
            try:
                with store.tx() as db:
                    db.execute(f"UPDATE {table} SET \"{name}\" = ? WHERE {where} = ?", (new, arg))
                    if table == "radio_traffic":
                        store.touch("fg-1")                # as every writer of a radio row does (comms.py)
            except sqlite3.IntegrityError:
                continue                                  # a column with a fixed set of values
            after = views(rig, key)
            logged = [c for c in rig.feed.recorder.flush(timed=True) if c.kind == "incident" and c.id == key]
            changed = after[0] != before[0]
            assert (after[1] != before[1]) == changed, (table, name)
            assert [c.rev for c in logged] == ([after[1]] if changed else []), (table, name)
            (moved if changed else still).add((table, name))
    assert {("incidents", "type_note"), ("incidents", "remarks"), ("dispatches", "text"), ("radio_traffic", "text")} <= moved
    assert {("dispatches", "audio_state"), ("dispatches", "transmitted"), ("dispatches", "tx_note"),
            ("radio_traffic", "model")} <= still


def test_a_radio_rows_audio_arriving_with_no_commit_is_announced(rig):
    clips = set()
    rig.cad.has_clip = lambda cid: cid in clips
    iid, key = one_call(rig)
    before = views(rig, key)
    assert rig.feed.recorder.again() == changelog.EXPIRY_S          # a recent row with no clip: it looks again
    clips.add("fg-1")
    out = rig.feed.recorder.flush(timed=True)
    after = views(rig, key)
    assert after[0]["radio"][0]["has_audio"] and after[1] != before[1]
    assert [(c.kind, c.id, c.rev) for c in out] == [("incident", key, after[1])]
    assert rig.feed.recorder.again() is None


def test_radio_rows_alone_announce_a_call_at_most_once_every_5_s(rig):
    follow = rig.feed.recorder.follow[0][1]
    now = [1000.0]
    follow.clock = lambda: now[0]
    rig.cad.has_clip = lambda cid: True                              # (no clip is still to come)
    iid, key = one_call(rig)
    now[0] += 60
    n = [1]

    def said() -> list:
        return [c.id for c in rig.feed.recorder.flush(timed=True) if c.kind == "incident"]

    def key_up():
        n[0] += 1
        rig.cad.comms.record(radio_tx(f"fg-{n[0]}", rig.clock.t + n[0], rig="E63", text=f"made-up words {n[0]}"))
    key_up()
    assert said() == [key]                                           # after a quiet spell: at once
    now[0] += 1
    key_up()
    assert said() == [] and follow.again() == 4.0                    # held, and a flush is booked
    now[0] += 1
    key_up()
    assert said() == []
    now[0] += 3
    assert said() == [key] and follow.again() is None                # the spell ends: both rows, once
    now[0] += 1
    key_up()
    assert said() == []
    rig.cad.note(iid, {"text": "made-up note", "operator": "Lt. Ruiz"})
    assert said() == [key]                                           # anything else: at once, the rows with it
    assert follow.again() is None and said() == []


def test_a_held_radio_change_goes_out_with_no_further_commit(tmp_path, monkeypatch):
    monkeypatch.setattr(changelog, "RADIO_EVERY_S", 0.3)
    r = Rig(tmp_path, live=True)
    try:
        r.feed.prepare()
        sub, got = r.feed.subscribe(), []               # first: the recorder may tell the call while it is made
        inc = r.incident(("E63",))

        def calls():
            got.extend(c for c in sub.get(0.05) if c.kind == "incident" and c.id == str(inc["id"]))
            return len(got)
        wait_for(calls)
        time.sleep(0.2)                                  # (the dispatch's own change too, before the radio's)
        calls()
        for k in (1, 2):
            seen = len(got)
            r.cad.comms.record(radio_tx(f"fg-{k}", r.clock.t + k, rig="E63", text=f"made-up words {k}"))
            wait_for(lambda: calls() > seen)                         # the second: held, then out by itself
    finally:
        r.close()


# -- streams: a device's own stale ones, and their threads ----------------------------------------------------------

def test_at_the_global_cap_a_device_still_replaces_its_own_stream(tmp_path):
    box = Box()
    r = Rig(tmp_path, box)
    try:
        r.settle()
        r.v1.limits.max_streams = 2
        who = {"now": "a"}
        r.v1.resolver = lambda h: Principal(who["now"], "x@example.org")

        def open_(dev):
            who["now"] = dev
            return r.v1.respond("GET", "/api/v1/stream", "", {})
        first, other = open_("a"), open_("b")
        again = open_("a")
        assert again[0] == 200 and first[1]._evicted and r.v1.limits.streams() == 2
        assert open_("c")[0] == 429                                     # nothing of its own to give up
        for s in (other, again):
            s[1].close()
        assert r.v1.limits.streams() == 0
    finally:
        r.close()


def test_a_device_opening_streams_it_never_reads_holds_no_threads(hub, monkeypatch):
    monkeypatch.setattr(stream_mod, "PAD", b":" + b" " * (8 * 1024 * 1024) + b"\n\n")     # a write that blocks
    hub.v1.limits.admit = lambda *a, **k: 0                             # (not the rate limit's test)
    socks = []
    try:
        for _ in range(12):
            s = socket.socket()
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            s.connect(("127.0.0.1", hub.port))
            s.sendall(b"GET /api/v1/stream HTTP/1.1\r\nHost: x\r\nX-Test-Device: dev-9\r\n\r\n")
            assert s.recv(15) == b"HTTP/1.1 200 OK"
            socks.append(s)
        # its two, far inside STREAM_WRITE_S (the requests' threads only: a hub's own may start late and count as one more)
        wait_for(lambda: sum("process_request_thread" in t.name for t in threading.enumerate()) == 2, 3.0)
    finally:
        for s in socks:
            s.close()


def test_a_stream_evicted_before_its_server_thread_is_ready_is_still_shut(rig):
    """The client has its 200 before the server's thread gets to the stream (a loaded machine): a newer one takes its
    slot in between, and the connection is shut as soon as that thread arrives, not after STREAM_WRITE_S."""
    old = [rig.v1.respond("GET", "/api/v1/stream", "", {})[1] for _ in range(3)][0]     # the third evicts the first
    shut, order = [], []
    old.shut = lambda: shut.append(1)                       # (only now does the old stream's thread reach the server)
    old.run(lambda raw: order.append(len(shut)))
    assert shut and order[0] == 1                           # shut before the first write


# -- an evicted stream is waited for with no request slot held; a late radio-log write is announced -----------------

def test_the_old_stream_is_ended_after_the_request_slot_is_given_back(rig, monkeypatch):
    held = []
    monkeypatch.setattr(stream_mod.Body, "end", lambda self: held.append(rig.v1.limits._busy))
    streams = [rig.v1.respond("GET", "/api/v1/stream", "", {}) for _ in range(3)]      # the third takes the first's
    assert [s[0] for s in streams] == [200, 200, 200] and held == [0]
    for s in streams:
        s[1].close()


@pytest.mark.parametrize("with_the_next_write", [False, True])
def test_a_deferred_radio_log_write_is_announced_with_no_further_commit(tmp_path, monkeypatch, with_the_next_write):
    monkeypatch.setattr(changelog, "RADIO_EVERY_S", 0.0)
    monkeypatch.setattr(comms_mod, "CHANGES_DEFER_EVERY_S", 60.0 if with_the_next_write else 0.4)
    r = Rig(tmp_path, live=True)
    try:
        r.cad.has_clip = lambda cid: True
        r.feed.prepare()
        inc = r.incident(("E63",))
        assert r.cad.voice.wait(10)                     # (the dispatch's voice commits on its own thread, later)
        comms, sub, got = r.cad.comms, r.feed.subscribe(), []

        def calls():
            got.extend(c for c in sub.get(0.05) if c.kind == "incident" and c.id == str(inc["id"]))
            return len(got)
        comms.record(radio_tx("fg-1", r.clock.t + 1, rig="E63", text="first made-up words"))
        wait_for(calls)
        time.sleep(0.2)
        calls()
        seen = len(got)

        def broken():
            raise RuntimeError("a listener's fault")
        r.store.commit_listeners.insert(0, broken)
        real, failed = comms._write_log, []

        def locked_once(db, rows, n_def=0):
            if not failed:
                failed.append(1)
                raise sqlite3.OperationalError("database is locked")
            return real(db, rows, n_def)
        comms._write_log = locked_once
        assert comms.retext("fg-1", "the words, run again", "done")               # its text only
        assert comms._deferred
        if with_the_next_write:                                  # a row on no call: a commit that is quiet for state
            time.sleep(0.2)
            assert calls() == seen
            comms.record(radio_tx("fg-9", r.clock.t + 9, text="a made-up key-up on no call"))
        wait_for(lambda: calls() > seen)
        assert not comms._deferred and not comms.changes_broken
    finally:
        r.close()


# -- no state spins a recorder; an old row's clip; what a failed write would have said -------------------------------

def test_the_flag_going_off_with_a_radio_change_held_books_no_flush(tmp_path):
    r = Rig(tmp_path)
    try:
        rec, follow = r.feed.recorder, r.feed.recorder.follow[0][1]
        now = [1000.0]
        follow.clock = lambda: now[0]
        r.cad.has_clip = lambda cid: True
        inc = r.incident(("E63",))
        r.settle()
        for k in (1, 2):                                        # the second is held
            r.cad.comms.record(radio_tx(f"fg-{k}", r.clock.t + k, rig="E63", text=f"made-up words {k}"))
            rec.flush(timed=True)
        assert follow.again() is not None and inc
        now[0] += 60                                            # overdue: again() says 0
        r.box.flags["stream"] = False
        assert rec.flush(timed=True) == [] and follow.again() == 0.0 and rec._next_wait() is None
    finally:
        r.close()


def test_a_recorder_never_waits_less_than_its_floor(tmp_path):
    r = Rig(tmp_path, live=True)
    try:
        r.feed.prepare()
        rec, flushes = r.feed.recorder, []
        rec.again = lambda: 0.0                                 # whatever state would say so
        assert rec._next_wait() == changelog.WAIT_FLOOR_S >= 0.1
        real = rec.flush
        rec.flush = lambda timed=False: flushes.append(1) or real(timed)
        r.incident(("E63",))
        time.sleep(1.0)
        assert 1 <= len(flushes) <= 1.0 / changelog.WAIT_FLOOR_S + 2
    finally:
        r.close()


def test_a_clip_for_a_row_from_a_backlog_still_moves_the_rev(rig):
    clips = set()
    rig.cad.has_clip = lambda cid: cid in clips
    rig.box.flags["reads"] = True
    inc = rig.incident(("E63",))
    rig.cad.comms.record(radio_tx("fg-1", rig.clock.t + 1, rig="E63", text="engine on location"))
    rig.clock.t += changelog_reads.AUDIO_WAIT_S * 3             # the row is old when it is first looked at
    rig.settle()
    assert rig.feed.recorder.again() == changelog.EXPIRY_S
    clips.add("fg-1")
    out = rig.feed.recorder.flush(timed=True)
    assert [(c.kind, c.id) for c in out] == [("incident", str(inc["id"]))]


def test_a_failed_write_never_leaves_its_change_to_the_radio_spell(rig):
    follow = rig.feed.recorder.follow[0][1]
    follow.clock = lambda: 1000.0                               # every flush inside one spell
    rig.cad.has_clip = lambda cid: True
    inc = rig.incident(("E63",))
    rig.settle()

    def key_up(k):
        rig.cad.comms.record(radio_tx(f"fg-{k}", rig.clock.t + k, rig="E63", text=f"made-up words {k}"))

    def said():
        return [c.id for c in rig.feed.recorder.flush(timed=True) if c.kind == "incident"]
    key_up(1)
    assert said() == [str(inc["id"])]                            # the spell starts
    real = rig.log.append
    rig.log.append = lambda e: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked"))
    rig.cad.note(inc["id"], {"text": "made-up note", "operator": "Lt. Ruiz"})
    assert said() == []
    rig.log.append = real
    key_up(2)
    assert said() == [str(inc["id"])]                            # the note was never told: not held


# -- the age limit and HEAD ----------------------------------------------------------------------------------------


def test_a_stream_ends_at_its_age_limit_and_the_app_resumes(hub):
    hub.feed.max_age_s = 0.6
    s = Sse(hub.port, headers=dev())
    name, id_, _ = s.event()
    t = time.time()
    e = s.until("close")
    assert name == "hello" and e[2]["reason"] == "max_age" and 0.3 < time.time() - t < 3 and s.event() is None
    s.close()
    wait_for(lambda: hub.v1.limits.streams() == 0)
    again = Sse(hub.port, headers={**dev(), "Last-Event-ID": id_})
    assert again.status == 200 and again.until("hello")
    again.close()


def test_the_age_limit_is_30_minutes_spread_so_streams_do_not_end_together():
    from sizeup.api.v1.changelog import MAX_AGE_S
    from sizeup.api.v1.stream import Body, StreamPlan

    feed = type("F", (), {"max_age_s": MAX_AGE_S})()
    ages = []
    for _ in range(50):
        t = time.monotonic()
        ages.append(Body(StreamPlan(feed, ME, None), lambda: None, lambda: False)._expires - t)
    assert MAX_AGE_S == 1800 and 1619 < min(ages) and max(ages) < 1801 and max(ages) - min(ages) > 60


def test_head_takes_no_stream_slot_and_ends_no_stream(hub):
    a, b = Sse(hub.port, headers=dev()), Sse(hub.port, headers=dev())            # the device's two
    a.event(), b.event()
    c = http.client.HTTPConnection("127.0.0.1", hub.port, timeout=5)
    for who in ("dev-1", "dev-2"):                                  # its own third; another's at a full hub (max 3)
        for _ in range(3):
            c.request("HEAD", "/api/v1/stream", headers=dev(who))
            r = c.getresponse()
            assert r.status == 200 and r.getheader("Content-Type") == "text/event-stream" and r.read() == b""
            assert hub.v1.limits.streams() == 2                     # at once: none was ever taken
    assert a.event(3)[0] == "heartbeat" and b.event(3)[0] == "heartbeat"
    a.close(), b.close()


# -- #1228 and #1240 on the change log ---------------------------------------------------------------------------


@pytest.fixture
def nest_streets():
    """The made-up map of tests/test_page_nest.py, put back afterwards."""
    from sizeup.cad import sources as src
    from tests.test_page_nest import MAP

    old, unindexed = src.STREETS, src._UNINDEXED
    src.set_streets(MAP)
    yield
    src.STREETS, src._UNINDEXED = old, unindexed


def test_a_page_nested_in_a_county_call_is_announced_once_like_any_change(tmp_path, nest_streets):
    from sizeup.api.v1.reads import Reads
    from tests.test_page_nest import nested, scene

    rig, county, page = scene(tmp_path, "47 Dummerford Avenue")
    assert nested(rig, page)
    reads = Reads(rig.cad)
    log = ChangeLog(tmp_path / "log.sqlite")
    feed = Feed(log, cad_follow(reads), lambda: True, visible=everyone, valid=signed_in, alarms=alarm_follow(reads),
                alarms_changed=reads.alarms_changed, lists_changed=reads.lists_changed)
    feed.bind(rig.cad.store)

    def settle():
        return sorted({(c.kind, c.id) for r in feed.recorders for c in r.flush()})

    settle()                                                        # the baseline
    rig.poll(), rig.poll()                                          # the county feed says the same again
    assert settle() == []
    rig.cad.sources.separate_page(page, "Casey")                   # "Kept as its own call" on the page card's timeline
    assert settle() == [("incident", str(page))]
    assert settle() == []
    rig.cad.merge(page, {"into": county, "operator": "Casey"})
    assert {("incident", str(county)), ("incident", str(page))} <= set(settle())
    assert settle() == []
    rig.poll()
    assert settle() == []
    feed.close()


def test_a_held_mayday_is_quiet_until_its_all_clear_which_is_announced(rig):
    inc = rig.incident(("E63",))
    a = mayday(rig.cad, rig.clock)
    with rig.store.tx() as db:
        db.execute("UPDATE alarms SET incident_id = ? WHERE id = ?", (inc["id"], a["id"]))
    rig.cad.alarm_ack(a["id"], {"operator": "Lt. Ruiz"})
    rig.settle()
    rig.clock.t += 3600                                            # past the console's "recent": held
    rig.settle()
    rig.feed.alarm_recorder.flush(timed=True)
    for _ in range(3):
        rig.touch()
        assert rig.settle() == [] and rig.feed.alarm_recorder.flush(timed=True) == []
    rig.cad.alarm_clear(a["id"], {"operator": "Lt. Ruiz"})
    got = {(c.kind, c.id): c.rev for c in rig.settle()}
    assert got[("alarm", str(a["id"]))] == "" and ("incident", str(inc["id"])) in got
    assert rig.settle() == []


def test_a_pre_alert_older_than_what_the_app_has_still_reaches_it(rig):
    """The ring arrives after its call was entered: its timeline entry is stamped when the phone rang, older than every
    entry the app has, and the call's rev still moves (entries travel by id)."""
    rig.box.flags["reads"] = True
    rig.cad.prealert = pa = PreAlerts(rig.cad, log=lambda m: None)
    rang = rig.clock.t
    rig.clock.t += 30
    inc = rig.incident()
    rig.settle()
    iid, head = str(inc["id"]), rig.log.head()
    had, _, _ = views(rig, iid)
    assert pa.ring({"id": "m1", "topic": "example", "time": rang, "title": "STATION PHONE RINGING",
                    "message": "Incoming call on the station line."})["status"] == "matched"
    rig.settle()
    status, body, _ = rig.get(f"after={head}")
    assert status == 200 and ("incident", iid) in {(c["kind"], c["id"]) for c in body["changes"]}, body
    now, _, _ = views(rig, iid)
    first = now["events"][0]
    assert (first["at"], first["kind"]) == (rang, "prealert") and first["at"] < min(e["at"] for e in had["events"])
    assert str(now["last_event_id"]) == str(first["id"]) and now["last_event_id"] != had["last_event_id"]
