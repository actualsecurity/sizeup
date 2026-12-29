"""The incoming-page button (#1229, sizeup/incoming.py): the permission, the second source on the phone pre-alert, its
routes, and that with the feature off the phone pre-alert is as it was. Invented people and places."""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import shutil
import socket
import subprocess
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
import yaml
from jsonschema import Draft202012Validator

from sizeup import app as sizeup_app
from sizeup import config, incoming
from sizeup.api.v1 import limits
from sizeup.api.v1.handler import V1
from sizeup.api.v1.principal import Principal, Refusal
from sizeup.api.v1.switches import Switches
from sizeup.api.v1.tokens import ENV as TOKEN_KEYS
from sizeup.app import make_app
from sizeup.cad.store import CadError
from sizeup.config import ConfigError
from sizeup.fence import FencedWrite
from sizeup.incoming import IncomingPages
from sizeup.prealert import PreAlerts
from sizeup.web import server as web_server
from tests import openapi_spec as oas
from tests.test_api_v1_safeguards import conf
from tests.test_api_v1_auth import CLIENT, LINK, SECRET, FakeAccess, fields
from tests.test_api_v1_auth import http as web
from tests.test_cad import make_cad
from tests.test_cloud import HubRun, hub_cfg
from tests.test_roles import AMY, CASEY, DEE, JORDAN, VAL, people
from tests.test_settings import post

T0 = 1_791_000_000.0
RING = "STATION PHONE RINGING"


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t


NODE = shutil.which("node") or shutil.which("node", path="/opt/homebrew/bin:/usr/local/bin")


class Hub:
    def __init__(self, tmp_path, on=True, admin=True):
        self.clock = Clock()
        self.cad = make_cad(tmp_path, clock=self.clock)
        self.ids = people(self.cad, admin=admin)
        self.pa = PreAlerts(self.cad, log=lambda m: None)
        self.cad.prealert = self.pa
        self.svc = None
        if on:
            self.svc = self.pa.page = IncomingPages(self.pa)
        self.n = 0
        self.flag = on
        self.v1 = V1(switches=Switches(lambda: True, lambda: {"incoming_page": self.flag}), cad=self.cad,
                     resolver=self._who, log=lambda m: None)

    @staticmethod
    def _who(headers):
        email = headers.get("Authorization")
        return Principal(f"dev-{email}-{uuid.uuid4()}", email) if email else None

    def allow(self, *names, value=True):
        for n in names:
            post(self.cad, "users", action="edit", id=self.ids[n], can_page=value)

    def ring(self, age=0.0, test=False):
        self.n += 1
        return self.pa.ring({"id": f"m{self.n}", "topic": "example", "time": self.clock() - age,
                             "title": ("[TEST] " if test else "") + RING, "message": "Incoming call on the station line."})

    def press(self, email=JORDAN, key=None, age=0.0, another=False):
        return self.svc.raise_page(email, key or str(uuid.uuid4()), age, another)

    def rows(self):
        return self.cad.store.q("SELECT * FROM prealerts ORDER BY id")

    def lines(self):
        return [r["text"] for r in self.cad.store.q("SELECT text FROM events WHERE kind = 'prealert' ORDER BY id")]

    def req(self, method, path, email, body=None):
        raw = None if body is None else json.dumps(body).encode()
        code, out, _, _ = self.v1.respond(method, path, "", {"Authorization": email}, read=lambda limit: raw)
        return code, json.loads(out) if out else None


@pytest.fixture
def hub(tmp_path):
    h = Hub(tmp_path)
    h.allow("Jordan", "Val")
    return h


def kinds(page):
    return [s["kind"] for s in page["sources"]]


# -- the feature off -------------------------------------------------------------------------------------------------

def _story(h):
    """Rings, a call, an expiry and a dismissal: what the phone pre-alert does."""
    h.ring()
    h.clock.t += 20
    h.ring()
    h.clock.t += 20
    h.cad.create({"type": "STRU", "address": "12 Example Ave", "emergency": True, "operator": "Casey"})
    h.clock.t += 600
    h.ring()
    h.clock.t += 301
    h.pa.tick()
    h.ring()
    h.pa.dismiss(h.rows()[-1]["id"], {"operator": "Casey"})
    h.ring(age=900)
    h.ring(test=True)
    state = h.pa.state()
    state.pop("feeds"), state.pop("tapout")
    return h.rows(), h.lines(), state, h.pa.csv()


def test_off_by_default_the_phone_pre_alert_is_as_it_was(tmp_path):
    """With the button on and never pressed, everything a ring does is byte for byte what it does without it."""
    off, on = (tmp_path / "off"), (tmp_path / "on")
    off.mkdir(), on.mkdir()
    a, b = _story(Hub(off, on=False)), _story(Hub(on, on=True))
    assert a == b
    assert all("page" not in p for p in a[2]["items"])


def test_off_makes_no_table_and_no_route(tmp_path):
    h = Hub(tmp_path, on=False)
    h.ring()
    assert not h.cad.store.q("SELECT name FROM sqlite_master WHERE name LIKE 'incoming_page%'")
    assert h.req("GET", "/api/v1/incoming-page", JORDAN)[0] == 404
    assert h.req("PUT", f"/api/v1/me/incoming-pages/{uuid.uuid4()}", JORDAN, {"age_s": 0})[0] == 404
    assert "incoming_page" not in h.cad.settings.page()
    with pytest.raises(CadError):
        h.allow("Jordan")


