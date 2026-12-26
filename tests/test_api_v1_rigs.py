"""/api/v1 rig location from a phone (#1285): the three routes and `my_rig` over the real handler and CAD. The rules
themselves: test_rig_location.py. Invented people and places."""
import json

import pytest
from jsonschema import Draft202012Validator

from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.switches import Switches
from sizeup.cad.rigs import AT_KEY, Rigs
from sizeup.config import ConfigError, load
from sizeup.fence import FencedWrite
from tests.test_api_v1_responders_spec import load as spec_of
from tests.test_rig_location import PHONE, RIG, RIG2, TAB, call, make, person, seen_at_the_firehouse, uid  # noqa: F401 (autouse)

ARRIVE, COUNTING = Rigs._arrive, Rigs._counting        # as they are, before the fixture above stands in
POSITION, PHONE_TAP = "/api/v1/me/rig/position", "/api/v1/me/rig/phone"
SPOT = {"lat": 41.0050, "lon": -73.6700, "age_s": 1.0}


class Api:
    def __init__(self, tmp_path, on=True, **kw):
        self.cad, self.clock = make(tmp_path, **kw)
        self.log = []
        self.who = {"tab": (TAB, RIG), "phone": (PHONE, RIG), "other": ("device-other", RIG2)}
        ticks = iter(range(1, 10_000))
        self.v1 = V1(switches=Switches(lambda: True, lambda: {"rigs": on, "reads": True}), cad=self.cad,
                     resolver=lambda h: Principal(*self.who[h["Authorization"]]) if "Authorization" in h else None,
                     limits=Limits(clock=lambda: float(next(ticks))), log=self.log.append)

    def call(self, method, path, who="tab", body=None, headers=None):
        raw = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
        h = {**({"Authorization": who} if who else {}), **(headers or {})}
        status, out, _, extra = self.v1.respond(method, path, "", h, read=lambda n: raw)
        return status, json.loads(out) if out else None, extra

    def send(self, who="tab", *fixes):
        self.clock.t += 10
        return self.call("PUT", POSITION, who, {"fixes": list(fixes) or [SPOT]})


@pytest.fixture
def api(tmp_path):
    return Api(tmp_path)


def fits(name, value):
    schema = spec_of(f"schemas/{name}.yaml")
    assert not [e.message for e in Draft202012Validator(schema).iter_errors(value)], (name, value)


def test_a_rig_on_a_call_is_on_the_apps_map_where_the_newest_fix_says(api):
    call(api.cad, "E60")
    status, got, _ = api.send("tab", {**SPOT, "lat": 41.0040, "age_s": 9}, {**SPOT, "heading": 90, "accuracy": 5})
    assert status == 200 and got["share"] and got["kept"] and got["reason"] == "on_call" and got["every_s"] == 5
    fits("RigFixResult", got)
    status, places, extra = api.call("GET", "/api/v1/rigs", "other")
    assert status == 200
    fits("RigPlaces", places)
    mine = next(p for p in places["items"] if p["name"] == "E60")
    assert (mine["lat"], mine["live"], mine["heading"], mine["stale"]) == (41.0050, True, 90, False)
    assert mine["unit_id"] == got["unit_id"] and mine["at"] == pytest.approx(api.clock.t - 1)
    other = next(p for p in places["items"] if p["name"] == "E61")
    assert (other["live"], other["at"], other["heading"]) == (False, None, None)
    again = api.call("GET", "/api/v1/rigs", "other", headers={"If-None-Match": extra["ETag"]})
    assert again[0] == 304 and again[1] is None


def test_off_call_the_phone_is_told_to_stop(api):
    status, got, _ = api.send()
    assert status == 200 and not got["share"] and not got["kept"] and "every_s" not in got
    fits("RigFixResult", got)
    assert api.cad.rigs.positions() == {}


