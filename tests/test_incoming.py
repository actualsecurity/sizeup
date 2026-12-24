"""The incoming-page button (#1229, sizeup/incoming.py): the permission, the second source on the phone pre-alert, its
routes, and that with the feature off the phone pre-alert is as it was. Invented people and places."""
from __future__ import annotations

import json
import uuid

import pytest
import yaml
from jsonschema import Draft202012Validator

from sizeup import incoming
from sizeup.api.v1.handler import V1
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.switches import Switches
from sizeup.app import make_app
from sizeup.cad.store import CadError
from sizeup.config import ConfigError
from sizeup.fence import FencedWrite
from sizeup.incoming import IncomingPages
from sizeup.prealert import PreAlerts
from tests import openapi_spec as oas
from tests.test_api_v1_safeguards import conf
from tests.test_cad import make_cad
from tests.test_cloud import hub_cfg
from tests.test_roles import AMY, CASEY, DEE, JORDAN, VAL, people
from tests.test_settings import post

T0 = 1_791_000_000.0
RING = "STATION PHONE RINGING"


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t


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


def test_config(tmp_path):
    hub = '[cloud]\nrole = "hub"\n[mobile]\nenabled = true\n'
    assert conf(tmp_path, hub).mobile_features == ()
    assert conf(tmp_path, hub + 'features = ["incoming_page"]\n').mobile_features == ("incoming_page",)
    with pytest.raises(ConfigError):
        conf(tmp_path, hub + 'features = ["writes"]\n')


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
    assert incoming.words(hub.cad.store, item["id"]) == ("Incoming page", T0)


@pytest.mark.parametrize("first", ["ring", "press"])
def test_a_ring_and_a_press_are_one(hub, first):
    for n, what in enumerate((first, "press" if first == "ring" else "ring")):
        hub.clock.t = T0 + 30 * n
        hub.ring() if what == "ring" else hub.press()
    assert len(hub.rows()) == 1
    view = hub.svc.listing(VAL)["items"][0]
    assert sorted(kinds(view)) == ["button", "phone"] and view["at"] == T0 and view["expires_at"] == T0 + 330
    assert incoming.words(hub.cad.store, int(view["id"]))[0] == "Station phone ringing and incoming page"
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


def test_a_call_matches_it_and_a_press_after_the_call(hub):
    hub.press()
    hub.cad.create({"type": "STRU", "address": "12 Example Ave", "emergency": True, "operator": "Casey"})
    row = hub.rows()[0]
    assert row["status"] == "matched" and any(x.startswith("Incoming page") and "matched: sent" in x for x in hub.lines())
    hub.ring()                                             # the phone for that call: the same pre-alert, not matched again
    assert len(hub.rows()) == 1 and sum("matched" in x for x in hub.lines()) == 1


def test_joining_a_call_already_in(hub):
    hub.ring()
    hub.cad.create({"type": "STRU", "address": "12 Example Ave", "emergency": True, "operator": "Casey"})
    hub.clock.t += 30
    res = hub.press()
    assert res["result"] == "joined" and res["page"]["status"] == "matched" and len(hub.rows()) == 1
    assert hub.press(VAL)["result"] == "already_raised"
    res = hub.press(VAL, another=True)
    assert res["result"] == "raised" and res["page"]["status"] == "open" and len(hub.rows()) == 2


def test_an_open_page_takes_no_second_one(hub):
    hub.press()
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


def test_cancel_and_cooldown(hub):
    key = str(uuid.uuid4())
    hub.press(key=key)
    assert hub.svc.cancel(VAL, key)["result"] == "not_raised"            # not theirs
    hub.allow("Jordan", value=False)                                    # they may still cancel their own
    res = hub.svc.cancel(JORDAN, key)
    assert res["result"] == "cancelled" and res["page"]["status"] == "cancelled" and res["page"]["my_key"] is None
    assert hub.svc.cancel(JORDAN, key)["result"] == "cancelled"
    wait = hub.press(VAL)
    assert (wait["result"], wait["page"], wait["retry_after_s"]) == ("cooling_down", None, 30)
    assert hub.svc.listing(VAL)["cooldown_until"] == T0 + 30
    hub.clock.t += 31
    assert hub.press(VAL)["result"] == "raised"


def test_cancel_when_the_phone_rang_too(hub):
    key = str(uuid.uuid4())
    hub.press(key=key)
    hub.ring()
    res = hub.svc.cancel(JORDAN, key)
    assert res["result"] == "withdrawn" and res["page"]["status"] == "open"
    assert incoming.words(hub.cad.store, int(res["page"]["id"]))[0] == "Station phone ringing"
    hub.clock.t += 31
    again = hub.press(VAL)
    assert again["result"] == "joined" and len(hub.rows()) == 1


def test_a_cancel_that_beats_its_press(hub):
    key = str(uuid.uuid4())
    assert hub.svc.cancel(JORDAN, key) == {"result": "not_raised", "page": None}
    res = hub.press(key=key)
    assert res["accepted_at"] is None and res["page"] is None and hub.rows() == []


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