def test_config(tmp_path, monkeypatch):
    hub = '[cloud]\nrole = "hub"\n[mobile]\nenabled = true\n'
    pa = '[prealert]\n'
    assert conf(tmp_path, hub).mobile_features == ()
    with pytest.raises(ConfigError):
        conf(tmp_path, hub + 'features = ["writes"]\n')
    monkeypatch.setattr(config, "MOBILE_FEATURES", ("auth", "push", "incoming_page"))     # (the others' PRs add them)
    on = hub + 'features = ["auth", "push", "incoming_page"]\n' + pa
    assert "incoming_page" in conf(tmp_path, on).mobile_features
    for bad in (hub + 'features = ["push", "incoming_page"]\n' + pa, hub + 'features = ["auth", "incoming_page"]\n' + pa,
                hub + 'features = ["auth", "push", "incoming_page"]\n'):
        with pytest.raises(ConfigError):
            conf(tmp_path, bad)


@pytest.mark.parametrize("mobile,features,built", [(False, (), False), (True, (), False), (False, ("incoming_page",), False),
                                                  (True, ("incoming_page",), True)])
def test_the_app_builds_it_only_when_switched_on(tmp_path, mobile, features, built):
    app = make_app(hub_cfg(tmp_path, prealert_enabled=True, mobile_enabled=mobile, mobile_features=features))
    try:
        assert (app.cad.prealert.page is not None) is built
    finally:
        app.stop()


# -- the permission --------------------------------------------------------------------------------------------------

def test_nobody_has_it_until_an_admin_gives_it(tmp_path):
    h = Hub(tmp_path)
    for email in (CASEY, AMY, JORDAN, VAL, DEE, "stranger@example.org"):
        assert h.svc.may_send(email) is None
        with pytest.raises(incoming.IncomingError) as e:
            h.press(email)
        assert e.value.code == "forbidden"
    h.allow("Val")                                       # a viewer may hold it
    assert h.press(VAL)["result"] == "raised"
    audit = h.cad.store.q("SELECT * FROM settings_audit WHERE key LIKE '%can send incoming page%'")
    assert len(audit) == 1 and audit[0]["key"].startswith("Val")


def test_deactivation_and_a_new_email_turn_it_off_for_good(hub):
    post(hub.cad, "users", action="deactivate", id=hub.ids["Jordan"])
    post(hub.cad, "users", action="activate", id=hub.ids["Jordan"])
    post(hub.cad, "users", action="edit", id=hub.ids["Val"], email="val2@example.org")
    assert hub.svc.may_send(JORDAN) is None and hub.svc.may_send("val2@example.org") is None
    with pytest.raises(CadError):                        # not for someone deactivated
        hub.allow("Dee")


def test_nobody_holds_or_gives_it_without_an_admin(tmp_path):
    h = Hub(tmp_path, admin=False)
    with pytest.raises(CadError):
        h.allow("Jordan")
    h.cad.store.db.execute("UPDATE operators SET can_page = 1")
    assert h.svc.may_send(JORDAN) is None


def test_an_app_admin_cannot_give_it_to_a_platform_admin(tmp_path):
    h = Hub(tmp_path)
    with pytest.raises(CadError):
        h.cad.settings.post("users", {"action": "edit", "id": h.ids["Casey"], "can_page": True}, actor="app_admin")
    with pytest.raises(CadError):
        h.cad.settings.post("users", {"action": "edit", "id": h.ids["Val"], "can_page": True}, actor="dispatcher")
    h.cad.settings.post("users", {"action": "edit", "id": h.ids["Val"], "can_page": True}, actor="app_admin")
    assert h.svc.may_send(VAL)


def test_an_import_neither_gives_nor_keeps_it_for_a_changed_person(hub):
    data = hub.cad.settings.export()
    assert all("can_page" not in o for o in data["operators"])
    for o in data["operators"]:
        o["can_page"] = True
        if o["name"] == "Val":
            o["email"] = "val2@example.org"
    post(hub.cad, "import", action="apply", settings=data)
    assert hub.svc.may_send(JORDAN) and hub.svc.may_send("val2@example.org") is None
    assert hub.svc.may_send(AMY) is None


# -- one pre-alert, two sources ----------------------------------------------------------------------------------------

def test_a_press_is_a_pre_alert_the_console_shows(hub):
    res = hub.press()
    page = res["page"]
    assert res["result"] == "raised" and kinds(page) == ["button"] and page["status"] == "open"
    assert page["sources"][0]["by"] == {"id": str(hub.ids["Jordan"]), "name": "Jordan", "callsign": ""}
    item = hub.pa.state()["open"][0]
    assert item["source"] == "Incoming page" and item["page"] == {"by": "Jordan", "at": T0, "rang": False,
                                                                  "cancelled": False}
    assert hub.lines() == ["Incoming page sent by Jordan"]
    assert incoming.words(hub.cad.store, item["id"]) == ("Incoming call", "Incoming page", "Incoming page", T0, 0.0)


