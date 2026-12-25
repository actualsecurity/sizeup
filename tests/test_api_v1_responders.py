"""/api/v1 responder status and duty (#567, docs/mobile-api.md section 10.3): the four routes over the real handler and
server, the settle() the module requires, and the switch. The rules themselves: test_responders.py. Invented people."""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from jsonschema import Draft202012Validator

from sizeup import app as sizeup_app
from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.responding import ResponderService
from sizeup.api.v1.switches import Switches
from sizeup.api.v1.tokens import ENV as TOKEN_KEYS
from sizeup.config import ConfigError, load
from tests.test_api_v1_auth import CLIENT, LINK, SECRET, FakeAccess, fields
from tests.test_api_v1_auth import http as web
from tests.test_api_v1_readonly import resolver
from tests.test_api_v1_responders_spec import load as spec_of
from tests.test_cloud import HubRun, hub_cfg
from tests.test_responders import SITES, Hub
from tests.test_roles import people

VAL, JORDAN = {"Authorization": "Bearer t-viewer"}, {"Authorization": "Bearer t-dispatcher"}
ROUTES_HERE = (("GET", "/api/v1/duty"), ("PUT", "/api/v1/me/duty"), ("GET", "/api/v1/incidents/1/responders"),
               ("PUT", "/api/v1/me/incidents/1/response"))


class Api:
    """The real handler over a real CAD and hub.sqlite; only who the token is, is stood in for."""

    def __init__(self, tmp_path, on=True):
        self.hub = Hub(tmp_path)
        self.cad = self.hub.cad
        self.hub.r.places = lambda: SITES
        self.log, self.leader = [], True
        self.cad.responders = self.service = ResponderService(self.hub.r, self.cad, lambda: self.leader, self.log.append)
        ticks = iter(range(1, 10_000))
        self.v1 = V1(switches=Switches(lambda: True, lambda: {"responders": on}), resolver=resolver, cad=self.cad,
                     limits=Limits(clock=lambda: float(next(ticks))), log=self.log.append)

    def call(self, method, path, who=VAL, body=None, headers=None):
        raw = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
        status, out, _, extra = self.v1.respond(method, path, "", {**who, **(headers or {})}, read=lambda n: raw)
        return status, json.loads(out) if out else None, extra


@pytest.fixture
def api(tmp_path):
    return Api(tmp_path)


def fits(name, value):
    schema = spec_of(f"schemas/{name}.yaml")
    assert not [e.message for e in Draft202012Validator(schema).iter_errors(value)], (name, value)


def answer(seq=1, **kw):
    return {"status": "responding", "to": "station", "seq": seq, "age_s": 0, **kw}


def test_answer_and_read_the_list(api):
    iid = api.hub.call()
    status, got, _ = api.call("PUT", f"/api/v1/me/incidents/{iid}/response", body=answer(eta_s=300))
    assert status == 200 and got["result"] == "applied" and got["last_seq"] == 1
    fits("ResponseResult", got)
    status, got, extra = api.call("GET", f"/api/v1/incidents/{iid}/responders", JORDAN)     # everyone reads
    assert status == 200 and [x["person"]["name"] for x in got["items"]] == ["Val"] and got["mine"] is None
    fits("ResponseList", got)
    assert extra["ETag"] == f'"{got["rev"]}"'
    again = api.call("GET", f"/api/v1/incidents/{iid}/responders", JORDAN, headers={"If-None-Match": extra["ETag"]})
    assert again[0] == 304 and again[1] is None                                    # (server_time is not in the rev)
    api.call("PUT", f"/api/v1/me/incidents/{iid}/response", JORDAN, answer())
    assert api.call("GET", f"/api/v1/incidents/{iid}/responders", JORDAN,
                    headers={"If-None-Match": extra["ETag"]})[0] == 200


