"""The app's alert goes first (#1764): what no phone was told of leaves with its commit, never behind the wait for a pause
in the commits, and still says all it did; changes wait as before. The pause here never comes (an hour), so an alert that
arrives did not wait for it. Invented calls; 127.0.0.1 only."""
from __future__ import annotations

import contextlib
import http.server
import json
import socket
import threading
import time
import urllib.request

import pytest

from sizeup import aws, notify
from sizeup.push import service, sns
from tests.test_push import airport, card_of, intel, mayday, no_street_lists, raw, squawk  # noqa: F401
from tests.test_push_wake import WAIT, Watched, _edit, _ring, hub, timing  # noqa: F401


@pytest.fixture
def busy(timing):  # noqa: F811
    """A hub whose commits never pause."""
    timing(settle=3600.0, at_most=7200.0)


KINDS = {"call": (lambda h: h.call(), "dispatch"), "page": (card_of, "dispatch"), "ring": (_ring, "prealert"),
         "mayday": (mayday, "emergency"), "squawk": (squawk, "aircraft"), "airport": (airport, "aircraft"),
         "radio": (intel, "radio")}


@pytest.mark.parametrize("name", KINDS)
def test_a_new_alert_does_not_wait_for_a_pause(hub, busy, name):  # noqa: F811
    hub.phone("d2", "lee@example.org", token="cd" * 32)
    hub.svc.set_choices("lee@example.org", {**service.DEFAULT_CHOICES, "radio": "ordinary"})
    make, kind = KINDS[name]
    hub.svc.start()
    make(hub)
    assert hub.sent()[0]["sizeup"]["kind"] == kind
    make(hub) if name == "call" else hub.call(address="20 Example St")     # and the next, while the first is settling
    hub.sent(1 if name == "radio" else 2)
    assert hub.passes == 0


def test_commits_without_end_do_not_hold_a_new_alert(hub, busy):  # noqa: F811
    other, stop = hub.call(emergency=False, address="1 Example St"), threading.Event()

    def writes():
        while not stop.wait(0.01):
            hub.cad.store.update_incident(other, {"remarks": str(time.monotonic())}, operator="x")
    t = threading.Thread(target=writes, daemon=True)
    hub.svc.start()
    t.start()
    try:
        hub.call()
        assert "12 Example St" in [p["aps"]["alert"]["body"] for p in hub.sent(2)] and hub.passes == 0
    finally:
        stop.set()
        t.join(WAIT)


def test_a_change_waits_for_the_pause_and_goes_once(hub, busy):  # noqa: F811
    iid = hub.call()
    hub.svc.tick()
    hub.clock.t += 60
    _edit(hub, iid, "14 Example St")
    hub.svc._first()
    assert len(hub.sns.sent) == 1
    _edit(hub, iid, "16 Example St")
    hub.svc.tick()
    assert [(p["aps"]["alert"]["body"], "sound" in p["aps"]) for _, p, _ in hub.sns.sent] == [
        ("12 Example St", True), ("16 Example St", False)]


def test_what_follows_the_first_send_is_one_silent_update_of_it(hub):  # noqa: F811
    """Changed while the first send is on its way, and again just after."""
    iid = hub.call()
    hub.sns.during = lambda: _edit(hub, iid, "14 Example St")
    hub.svc._first()
    _edit(hub, iid, "16 Example St")
    for dt in (0.1, 0.2, service.QUIET_AFTER_LOUD_S, 5):
        hub.clock.t += dt
        hub.svc._first()
        hub.svc.tick()
    got = [(p["aps"]["alert"]["body"], "sound" in p["aps"]) for _, p, _ in hub.sns.sent]
    assert got == [("12 Example St", True), ("16 Example St", False)]
    assert len({a["AWS.SNS.MOBILE.APNS.COLLAPSE_ID"] for *_, a in hub.sns.sent}) == 1


def test_an_alarm_is_told_once_its_unit_and_call_are_known(hub, monkeypatch):  # noqa: F811
    real, looks = hub.cad.alarms._announce, []

    def announce(aid):
        hub.svc._first()                            # its row is there, nothing worked out yet
        looks.append(len(hub.sns.sent))
        raw(hub, "UPDATE alarms SET incident_id = ? WHERE id = ?", (iid, aid))
        return real(aid)
    iid = hub.call()
    hub.svc._first()
    monkeypatch.setattr(hub.cad.alarms, "_announce", announce)
    mayday(hub)
    hub.svc._first()
    assert looks[0] == 1 and len(hub.sns.sent) == 2
    assert "12 Example St" in hub.sns.sent[1][1]["aps"]["alert"]["body"]


def test_a_button_that_is_not_ours_is_told_the_moment_it_is(hub):  # noqa: F811
    mayday(hub)
    raw(hub, "UPDATE alarms SET level = 'notice'")
    hub.svc.tick()
    assert not hub.sns.sent
    raw(hub, "UPDATE alarms SET level = 'alarm'")
    hub.svc._first()
    assert len(hub.sns.sent) == 1