@pytest.mark.parametrize("first", ["ring", "press"])
def test_a_ring_and_a_press_are_one(hub, first):
    for n, what in enumerate((first, "press" if first == "ring" else "ring")):
        hub.clock.t = T0 + 30 * n
        hub.ring() if what == "ring" else hub.press()
    assert len(hub.rows()) == 1
    view = hub.svc.listing(VAL)["items"][0]
    assert sorted(kinds(view)) == ["button", "phone"] and view["at"] == T0 and view["expires_at"] == T0 + 330
    assert incoming.words(hub.cad.store, int(view["id"])).body == "Station phone ringing and incoming page"
    hub.clock.t = T0 + 301                                 # the newest source's window, not the first's
    assert hub.pa.tick() == 0
    hub.clock.t = T0 + 331
    assert hub.pa.tick() == 1


def test_two_rings_stay_two_and_a_replayed_ring_is_one(hub):
    hub.press()
    hub.ring()
    hub.ring()
    assert len(hub.rows()) == 2
    hub.n -= 1
    assert hub.ring() is None and len(hub.rows()) == 2


def test_test_and_late_rings_never_join(hub):
    hub.press()
    hub.ring(test=True)
    hub.ring(age=900)
    assert len(hub.rows()) == 3 and kinds(hub.svc.listing(VAL)["items"][-1]) == ["button"]


def _call(hub, address="12 Example Ave"):
    hub.cad.create({"type": "STRU", "address": address, "emergency": True, "operator": "Casey"})


@pytest.mark.parametrize("first, said, stands", [
    ("press", "Incoming page: sent 100 s before this event", 0),
    ("ring", "Phone pre-alert: HQ phone rang, 100 s before this event", 0),
    ("press, then ring", "Phone pre-alert: HQ phone rang, 80 s before this event", 20)])
def test_its_timeline_line_stands_when_it_was_sent_or_rang(hub, first, said, stands):
    hub.ring() if first == "ring" else hub.press()
    if first == "press, then ring":
        hub.clock.t = T0 + 20
        hub.ring()
    hub.clock.t = T0 + 100
    _call(hub)
    assert [(r["at"], r["text"]) for r in hub.cad.store.q(
        "SELECT at, text FROM events WHERE kind = 'prealert' AND incident_id IS NOT NULL")] == [(T0 + stands, said)]


def test_a_ring_after_the_call_was_entered_is_its_own(hub):
    """The press is matched to call A; the phone then rings, maybe for call B: it rings as a ring always has."""
    hub.press()
    _call(hub)
    row = hub.rows()[0]
    assert row["status"] == "matched" and any(x.startswith("Incoming page: sent ") for x in hub.lines())
    hub.clock.t += 30
    hub.ring()
    assert [(r["source"], r["status"]) for r in hub.rows()][1:] == [("Tapout HQ phone", "open")]
    assert sum("this event" in x for x in hub.lines()) == 1 and hub.pa.state()["open"][0].get("page") is None


def test_a_ring_from_before_the_call_was_entered_joins_the_matched_press(hub):
    hub.press()
    hub.clock.t += 20
    _call(hub)
    hub.ring(age=10)                                        # rang, then the call was entered, then the ring arrived
    assert len(hub.rows()) == 1 and hub.rows()[0]["status"] == "matched"
    assert sum("this event" in x for x in hub.lines()) == 1


@pytest.mark.parametrize("apart, rows", [(110, 1), (130, 2), (240, 2)])
@pytest.mark.parametrize("first", ["ring", "press"])
def test_a_ring_and_a_press_join_only_within_two_minutes(hub, first, apart, rows):
    hub.ring() if first == "ring" else hub.press()
    hub.clock.t += apart
    hub.press() if first == "ring" else hub.ring()
    assert len(hub.rows()) == rows


@pytest.mark.parametrize("age, rows", [(100, 1), (240, 2)])
def test_a_ring_delivered_late_is_compared_by_when_it_rang(hub, age, rows):
    hub.press()                                             # now; the ring is from `age` before it, past JOIN_S or not
    hub.clock.t += 30
    hub.ring(age=age + 30)
    assert len(hub.rows()) == rows


@pytest.mark.parametrize("pressed", [False, True])
def test_another_call_gets_its_own_page_whatever_is_open(hub, pressed):
    hub.ring()                                              # perhaps a false one, still unmatched
    if pressed:
        assert hub.press(VAL)["result"] == "joined"
    hub.clock.t += 10
    assert hub.press()["result"] in ("joined", "already_raised")          # without it, the one shown
    res = hub.press(another=True)
    assert res["result"] == "raised" and res["page"]["status"] == "open" and len(hub.rows()) == 2


def test_joining_a_call_already_in(hub):
    hub.ring()
    hub.cad.create({"type": "STRU", "address": "12 Example Ave", "emergency": True, "operator": "Casey"})
    hub.clock.t += 30
    res = hub.press()
    assert res["result"] == "joined" and res["page"]["status"] == "matched" and len(hub.rows()) == 1
    assert hub.press(VAL)["result"] == "already_raised"
    res = hub.press(VAL, another=True)
    assert res["result"] == "raised" and res["page"]["status"] == "open" and len(hub.rows()) == 2