def test_only_the_chosen_phone_and_only_a_tap_moves_it(api):
    call(api.cad, "E60")
    status, got, _ = api.send("phone")
    assert (got["share"], got["reason"]) == (False, "other_phone") and api.cad.rigs.positions() == {}
    status, got, _ = api.call("PUT", PHONE_TAP, "phone", {"in_rig": False})         # not the chosen one: nothing
    assert status == 200 and got["my_rig"]["this_phone"] is False and got["my_rig"]["share"] is True
    status, got, _ = api.call("PUT", PHONE_TAP, "phone", {"in_rig": True})
    fits("RigPhoneResult", got)
    assert got["my_rig"]["this_phone"] is True and api.send("phone")[1]["kept"]
    assert api.send("tab")[1]["reason"] == "other_phone"


def test_not_in_the_rig_drops_the_place_at_once(api):
    call(api.cad, "E60")
    api.send()
    status, got, _ = api.call("PUT", PHONE_TAP, body={"in_rig": False})
    assert status == 200 and (got["my_rig"]["share"], got["my_rig"]["reason"]) == (False, "not_in_rig")
    assert api.cad.rigs.positions() == {}
    assert api.send()[1]["share"] is False


def test_a_person_tied_to_nothing_sends_and_taps_to_no_effect(api):
    call(api.cad, "E60")
    status, got, _ = api.send("other")
    assert (status, got["share"], got["unit_id"], got["reason"]) == (200, False, None, "not_tied")
    fits("RigFixResult", got)
    status, got, _ = api.call("PUT", PHONE_TAP, "other", {"in_rig": True})
    assert status == 200 and got["my_rig"] is None
    assert api.cad.rigs.positions() == {} and api.cad.rigs.phone_of("E60") == TAB


def test_the_snapshot_carries_my_rig_and_its_rev_moves_with_it(api):
    _, before, _ = api.call("GET", "/api/v1/snapshot")
    fits("MyRig", before["my_rig"])
    assert before["my_rig"]["name"] == "E60" and before["my_rig"]["share"] is False
    assert api.call("GET", "/api/v1/snapshot", "other")[1]["my_rig"] is None
    api.call("PUT", PHONE_TAP, "phone", {"in_rig": True})
    _, after, _ = api.call("GET", "/api/v1/snapshot")
    assert after["my_rig"]["this_phone"] is False and after["rev"] != before["rev"]


def test_a_standby_hub_says_try_again_and_never_stop(api):
    call(api.cad, "E60")
    api.cad.may_write = lambda: False
    for path, body in ((POSITION, {"fixes": [SPOT]}), (PHONE_TAP, {"in_rig": False})):
        status, got, extra = api.call("PUT", path, body=body)
        assert status == 503 and got["error"]["code"] == "updating" and extra["Retry-After"]
    api.cad.may_write = lambda: True
    assert api.send()[1]["kept"]


def test_a_handover_during_a_tap_is_the_servers_to_answer(api, monkeypatch):
    def fenced(*a):
        raise FencedWrite("standby")
    monkeypatch.setattr(api.cad.rigs, "choose_phone", fenced)
    with pytest.raises(FencedWrite):
        api.call("PUT", PHONE_TAP, body={"in_rig": True})


@pytest.mark.parametrize("path,body", [
    (POSITION, {"fixes": []}), (POSITION, {"fixes": [SPOT] * 11}), (POSITION, {"fixes": [{**SPOT, "unit": "E61"}]}),
    (POSITION, {"fixes": [SPOT], "unit": "E61"}), (POSITION, {"fixes": [{"lat": 41, "lon": -73}]}),
    (POSITION, {"fixes": [{**SPOT, "lat": "41"}]}), (POSITION, b'{"fixes":[{"lat":NaN,"lon":0,"age_s":0}]}'),
    (POSITION, None), (PHONE_TAP, {"in_rig": "yes"}), (PHONE_TAP, {"in_rig": True, "device": "x"}),
    *((POSITION, {"fixes": [{**SPOT, name: sign * 10 ** 400}]}) for name in
      ("lat", "lon", "age_s", "heading", "speed", "accuracy") for sign in (1, -1)),
])
def test_a_body_that_is_not_the_specs_is_refused(api, path, body):
    status, got, _ = api.call("PUT", path, body=body)
    assert status == 400 and got["error"]["code"] == "bad_request"