def test_duty_and_where(api):
    status, got, _ = api.call("PUT", "/api/v1/me/duty", body={"on": True, "seq": 1, "age_s": 0, "place": "example-1"})
    assert status == 200 and got["result"] == "applied" and got["current"]["place"]["id"] == "example-1"
    fits("DutyResult", got)
    status, got, extra = api.call("GET", "/api/v1/duty", JORDAN)
    assert status == 200 and [x["person"]["name"] for x in got["items"]] == ["Val"]
    assert [p["id"] for p in got["places"]] == ["example-1", "example-2"]
    fits("DutyRoster", got)
    assert api.call("GET", "/api/v1/duty", JORDAN, headers={"If-None-Match": extra["ETag"]})[0] == 304
    # "": not at a firehouse, as null (Swift leaves a null out of the body)
    status, got, _ = api.call("PUT", "/api/v1/me/duty", body={"on": True, "seq": 2, "age_s": 0, "place": ""})
    assert status == 200 and got["current"]["on"] and got["current"]["place"] is None
    fits("DutyResult", got)


def test_a_write_is_the_signed_in_persons_whatever_the_body_says(api):
    iid = api.hub.call()
    other = api.hub.id["jordan"]
    api.call("PUT", f"/api/v1/me/incidents/{iid}/response", VAL, answer(person=other, person_id=other, device="x"))
    api.call("PUT", "/api/v1/me/duty", VAL, {"on": True, "seq": 2, "age_s": 0, "person": other})
    for path in (f"/api/v1/incidents/{iid}/responders", "/api/v1/duty"):
        assert [x["person"]["name"] for x in api.call("GET", path)[1]["items"]] == ["Val"], path


def test_refusals(api):
    iid = api.hub.call()
    mine = f"/api/v1/me/incidents/{iid}/response"

    def code(method, path, who=VAL, body=None):
        status, got, _ = api.call(method, path, who, body)
        return status, got["error"]["code"]

    for body in (None, b"{", b"[1]", b"[" * 1000, {"status": "maybe", "seq": 1, "age_s": 0}):
        assert code("PUT", mine, body=body) == (400, "bad_request"), body
    for body in ({"on": "yes", "seq": 1, "age_s": 0}, {"on": True, "seq": 1, "age_s": 0, "place": 7}):
        assert code("PUT", "/api/v1/me/duty", body=body) == (400, "bad_request"), body
    for bad in ("999999", "x", "1234567890123", "%31"):
        assert code("GET", f"/api/v1/incidents/{bad}/responders") == (404, "not_found"), bad
        assert code("PUT", f"/api/v1/me/incidents/{bad}/response", body=answer()) == (404, "not_found"), bad
    assert api.call("PUT", mine, body=answer(5))[0] == 200
    assert code("PUT", mine, body=answer(5, to="scene")) == (422, "seq_reused")
    api.hub.set_status(iid, "closed")
    assert code("PUT", mine, body=answer(6, to="scene")) == (409, "call_closed")
    assert api.call("GET", f"/api/v1/incidents/{iid}/responders")[1]["open"] is False
    for who in ({"Authorization": "Bearer t-inactive"}, {"Authorization": "Bearer t-unknown"}):
        assert code("GET", "/api/v1/duty", who)[0] == 403
        assert code("PUT", "/api/v1/me/duty", who, {"on": True, "seq": 1, "age_s": 0})[0] == 403
    assert code("GET", "/api/v1/duty", {}) == (401, "unauthorized")


def test_off_there_is_nothing_there(tmp_path):
    api = Api(tmp_path, on=False)
    for method, path in ROUTES_HERE:
        assert api.call(method, path, body={})[0] == 404, path
    assert not api.hub.tables() & {"responder_changes", "responder_linked"}


def test_on_but_not_built_it_says_so(api):
    api.cad.responders = None
    status, got, _ = api.call("GET", "/api/v1/duty")
    assert (status, got["error"]["code"]) == (503, "unavailable")


def test_a_task_that_is_not_the_leader_writes_nothing(api):
    from sizeup.fence import FencedWrite
    api.hub.mdb.may_write = lambda: False
    with pytest.raises(FencedWrite):                                # the server answers it as a 503
        api.call("PUT", "/api/v1/me/duty", body={"on": True, "seq": 1, "age_s": 0})
    assert not api.hub.tables() & {"responder_changes"}