@pytest.mark.parametrize("later", [0, 150])
def test_an_open_page_takes_no_second_one(hub, later):
    hub.press()
    hub.clock.t += later                                    # past the join window, still open
    res = hub.press(VAL)
    assert res["result"] == "already_raised" and res["accepted_at"] is None and res["page"]["my_key"] is None
    assert len(hub.rows()) == 1


# -- keys, age, cancel ---------------------------------------------------------------------------------------------

def test_a_retry_never_raises_twice_whatever_has_changed(hub):
    key = str(uuid.uuid4())
    assert hub.press(key=key)["result"] == "raised"
    hub.allow("Jordan", value=False)
    hub.clock.t += 3600
    res = hub.press(key=key, age=3600)
    assert res["result"] == "raised" and res["page"]["status"] == "expired" and len(hub.rows()) == 1
    with pytest.raises(incoming.IncomingError) as e:
        hub.press()
    assert e.value.code == "forbidden"


def test_an_old_press_raises_nothing(hub):
    with pytest.raises(incoming.IncomingError) as e:
        hub.press(age=61)
    assert e.value.code == "too_old" and hub.rows() == []


def test_cancel_and_no_wait_after_it(hub):
    key = str(uuid.uuid4())
    hub.press(key=key)
    assert hub.svc.cancel(VAL, key)["result"] == "not_raised"            # not theirs
    hub.allow("Jordan", value=False)                                    # they may still cancel their own
    res = hub.svc.cancel(JORDAN, key)
    assert res["result"] == "cancelled" and res["page"]["status"] == "cancelled" and res["page"]["my_key"] is None
    assert hub.svc.cancel(JORDAN, key)["result"] == "cancelled"
    assert hub.svc.listing(VAL)["cooldown_until"] is None
    again = hub.press(VAL)                                              # in the same second
    assert again["result"] == "raised" and again["page"]["status"] == "open" and again["retry_after_s"] is None
    assert [r["status"] for r in hub.rows()] == ["cancelled", "open"]


def test_the_sender_may_send_again_at_once_each_time(hub):
    for _ in range(3):
        key = str(uuid.uuid4())
        assert hub.press(key=key)["result"] == "raised"
        assert hub.svc.cancel(JORDAN, key)["result"] == "cancelled"
        assert hub.press(key=key)["page"]["status"] == "cancelled"      # a late copy of the cancelled press raises nothing
    assert len(hub.rows()) == 3 and not hub.pa.state()["open"]


def test_cancel_when_the_phone_rang_too(hub):
    key = str(uuid.uuid4())
    hub.press(key=key)
    hub.ring()
    res = hub.svc.cancel(JORDAN, key)
    assert res["result"] == "withdrawn" and res["page"]["status"] == "open"
    assert incoming.words(hub.cad.store, int(res["page"]["id"])).body == "Station phone ringing"
    again = hub.press(VAL)
    assert again["result"] == "joined" and len(hub.rows()) == 1


def test_a_cancel_that_beats_its_press(hub):
    key = str(uuid.uuid4())
    assert hub.svc.cancel(JORDAN, key) == {"result": "not_raised", "page": None}
    res = hub.press(key=key)
    assert res["accepted_at"] is None and res["page"] is None and hub.rows() == []
    assert (res["result"], res["retry_after_s"]) == ("cooling_down", 0)


def test_already_ended(hub):
    key = str(uuid.uuid4())
    hub.press(key=key)
    hub.pa.dismiss(hub.rows()[0]["id"], {"operator": "Casey"})
    assert hub.svc.cancel(JORDAN, key)["result"] == "already_ended"
    assert hub.lines()[-1].startswith("Incoming page") and "dismissed" in hub.lines()[-1]


def test_csv_says_who(hub):
    hub.ring()
    hub.press()
    assert b"incoming page: Jordan" in hub.pa.csv()


# -- the routes ------------------------------------------------------------------------------------------------------

def fits(name, value):
    f = oas.SPEC_DIR / f"schemas/{name}.yaml"
    schema = oas.bundle(yaml.safe_load(f.read_text()), f)
    assert [e.message for e in Draft202012Validator(schema).iter_errors(value)] == [], name


def test_the_routes(hub):
    key = str(uuid.uuid4())
    code, got = hub.req("PUT", f"/api/v1/me/incoming-pages/{key}", JORDAN, {"age_s": 2})
    assert code == 200
    fits("IncomingPageResult", got)
    code, got = hub.req("GET", "/api/v1/incoming-page", VAL)
    assert code == 200 and got["can_raise"] is True and got["items"][0]["my_key"] is None
    fits("IncomingPageList", got)
    code, got = hub.req("PUT", f"/api/v1/me/incoming-pages/{key}/cancellation", JORDAN)
    assert code == 200
    fits("IncomingPageCancelResult", got)
    assert hub.req("GET", "/api/v1/incoming-page", AMY)[1]["can_raise"] is False