def test_no_place_is_logged(api):
    call(api.cad, "E60")
    api.send()
    api.send("tab", {**SPOT, "accuracy": 500})
    api.call("PUT", POSITION, body={"fixes": [{**SPOT, "lat": 999}]})
    assert "41.005" not in "\n".join(api.log)


def test_with_the_feature_off_there_is_nothing(tmp_path):
    api = Api(tmp_path, on=False)
    for method, path in (("PUT", POSITION), ("PUT", PHONE_TAP), ("GET", "/api/v1/rigs")):
        assert api.call(method, path)[0] == 404
    assert "my_rig" not in api.call("GET", "/api/v1/snapshot")[1]
    assert api.call("GET", "/api/v1/rigs", who=None)[0] == 404


def test_signed_out_is_refused(api):
    assert api.call("GET", "/api/v1/rigs", who=None)[0] == 401


def test_the_config_needs_auth_with_it(tmp_path):
    f = tmp_path / "c.toml"
    for features, ok in (('["rigs"]', False), ('["auth", "rigs"]', True)):
        f.write_text(f'[cloud]\nrole = "hub"\n[mobile]\nenabled = true\nfeatures = {features}\n')
        if ok:
            assert load(f).mobile_features == ("auth", "rigs")
        else:
            with pytest.raises(ConfigError, match="rigs"):
                load(f)


def test_the_places_are_the_consoles_own(api):
    def seen(markers):
        return {(m["unit"], m["place"], m["lat"], m["lon"]) for m in markers}

    call(api.cad, "E60", "E61")
    api.send()
    assert seen(api.cad.map_places()) == seen(api.cad.state()["map"]["markers"])


def test_a_phone_not_yet_at_the_firehouse_is_told_to_go_on(api, monkeypatch):
    """#1384: share true and kept false, so the app goes on sending and nothing is served."""
    monkeypatch.setattr(Rigs, "_arrive", ARRIVE)
    monkeypatch.setattr(Rigs, "_counting", COUNTING)
    call(api.cad, "E60")
    status, got, _ = api.send()
    assert status == 200 and got["share"] and not got["kept"] and got["reason"] == "on_call" and got["every_s"] == 5
    fits("RigFixResult", got)
    assert api.cad.rigs.positions() == {}


@pytest.mark.parametrize("who", ["tab", "phone"])
def test_a_phone_is_taken_off_its_rig_from_any_of_the_persons_phones(api, who):
    """#1392: the place goes at once, the tie stays, and saying it again changes nothing."""
    call(api.cad, "E60")
    api.send()
    for _ in range(2):
        status, got, _ = api.call("DELETE", PHONE_TAP, who)
        assert status == 200 and got["my_rig"]["this_phone"] is None and got["my_rig"]["share"] is True
        fits("RigPhoneResult", got)
        assert api.cad.rigs.positions() == {} and api.cad.rigs.phone_of("E60") is None
    assert api.cad.rigs.unit_of(RIG) == "E60"
    assert (api.send()[1]["reason"], api.cad.rigs.positions()) == ("no_phone", {})


def test_someone_elses_removal_touches_nothing_and_a_standby_says_try_again(api):
    call(api.cad, "E60")
    status, got, _ = api.call("DELETE", PHONE_TAP, "other")
    assert status == 200 and got["my_rig"] is None and api.cad.rigs.phone_of("E60") == TAB
    api.cad.may_write = lambda: False
    status, got, extra = api.call("DELETE", PHONE_TAP)
    assert status == 503 and got["error"]["code"] == "updating" and extra["Retry-After"]
    assert api.cad.rigs.phone_of("E60") == TAB


def test_taken_off_and_put_back_it_must_be_seen_at_the_firehouse_again(api, monkeypatch):
    monkeypatch.setattr(Rigs, "_arrive", ARRIVE)
    monkeypatch.setattr(Rigs, "_counting", COUNTING)
    call(api.cad, "E60")
    api.cad.store.meta_put(AT_KEY, json.dumps({str(uid(api.cad, "E60")): {"who": person(api.cad, RIG), "device": TAB}}))
    api.call("DELETE", PHONE_TAP)
    assert api.cad.store.meta_get(AT_KEY) == "{}"