def test_a_ring_whose_call_is_in_already_is_not_told_in_between(hub, monkeypatch):  # noqa: F811
    from sizeup.prealert import PreAlerts
    hub.call(source="60 Control page", status="queued", geo_label="12 Example St")
    hub.svc.tick()
    pa = hub.cad.prealert = PreAlerts(hub.cad, "http://127.0.0.1:1", "", "", log=lambda m: None)
    real, waited = pa._match_recent, []

    def match(*a):
        t = threading.Thread(target=hub.svc._first, daemon=True)     # the watcher, between the ring and its match
        t.start()
        t.join(0.3)
        waited.append(t)
        return real(*a)
    monkeypatch.setattr(pa, "_match_recent", match)
    pa.ring({"id": "r1", "time": hub.clock.t, "title": "STATION PHONE RINGING", "message": "x"})
    waited[0].join(WAIT)
    hub.svc.tick()
    assert [p["sizeup"]["kind"] for _, p, _ in hub.sns.sent] == ["dispatch"]


# -- a crash, the lease ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("where", ["_fan", "_record", "_pick"])
def test_a_hub_that_dies_in_the_first_look_is_followed_by_one_alert(hub, monkeypatch, where):  # noqa: F811
    real = getattr(hub.svc, where)

    def dies(*a, **kw):
        if where == "_fan":
            real(*a, **kw)
        raise SystemExit
    hub.call()
    monkeypatch.setattr(hub.svc, where, dies)
    if where == "_pick":                           # (it is asked after the alarms too: only the calls' counts)
        monkeypatch.setattr(hub.svc, where, lambda: dies() if hub.rows() else None)
    with pytest.raises(SystemExit):
        hub.svc._first()
    hub.svc.store.close()
    hub.svc = hub.make()
    for look in (hub.svc._first, hub.svc.tick, hub.svc._first):
        look()
    assert len(hub.sns.sent) == 1


def test_without_the_lease_the_first_look_writes_and_sends_nothing(hub):  # noqa: F811
    hub.call()
    hub.leader = False
    hub.svc._first()
    assert not hub.sns.tries and not hub.rows() and not hub.svc.problem
    hub.leader = True
    hub.svc._first()
    assert len(hub.sns.sent) == 1


def test_the_lease_lost_while_the_rows_are_written_leaves_none_of_them(hub, monkeypatch):  # noqa: F811
    hub.phone("d2", "lee@example.org", token="cd" * 32)
    hub.call()
    real = hub.svc.store.run_all

    def lost(*a):
        hub.leader = False
        real(*a)
    monkeypatch.setattr(hub.svc.store, "run_all", lost)
    hub.svc._first()
    monkeypatch.setattr(hub.svc.store, "run_all", real)
    hub.leader = True
    assert not hub.rows()
    hub.svc._first()
    assert len(hub.sns.sent) == 2


# -- one way out never waits for the other --------------------------------------------------------------------------------

@pytest.fixture
def both(tmp_path, busy, monkeypatch):
    """The app and ntfy on one CAD, each on its own threads; either can be held."""
    h = Watched(tmp_path, submit=None)
    h.phone()
    h.phone("d2", "lee@example.org", token="cd" * 32)
    h.hold_ntfy, h.ntfied, h.release = False, threading.Event(), threading.Event()

    def publish(*a, **kw):
        h.ntfied.set()
        if h.hold_ntfy:
            h.release.wait(WAIT)
        return {"id": "x"}
    monkeypatch.setattr(notify, "publish", publish)
    h.cad.alarms.notifier = notify.Notifier("http://127.0.0.1:1", "made-up-topic-000", log=lambda m: None)
    h.svc.start()
    yield h
    h.release.set()
    h.stop()


def test_a_push_service_that_hangs_holds_neither_ntfy_nor_another_phone(both):
    real, hung, reached = both.sns.publish, threading.Event(), threading.Event()

    def publish(endpoint, *a):
        if not hung.is_set():
            hung.set()
            both.release.wait(WAIT)
        else:
            reached.set()
        return real(endpoint, *a)
    both.sns.publish = publish
    mayday(both)
    assert both.ntfied.wait(WAIT) and hung.wait(WAIT) and reached.wait(WAIT) and not both.release.is_set()


def test_ntfy_hanging_does_not_hold_the_app(both):
    both.hold_ntfy = True
    mayday(both)
    assert len(both.sent(2)) == 2 and both.ntfied.wait(WAIT) and not both.release.is_set()


# -- the connections to the push service ----------------------------------------------------------------------------------