def test_the_routes_refuse(hub):
    path = f"/api/v1/me/incoming-pages/{uuid.uuid4()}"
    assert hub.req("PUT", path, AMY, {"age_s": 0})[1]["error"]["code"] == "forbidden"
    assert hub.req("PUT", path, DEE, {"age_s": 0})[1]["error"]["code"] == "user_inactive"
    assert hub.req("PUT", path, JORDAN, {"age_s": 90})[1]["error"]["code"] == "too_old"
    for body in ({}, {"age_s": -1}, {"age_s": True}, {"age_s": 0, "by": "someone"}, {"age_s": 0, "another_call": 1}, []):
        assert hub.req("PUT", path, JORDAN, body)[0] == 400, body
    assert hub.req("PUT", "/api/v1/me/incoming-pages/not-a-key", JORDAN, {"age_s": 0})[0] == 400
    hub.pa.page = None                                    # on, but no pre-alerts here
    assert hub.req("GET", "/api/v1/incoming-page", VAL)[0] == 503
    assert hub.rows() == []
    refused = hub.cad.store.q("SELECT summary FROM user_activity WHERE kind = 'refused'")
    assert len(refused) == 2


def test_reads_write_nothing_and_a_task_that_is_not_the_leader_raises_nothing(hub):
    hub.press()
    hub.clock.t += 400
    before = list(hub.cad.store.db.iterdump())
    assert hub.req("GET", "/api/v1/incoming-page", VAL)[1]["items"][0]["status"] == "expired"
    assert list(hub.cad.store.db.iterdump()) == before
    hub.cad.store.db.may_write = lambda: False
    with pytest.raises(FencedWrite):
        hub.press(VAL)
    assert list(hub.cad.store.db.iterdump()) == before


# -- after the review ----------------------------------------------------------------------------------------------

def test_cancel_is_the_senders_alone(hub):
    """Val's press answered already_raised, so her key points at Jordan's page: she still cannot cancel it."""
    hub.press()
    key = str(uuid.uuid4())
    assert hub.press(VAL, key=key)["result"] == "already_raised"
    assert hub.svc.cancel(VAL, key)["result"] == "not_raised" and hub.rows()[0]["status"] == "open"


def test_a_key_refused_as_too_old_stays_refused(hub):
    key = str(uuid.uuid4())
    for age in (61, 5):                                     # the retry that was told, then an earlier copy arriving
        with pytest.raises(incoming.IncomingError) as e:
            hub.press(key=key, age=age)
        assert e.value.code == "too_old"
    assert hub.rows() == [] and hub.svc.cancel(JORDAN, key)["result"] == "not_raised"


def test_the_radio_feed_says_no_phone_rang_for_a_button(hub):
    from sizeup.cad.feed import Feed
    feed = Feed(hub.cad.store, lambda: hub.cad.lists)
    hub.press()
    assert feed._rings(T0) == []
    hub.ring()                                              # joined: the phone did ring
    assert len(feed._rings(T0)) == 1


def test_cancels_of_unknown_keys_push_nothing_and_are_capped(hub):
    pushed = []
    hub.pa.on_change = lambda: pushed.append(1)
    for _ in range(incoming.UNUSED_KEYS + 15):
        hub.svc.cancel(AMY, str(uuid.uuid4()))              # no permission needed to cancel
    assert pushed == []
    n = hub.cad.store.one("SELECT COUNT(*) AS n FROM incoming_page_keys")["n"]
    assert n == incoming.UNUSED_KEYS
    key = str(uuid.uuid4())
    hub.press(key=key)
    for _ in range(incoming.UNUSED_KEYS + 5):
        hub.press(key=str(uuid.uuid4()))                    # already_raised: unused too
    assert hub.press(key=key)["result"] == "raised" and len(hub.rows()) == 1        # a used key is never dropped


def test_an_enormous_age_is_a_400(hub):
    path = f"/api/v1/me/incoming-pages/{uuid.uuid4()}"
    for age in (10**400, float("inf"), float("nan")):
        assert hub.req("PUT", path, JORDAN, {"age_s": age})[0] == 400, age


def test_the_press_is_dated_when_it_was_made(hub):
    page = hub.press(age=30)["page"]
    assert page["at"] == T0 - 30 and page["expires_at"] == T0 - 30 + 300


def test_test_rings_are_not_listed(hub):
    hub.ring(test=True)
    assert hub.svc.listing(VAL)["items"] == []


@pytest.fixture
def served(tmp_path, monkeypatch):
    """The routes behind a real server: the body's own limits are the server's and the handler's together."""
    def make(**kw):
        return V1(**{**kw, "switches": Switches(lambda: True, lambda: {"incoming_page": True}),
                     "resolver": lambda h: Principal("dev-1", JORDAN)})
    monkeypatch.setattr(web_server, "V1", make)
    monkeypatch.setattr(web_server, "APP_BODY_S", 0.5)
    h = HubRun(hub_cfg(tmp_path, mobile_enabled=True, mobile_features=("incoming_page",), prealert_enabled=True))
    yield h
    h.close()


def _raw(hub_run, head: str, body: bytes = b"") -> bytes:
    u = urlsplit(hub_run.url)
    with socket.create_connection((u.hostname, u.port), timeout=10) as c:
        c.sendall(head.encode() + body)
        return c.recv(4096)