def test_a_device_revoked_while_its_body_comes_in_writes_nothing(api):
    from sizeup.api.v1.principal import Refusal

    def read(n):
        api.v1.resolver = lambda headers: Refusal("device_revoked", "signed out")
        return b'{"on": true, "seq": 1, "age_s": 0}'
    status, out, _, _ = api.v1.respond("PUT", "/api/v1/me/duty", "", VAL, read=read)
    assert (status, json.loads(out)["error"]["code"]) == (401, "device_revoked")
    assert not api.hub.tables() & {"responder_changes"}


# -- settle() --------------------------------------------------------------------------------------------------------

def test_settle_runs_after_a_cad_change_on_the_leader_only(api, monkeypatch):
    ran = []
    monkeypatch.setattr(api.hub.r, "settle", lambda: ran.append(1))
    api.service.turn()
    api.service.turn()
    assert len(ran) == 1                                            # nothing changed since
    api.hub.call()
    api.service.turn()
    assert len(ran) == 2
    api.leader = False
    api.hub.call(2)
    api.service.turn()
    assert len(ran) == 2
    api.leader = True                                               # taking over settles at once
    api.service.turn()
    assert len(ran) == 3


def test_a_settle_that_fails_is_tried_again(api, monkeypatch):
    def broken():
        raise RuntimeError("Jordan at 1 Example St")
    monkeypatch.setattr(api.hub.r, "settle", broken)
    api.hub.call()                                                  # the write is done before anything settles
    api.service.turn()
    api.service.turn()
    assert api.log == ["responders: RuntimeError"]                  # once, and the class only
    ran = []
    monkeypatch.setattr(api.hub.r, "settle", lambda: ran.append(1))
    api.service.turn()
    assert ran == [1]


def test_the_thread_stops_with_the_app(api):
    stop = threading.Event()
    t = threading.Thread(target=api.service.run, args=(stop,))
    t.start()
    stop.set()
    t.join(2)
    assert not t.is_alive()


# -- the config, and the hub as the app builds it --------------------------------------------------------------------

def test_it_needs_auth(tmp_path):
    for features, ok in (('["responders"]', False), ('["auth", "responders"]', True)):
        f = tmp_path / "config.toml"
        f.write_text(f'[cloud]\nrole = "hub"\n\n[mobile]\nenabled = true\nfeatures = {features}\n')
        if ok:
            assert load(f).mobile_features == ("auth", "responders")
        else:
            with pytest.raises(ConfigError, match='needs "auth"'):
                load(f)


@pytest.fixture
def signed_in(tmp_path, monkeypatch):
    """The hub as the app builds it, with the real sign-in: only Cloudflare Access is stood in for."""
    monkeypatch.setenv(TOKEN_KEYS, f"k1:{SECRET}")
    monkeypatch.setattr(sizeup_app, "access_verifier", lambda cfg: FakeAccess())
    h = HubRun(hub_cfg(tmp_path, mobile_enabled=True, mobile_features=("auth", "responders"),
                       mobile_clients=((CLIENT, "ios", (LINK,)),)))
    people(h.app.cad)
    yield h
    h.close()


def _sign_in(url, email) -> str:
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


def test_with_the_real_sign_in_and_server(signed_in):
    url, cad = signed_in.url, signed_in.app.cad
    head = {"Authorization": f"Bearer {_sign_in(url, 'val@example.org')}", "Content-Type": "application/json"}

    def put(path, body):
        status, _, raw = web(url, path, "PUT", head, json.dumps(body).encode())
        return status, json.loads(raw)

    status, got = put("/api/v1/me/duty", {"on": True, "seq": 1, "age_s": 0, "place": "hq"})
    assert status == 200 and got["current"]["place"]["id"] == "hq", got
    status, _, raw = web(url, "/api/v1/duty", headers=head)
    roster = json.loads(raw)
    assert status == 200 and [x["person"]["name"] for x in roster["items"]] == ["Val"]
    assert [p["id"] for p in roster["places"]] == [f["id"] for f in cad.firehouses]
    assert any(t.name == "responders" and t.is_alive() for t in threading.enumerate())
    cad.devices.revoke_device(cad.devices.db.devices("val@example.org")[0]["id"], "Casey")
    status, got = put("/api/v1/me/duty", {"on": False, "seq": 2, "age_s": 0})
    assert (status, got["error"]["code"]) == (401, "device_revoked")