class Fake(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    answer = (200, b"<PublishResponse><MessageId>m</MessageId></PublishResponse>")

    def setup(self):
        super().setup()
        self.server.conns.append(self.connection)

    def do_POST(self):
        self.server.asked.append(self.rfile.read(int(self.headers["Content-Length"])))
        code, body = self.answer if len(self.server.asked) not in self.server.drop else (0, b"")
        if not code:
            self.close_connection = True
            return
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture
def server():
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    s.daemon_threads, s.conns, s.asked, s.drop = True, [], [], set()
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s
    s.shutdown()
    s.server_close()


def client(server):
    return sns.Sns("us-east-1", f"http://127.0.0.1:{server.server_address[1]}", creds=lambda: aws.Credentials("a", "b"))


def soon(what):
    end = time.monotonic() + WAIT
    while not what() and time.monotonic() < end:
        time.sleep(0.01)
    assert what()


def test_connections_are_open_before_an_alert_and_used_again(server):
    c = client(server)
    c.warm(3, 5.0)
    soon(lambda: len(server.conns) == 3)
    assert not server.asked                        # SNS is asked nothing for it
    for _ in range(5):
        assert c.publish("arn", {"APNS": "{}"}) == "m"
    c.warm(3, 5.0)
    assert len(server.conns) == 3 and len(server.asked) == 5


def test_old_connections_are_replaced_and_a_closed_one_is_never_used(server, monkeypatch):
    c = client(server)
    c.warm(2, 5.0)
    soon(lambda: len(server.conns) == 2)
    c._idle = [(at - sns.KEPT_S + 5, conn) for at, conn in c._idle]
    c.warm(2, 5.0)
    soon(lambda: len(server.conns) == 4)
    assert len(c._idle) == 2
    for conn in server.conns:
        with contextlib.suppress(OSError):
            conn.shutdown(socket.SHUT_RDWR)
    for _, conn in c._idle:
        conn.sock.settimeout(WAIT)
        assert conn.sock.recv(1, socket.MSG_PEEK) == b""          # its close is here
    assert c.publish("arn", {"APNS": "{}"}) == "m" and len(server.asked) == 1


def test_a_send_with_no_answer_is_said_and_not_repeated_here(server):
    c = client(server)
    server.drop = {2}
    c.publish("arn", {"APNS": "{}"})
    with pytest.raises(sns.SnsError) as e:
        c.publish("arn", {"APNS": "{}"})
    assert e.value.code == "Network" and len(server.asked) == 2


def test_a_refusal_keeps_its_code(server, monkeypatch):
    monkeypatch.setattr(Fake, "answer", (400, b"<ErrorResponse><Error><Code>EndpointDisabled</Code><Message>x</Message>"
                                              b"</Error></ErrorResponse>"))
    with pytest.raises(sns.SnsError) as e:
        client(server).publish("arn", {"APNS": "{}"})
    assert (e.value.code, e.value.status) == ("EndpointDisabled", 400)


def test_nothing_is_opened_where_this_process_may_send_nothing(server, monkeypatch):
    from sizeup import outbound
    monkeypatch.setattr(outbound, "check", lambda *a: "off")
    with pytest.raises(aws.AwsError):
        client(server).warm(2, 5.0)
    assert not server.conns


def test_a_kept_connection_that_breaks_while_it_is_written_to_is_replaced(server, monkeypatch):
    c = client(server)
    c.publish("arn", {"APNS": "{}"})
    [(_, kept)] = c._idle

    def broken(*a, **kw):
        raise BrokenPipeError
    monkeypatch.setattr(kept, "request", broken)
    assert c.publish("arn", {"APNS": "{}"}) == "m" and len(server.asked) == 2


def test_a_new_connection_that_breaks_is_no_second_send(server, monkeypatch):
    c, tries = client(server), []

    def broken(self, *a, **kw):
        tries.append(1)
        raise ConnectionResetError
    monkeypatch.setattr("http.client.HTTPConnection.request", broken)
    with pytest.raises(sns.SnsError):
        c.publish("arn", {"APNS": "{}"})
    assert len(tries) == 1


def test_a_kept_connection_with_no_answer_is_one_try_like_any_other(hub, server):  # noqa: F811
    """SNS may have taken it: the connection adds no try of its own, and the service's own, a second later, is the same
    notification under a newer rev (rule.py decides its sound as after any answer that never came)."""
    c, tries = client(server), []
    c.publish("arn", {"APNS": "{}"})
    server.drop = {2}

    def publish(endpoint, message, attributes):
        body = next(json.loads(m) for k, m in message.items() if k.startswith("APNS"))
        tries.append((body["sizeup"]["id"], body["sizeup"]["rev"], "sound" in body["aps"]))
        return c.publish(endpoint, message, attributes)
    hub.sns.publish = publish
    hub.call()
    hub.svc._first()
    assert len(tries) == 1 and len(server.asked) == 2
    for _ in range(3):
        hub.clock.t += 5
        hub.svc.tick()
    assert len(tries) == 2 and len(server.asked) == 3 and tries[0][0] == tries[1][0] and tries[0][1] < tries[1][1]


def test_a_proxy_in_the_environment_is_used(server, monkeypatch):
    monkeypatch.setattr(urllib.request, "_opener", None)           # (the process's one: made with this proxy, then put back)
    monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{server.server_address[1]}")
    monkeypatch.setenv("no_proxy", "")
    c = sns.Sns("us-east-1", "http://sns.example.invalid", creds=lambda: aws.Credentials("a", "b"))
    monkeypatch.setattr(aws, "_outbound", lambda *a: None)
    c.warm(2, 5.0)
    assert not c._idle and c.publish("arn", {"APNS": "{}"}) == "m"