def test_the_body_has_a_size_cap_and_a_deadline(served):
    head = (f"PUT /api/v1/me/incoming-pages/{uuid.uuid4()} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer t\r\n"
            "Content-Length: {}\r\n\r\n")
    big = json.dumps({"age_s": 0, "x": "y" * 2000}).encode()
    assert b" 400 " in _raw(served, head.format(len(big)), big).split(b"\r\n")[0] + b" "
    started = time.monotonic()
    assert b" 408 " in _raw(served, head.format(40), b"{").split(b"\r\n")[0] + b" "
    assert time.monotonic() - started < 5


def test_a_slow_body_holds_no_slot(tmp_path):
    h = Hub(tmp_path)
    h.allow("Jordan")
    h.v1.limits.max_requests = 0                            # every slot taken
    asked = []
    code = h.v1.respond("PUT", f"/api/v1/me/incoming-pages/{uuid.uuid4()}", "", {"Authorization": JORDAN},
                        read=lambda n: asked.append(n) or b'{"age_s": 0}')[0]
    assert code == 503 and asked                            # the body was in before a slot was asked for


# -- a PUT's body is read before a slot is taken -------------------------------------------------------------------

def _one_device(h):
    """The hub's handler with one device a person (Hub's own resolver makes a new one each request)."""
    h.v1.resolver = lambda headers: Principal(f"dev-{headers['Authorization']}", headers["Authorization"])
    h.allow("Jordan", "Val")


def _put(h, email=JORDAN, read=None, peer="198.51.100.7"):
    status, raw, _, _ = h.v1.respond("PUT", f"/api/v1/me/incoming-pages/{uuid.uuid4()}", "", {"Authorization": email},
                                     peer, read or (lambda n: b'{"age_s": 0}'))
    return status, json.loads(raw)


def test_how_many_bodies_of_one_device_are_read_at_once(tmp_path):
    h = Hub(tmp_path)
    _one_device(h)
    for _ in range(limits.DEVICE_BODIES):
        assert h.v1.limits.start_body(f"dev-{JORDAN}") == 0
    asked = []
    status, got = _put(h, read=lambda n: asked.append(n))
    assert (status, got["error"]["code"], asked) == (429, "rate_limited", [])
    assert _put(h, VAL)[0] == 200                                   # another phone on the same network: its own
    h.v1.limits.end_body(f"dev-{JORDAN}")
    assert _put(h)[0] != 429


def test_how_many_bodies_in_all(tmp_path, monkeypatch):
    h = Hub(tmp_path)
    _one_device(h)
    monkeypatch.setattr(limits, "DEVICE_BODIES_TOTAL", 1)
    assert h.v1.limits.start_body("dev-other") == 0
    assert _put(h)[0] == 503
    h.v1.limits.end_body("dev-other")
    assert _put(h)[0] == 200


def test_the_counter_is_given_back_when_a_read_fails(tmp_path):
    h = Hub(tmp_path)
    _one_device(h)

    def broken(n):
        raise OSError("gone")
    for _ in range(limits.DEVICE_BODIES + 1):
        assert _put(h, read=broken)[0] == 500


def test_the_sign_ins_reads_and_a_devices_do_not_hold_each_other_up(tmp_path):
    h = Hub(tmp_path)
    _one_device(h)
    peer = "198.51.100.7"
    for _ in range(limits.READS_PER_NETWORK):
        assert h.v1.limits.start_read(peer) == 0                    # the address's sign-in reads: all taken
    assert _put(h, peer=peer)[0] == 200
    h.v1.limits.end_read(peer)
    for i in range(limits.DEVICE_BODIES_TOTAL):
        assert h.v1.limits.start_body(f"dev-{i}") == 0              # every signed-in read taken
    assert h.v1.limits.start_read(peer) == 0


@pytest.mark.parametrize("code", ["device_revoked", "token_expired", "user_inactive"])
def test_a_device_is_looked_up_again_once_the_body_is_in(tmp_path, code):
    h = Hub(tmp_path)
    _one_device(h)

    def read(n):                                                    # revoked while the body came in
        h.v1.resolver = lambda headers: Refusal(code, "no longer")
        return b'{"age_s": 0}'
    status, got = _put(h, read=read)
    assert (status, got["error"]["code"]) == (401, code) and h.rows() == []


# -- the console, the feature switched off since --------------------------------------------------------------------

@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_a_pressed_row_is_still_an_incoming_page_once_the_feature_is_off():
    js = Path(web_server.__file__).parent / "static" / "prealert.js"
    script = """
    const said = [];
    global.setInterval = () => 0;
    global.window = global;
    global.Radio = { prealert: (title) => said.push(title) };
    require(process.argv[1]);
    window.PreAlert.notify({ open: [] });
    window.PreAlert.notify({ open: [{ id: 1, source: "Incoming page" }, { id: 2, source: "Tapout HQ phone" }] });
    console.log(JSON.stringify(said));
    """
    out = subprocess.run([NODE, "-e", script, str(js)], capture_output=True, text=True, timeout=30)
    assert json.loads(out.stdout) == ["Incoming page", "Phone ringing"], out.stderr


# -- end to end, with the real sign-in --------------------------------------------------------------------------------

@pytest.fixture
def signed_in(tmp_path, monkeypatch):
    """The hub as the app builds it, with the real sign-in: only Cloudflare Access is stood in for."""
    monkeypatch.setenv(TOKEN_KEYS, f"k1:{SECRET}")
    monkeypatch.setattr(sizeup_app, "access_verifier", lambda cfg: FakeAccess())
    h = HubRun(hub_cfg(tmp_path, mobile_enabled=True, mobile_features=("auth", "incoming_page"), prealert_enabled=True,
                       mobile_clients=((CLIENT, "ios", (LINK,)),)))
    ids = people(h.app.cad)
    yield h, ids
    h.close()


def _sign_in(url, email) -> str:
    """The app's own flow over HTTP: authorize, the button, the code exchanged. -> the access token."""
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    q = urlencode({"response_type": "code", "client_id": CLIENT, "redirect_uri": LINK, "code_challenge": challenge,
                   "code_challenge_method": "S256", "state": "s1", "device_name": "A phone"})
    status, _, raw = web(url, "/auth/v1/authorize?" + q, headers={"X-Test-User": email})
    assert status == 200, raw
    form = {"Content-Type": "application/x-www-form-urlencoded"}
    status, headers, raw = web(url, "/auth/v1/authorize", "POST", {**form, "X-Test-User": email, "Origin": url},
                               urlencode(fields(raw)).encode())
    assert status == 302, raw
    code = parse_qs(urlsplit(headers["Location"]).query)["code"][0]
    status, _, raw = web(url, "/auth/v1/token", "POST", form, urlencode({
        "grant_type": "authorization_code", "code": code, "code_verifier": verifier, "client_id": CLIENT,
        "redirect_uri": LINK, "app_version": "1.0.0"}).encode())
    assert status == 200, raw
    return json.loads(raw)["access_token"]


def _app(url, token, path, method="GET", body=None):
    headers = {"Authorization": f"Bearer {token}", **({"Content-Type": "application/json"} if body is not None else {})}
    status, _, raw = web(url, path, method, headers, None if body is None else json.dumps(body).encode())
    got = json.loads(raw)
    return status, got.get("error", {}).get("code") if status != 200 else got


def test_with_the_real_sign_in(signed_in):
    h, ids = signed_in
    url, cad = h.url, h.app.cad
    allowed, other = _sign_in(url, JORDAN), _sign_in(url, VAL)
    key = str(uuid.uuid4())
    path = f"/api/v1/me/incoming-pages/{key}"
    post(cad, "users", action="edit", id=ids["Jordan"], can_page=True)
    assert _app(url, other, path, "PUT", {"age_s": 0}) == (403, "forbidden")
    assert cad.store.one("SELECT COUNT(*) AS n FROM prealerts")["n"] == 0
    status, got = _app(url, allowed, path, "PUT", {"age_s": 0})
    assert status == 200 and got["result"] == "raised" and got["page"]["sources"][0]["by"]["id"] == str(ids["Jordan"])
    status, got = _app(url, allowed, path + "/cancellation", "PUT")
    assert status == 200 and got["result"] == "cancelled"
    # asked on every new press: taken away, the same phone is refused
    post(cad, "users", action="edit", id=ids["Jordan"], can_page=False)
    assert _app(url, allowed, f"/api/v1/me/incoming-pages/{uuid.uuid4()}", "PUT", {"age_s": 0}) == (403, "forbidden")
    post(cad, "users", action="edit", id=ids["Jordan"], can_page=True)
    # a revoked phone can do neither
    fresh = str(uuid.uuid4())
    assert _app(url, allowed, f"/api/v1/me/incoming-pages/{fresh}", "PUT", {"age_s": 0})[1]["result"] == "raised"
    cad.devices.revoke_device(cad.devices.db.devices(JORDAN)[0]["id"], "Casey")
    before = list(cad.store.db.iterdump())
    for p, body in ((f"/api/v1/me/incoming-pages/{uuid.uuid4()}", {"age_s": 0}),
                    (f"/api/v1/me/incoming-pages/{fresh}/cancellation", None)):
        status, code = _app(url, allowed, p, "PUT", body)
        assert (status, code) == (401, "device_revoked"), p
    assert [r["status"] for r in cad.store.q("SELECT status FROM prealerts ORDER BY id")] == ["cancelled", "open"]


# -- what the sender says it may be ----------------------------------------------------------------------------------

def _lines(hub):
    return [x for x in hub.lines() if "ncoming page" in x]


def test_a_press_with_a_type_and_a_note(hub):
    page = hub.svc.raise_page(JORDAN, str(uuid.uuid4()), 0.0, False, "STRU", " Smoke on the\n second floor\x00 ")["page"]
    assert page["details"] == {"type": "STRU", "type_name": "Structure fire", "note": "Smoke on the second floor"}
    assert hub.svc.listing(AMY)["items"][0]["details"] == page["details"]           # every member sees it
    assert hub.pa.state()["open"][0]["page"]["said"] == "Structure fire, Smoke on the second floor"
    assert _lines(hub) == ["Incoming page sent by Jordan: Structure fire, Smoke on the second floor"]
    assert b"incoming page: Jordan: Structure fire, Smoke on the second floor" in hub.pa.csv()


def test_nothing_said_is_as_it_was(hub):
    assert hub.press()["page"]["details"] is None
    assert "said" not in hub.pa.state()["open"][0]["page"] and _lines(hub) == ["Incoming page sent by Jordan"]


def test_details_never_hold_up_a_press(hub):
    page = hub.svc.raise_page(JORDAN, str(uuid.uuid4()), 0.0, False, "GONE", "x" * 5000)["page"]
    assert page["status"] == "open"
    assert page["details"] == {"type": None, "type_name": None, "note": "x" * incoming.NOTE_MAX}


def test_details_after_the_press(hub):
    key = str(uuid.uuid4())
    hub.press(key=key)
    pushed = []
    hub.pa.on_change = lambda: pushed.append(1)
    res = hub.svc.describe(JORDAN, key, "MVA", "")
    assert res["result"] == "saved" and res["page"]["details"] == {"type": "MVA", "type_name": "MVA", "note": ""}
    assert hub.svc.describe(JORDAN, key, "MVA", "")["result"] == "saved" and pushed == [1]      # the same again: nothing new
    res = hub.svc.describe(JORDAN, key, "", "")
    assert res["page"]["details"] is None and _lines(hub)[1:] == ["Incoming page details from Jordan: MVA",
                                                                  "Incoming page details from Jordan: taken back"]


def test_only_the_sender_and_only_while_it_is_open(hub):
    key = str(uuid.uuid4())
    hub.press(key=key)
    assert hub.svc.describe(VAL, key, "MVA", "") == {"result": "not_raised", "page": None}
    assert hub.svc.describe(JORDAN, str(uuid.uuid4()), "MVA", "")["result"] == "not_raised"
    hub.allow("Jordan", value=False)
    with pytest.raises(incoming.IncomingError) as e:
        hub.svc.describe(JORDAN, key, "MVA", "")
    assert e.value.code == "forbidden"
    hub.allow("Jordan")
    hub.svc.cancel(JORDAN, key)
    assert hub.svc.describe(JORDAN, key, "MVA", "")["result"] == "already_ended"
    assert hub.svc.listing(JORDAN)["items"][0]["details"] is None


def test_what_was_said_goes_with_the_press_when_the_phone_rang_too(hub):
    key = str(uuid.uuid4())
    hub.svc.raise_page(JORDAN, key, 0.0, False, "STRU", "Smoke")
    hub.ring()
    assert hub.svc.listing(VAL)["items"][0]["details"]["type"] == "STRU"
    hub.svc.cancel(JORDAN, key)
    assert hub.svc.describe(JORDAN, key, "MVA", "")["result"] == "already_ended"
    assert hub.svc.listing(VAL)["items"][0]["details"] is None
    assert hub.press(VAL)["page"]["details"] is None                     # the next press starts empty


def test_the_types_offered(hub):
    types = hub.svc.listing(JORDAN)["types"]
    codes = [t["code"] for t in types]
    assert codes[:6] == list(incoming.TYPES_FIRST) and "BRUSH" in codes and not set(codes) & set(incoming.TYPES_NEVER)
    assert types[1] == {"code": "STRU", "name": "Structure fire"}


def test_the_details_routes(hub):
    path = f"/api/v1/me/incoming-pages/{uuid.uuid4()}"
    for body in ({"age_s": 0, "type": 3}, {"age_s": 0, "note": ["x"]}):
        assert hub.req("PUT", path, JORDAN, body)[0] == 400, body
    code, got = hub.req("PUT", path, JORDAN, {"age_s": 0, "type": "ALARM", "note": None})
    assert code == 200 and got["page"]["details"]["type_name"] == "Alarm"
    fits("IncomingPageResult", got)
    code, got = hub.req("PUT", path + "/details", JORDAN, {"type": "STRU", "note": "Smoke showing"})
    assert code == 200
    fits("IncomingPageDetailsResult", got)
    fits("IncomingPageList", hub.req("GET", "/api/v1/incoming-page", VAL)[1])
    assert hub.req("PUT", path + "/details", AMY, {})[1]["error"]["code"] == "forbidden"
    for body in ([], {"age_s": 0}, {"type": 1}):
        assert hub.req("PUT", path + "/details", JORDAN, body)[0] == 400, body
    assert hub.req("PUT", "/api/v1/me/incoming-pages/no-key/details", JORDAN, {})[0] == 400


def test_a_table_from_before_the_details(hub):
    hub.press()
    for col in ("type", "note"):
        hub.cad.store.db.execute(f"ALTER TABLE incoming_pages DROP COLUMN {col}")
    pid = hub.rows()[0]["id"]
    assert incoming.words(hub.cad.store, pid, lambda c: c) == ("Incoming call", "Incoming page", "Incoming page",
                                                              T0, 0.0)      # (the feature off since)
    svc = IncomingPages(hub.pa)
    assert svc.listing(JORDAN)["items"][0]["details"] is None
