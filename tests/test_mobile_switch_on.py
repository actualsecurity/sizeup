"""What switching the app on takes (#556): the `reads` feature from a config, and [mobile] keys from the hub's
environment. The values here are invented."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from sizeup import rbac
from sizeup.api.v1.handler import V1
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.routes import ROUTES
from sizeup.api.v1.switches import Switches
from sizeup.config import MOBILE_CRITICAL_ENV, MOBILE_ENV, ConfigError, _mobile_with_env
from tests.test_api_v1_auth import conf
from tests.test_health import Rig

HUB = '[cloud]\nrole = "hub"\n[mobile]\nenabled = false\n'
LINK = "https://hub.example.org/app/signed-in"
CLIENTS = json.dumps([{"id": "sizeup-ios", "platform": "ios", "redirect_uris": [LINK]}])


@pytest.fixture(autouse=True)
def no_env(monkeypatch):
    for name in (*MOBILE_ENV.values(), MOBILE_CRITICAL_ENV):
        monkeypatch.delenv(name, raising=False)


def env(monkeypatch, **values):
    for key, value in values.items():
        monkeypatch.setenv(MOBILE_ENV[key], value)


def test_a_config_can_switch_on_reads(tmp_path):
    cfg = conf(tmp_path, HUB + 'features = ["auth", "reads"]\n')
    assert cfg.mobile_features == ("auth", "reads") and not cfg.mobile_enabled


def test_responders_switches_on_the_same_way_and_is_off_by_default(tmp_path, monkeypatch):
    assert "responders" not in conf(tmp_path, HUB).mobile_features
    assert conf(tmp_path, HUB + 'features = ["auth", "responders"]\n').mobile_features == ("auth", "responders")
    env(monkeypatch, enabled="true", features="auth,responders", clients=CLIENTS)
    cfg = conf(tmp_path, HUB)
    assert cfg.mobile_enabled and cfg.mobile_features == ("auth", "responders") and cfg.mobile_note == ""


def test_every_reads_route_wants_a_device_and_the_read_role():
    reads = [r for r in ROUTES if r.flag == "reads"]
    assert {r.path for r in reads} == {
        "/api/v1/snapshot", "/api/v1/incidents", "/api/v1/incidents/{id}", "/api/v1/incidents/{id}/size-up",
        "/api/v1/units", "/api/v1/alarms", "/api/v1/prealerts/{id}", "/api/v1/layers", "/api/v1/layers/{key}"}
    assert all(r.method == "GET" and r.need == "device" and r.role == "read" for r in reads)


@pytest.mark.parametrize("path", sorted(r.path for r in ROUTES if r.flag == "reads"))
def test_a_reads_route_refuses_without_a_device_and_without_the_read_role(monkeypatch, path):
    who = {"role": "viewer", "may": "viewer", "active": True}
    v1 = V1(switches=Switches(lambda: True, lambda: {"reads": True}),
            resolver=lambda h: Principal("device", "val@example.org") if "Authorization" in h else None)
    v1.reads = SimpleNamespace(standing=lambda p: dict(who) if who else None)     # the role check asks only this
    url = path.replace("{id}", "1").replace("{key}", "rail-poles")

    def answer(signed_in=True):
        status, body, _, _ = v1.respond("GET", url, "", {"Authorization": "x"} if signed_in else {})
        return status, (json.loads(body).get("error") or {}).get("code") if body else None

    assert answer(signed_in=False) == (401, "unauthorized")
    who["active"] = False
    assert answer() == (403, "user_inactive")
    who["active"] = True
    monkeypatch.setitem(rbac.MAY, "viewer", ())                 # a role that may not read
    assert answer() == (403, "forbidden")
    monkeypatch.undo()
    if path.startswith("/api/v1/layers"):                       # ... and with it, the handler is reached
        assert answer() == ((200, None) if path == "/api/v1/layers" else (404, "not_found"))
    who.clear()
    assert answer() == (403, "forbidden")                       # nobody the hub knows


def test_the_environment_switches_on_what_the_file_leaves_off(tmp_path, monkeypatch):
    env(monkeypatch, enabled="true", features="auth, reads", clients=CLIENTS, apple_team_id="ABCDE12345",
        apple_bundle_ids="org.example.sizeup")
    cfg = conf(tmp_path, HUB)
    assert cfg.mobile_enabled and cfg.mobile_features == ("auth", "reads") and cfg.mobile_note == ""
    assert cfg.mobile_clients == (("sizeup-ios", "ios", (LINK,)),)
    assert cfg.mobile_apple_team_id == "ABCDE12345" and cfg.mobile_apple_bundle_ids == ("org.example.sizeup",)


def test_the_environment_switches_on_the_stream_with_the_sign_in(tmp_path, monkeypatch):
    env(monkeypatch, enabled="true", features="auth,reads,stream")
    cfg = conf(tmp_path, HUB)
    assert cfg.mobile_enabled and cfg.mobile_features == ("auth", "reads", "stream") and cfg.mobile_note == ""


def test_the_environment_switches_on_push_time_sensitive_with_no_setting(tmp_path, monkeypatch):
    env(monkeypatch, enabled="true", features="auth,reads,push")
    cfg = conf(tmp_path, HUB)
    assert cfg.mobile_enabled and cfg.mobile_features == ("auth", "reads", "push") and cfg.mobile_note == ""
    assert cfg.mobile_critical_alerts is False      # until Apple approves: everything critical goes time-sensitive


@pytest.mark.parametrize("value, on_file, on", [
    ("true", "false", True), ("false", "true", False), ("yes", "true", False), ("TRUE", "false", False),
    ("", "true", True), ("none", "true", True), ("", "false", False)])
@pytest.mark.parametrize("others", [{}, {"features": "auth,reads,push"}])
def test_critical_alerts_from_the_environment_never_leaves_the_app_off(tmp_path, monkeypatch, value, on_file, on, others):
    monkeypatch.setenv(MOBILE_CRITICAL_ENV, value)
    env(monkeypatch, **others)
    cfg = conf(tmp_path, HUB.replace("false", "true") + f"critical_alerts = {on_file}\n")
    assert cfg.mobile_enabled and cfg.mobile_critical_alerts is on and cfg.mobile_note == ""


def test_the_environment_switches_off_what_the_file_has_on(tmp_path, monkeypatch):
    env(monkeypatch, enabled="false")
    assert not conf(tmp_path, HUB.replace("false", "true")).mobile_enabled


@pytest.mark.parametrize("value", ["", "none", "  none  "])
def test_an_unset_value_leaves_the_file(tmp_path, monkeypatch, value):
    env(monkeypatch, enabled=value, features=value, clients=value, apple_team_id=value, apple_bundle_ids=value)
    cfg = conf(tmp_path, HUB + 'features = ["auth"]\n')
    assert not cfg.mobile_enabled and cfg.mobile_features == ("auth",) and cfg.mobile_clients == ()


@pytest.mark.parametrize("bad", [
    {"enabled": "yes"}, {"clients": "not json"}, {"features": "auth,pushes", "clients": "not json"},
    {"clients": CLIENTS.replace("https://", "http://")}, {"clients": CLIENTS.replace("/app/signed-in", "/*")},
    {"apple_team_id": "abc"}, {"apple_bundle_ids": "org.example.sizeup,"}])
def test_a_bad_value_leaves_the_app_off_and_the_hub_starts(tmp_path, monkeypatch, bad):
    env(monkeypatch, **{"enabled": "true", **bad})
    cfg = conf(tmp_path, HUB)
    assert not cfg.mobile_enabled and re.match(r"off: a SIZEUP_MOBILE_ value", cfg.mobile_note)


@pytest.mark.parametrize("named, on, said", [
    ("auth,reads,push,a_later_one", ("auth", "reads", "push"), ["'a_later_one' is not known"]),
    ("reads,a_later_one,push,auth", ("reads", "push", "auth"), ["'a_later_one' is not known"]),   # any order
    ("auth,reads,pushes", ("auth", "reads"), ["'pushes' is not known"]),
    ("auth,push,incoming_page", ("auth", "push"), ['"incoming_page" needs']),        # (no [prealert] here)
    ("reads,push,stream,media", ("reads",), ["push needs auth", '"stream" needs "auth"', '"media"']),
    ("reads,responders,rig_choice", ("reads",), ['"responders" needs "auth"', '"rig_choice" needs "responders"']),
    ("auth,reads,rig_choice,rigs", ("auth", "reads", "rigs"), ['"rig_choice" needs "responders"']),
    ("a_later_one", (), ["'a_later_one' is not known"])])
def test_a_feature_that_cannot_run_is_left_out_by_itself_and_said(tmp_path, monkeypatch, named, on, said):
    env(monkeypatch, enabled="true", features=named, clients=CLIENTS)
    cfg = conf(tmp_path, HUB)
    assert cfg.mobile_enabled and cfg.mobile_features == on and cfg.mobile_clients
    assert cfg.mobile_note.startswith("left out of SIZEUP_MOBILE_FEATURES: ")
    assert all(x in cfg.mobile_note for x in said) and cfg.mobile_note.count(";") == len(said) - 1, cfg.mobile_note


def test_nothing_is_switched_on_that_was_not_named(tmp_path, monkeypatch):
    env(monkeypatch, enabled="true", features="rig_choice,incoming_page,a_later_one")
    assert conf(tmp_path, HUB + 'features = ["auth", "reads", "push"]\n').mobile_features == ()


ON = 'features_on = ["map_outlines", "map_objects"]\n'


@pytest.mark.parametrize("named, on, said", [
    ("auth,reads", ("auth", "reads", "map_outlines", "map_objects"), ""),                  # on by the update alone
    ("auth,reads,map_objects", ("auth", "reads", "map_objects", "map_outlines"), ""),      # in both: once
    ("auth,reads,-map_objects", ("auth", "reads", "map_outlines"), ""),                    # taken out
    ("-map_objects,auth,reads,map_objects", ("auth", "reads", "map_outlines"), ""),        # ... wins over both lists
    ("auth,reads,push,-push", ("auth", "reads", "map_outlines", "map_objects"), ""),
    ("auth,reads,-a_later_one", ("auth", "reads", "map_outlines", "map_objects"), "'-a_later_one' is not known"),
    ("reads", ("reads",), ""), ("auth,reads,-auth", ("reads",), "")])                      # no sign-in: nothing added
def test_features_the_update_brings_join_the_environments(tmp_path, monkeypatch, named, on, said):
    env(monkeypatch, enabled="true", features=named)
    cfg = conf(tmp_path, HUB + ON)
    assert cfg.mobile_enabled and cfg.mobile_features == on
    assert said in cfg.mobile_note if said else cfg.mobile_note == ""


def test_a_feature_the_update_brings_without_its_partner_costs_only_itself(tmp_path, monkeypatch):
    env(monkeypatch, enabled="true", features="auth,reads,push")
    cfg = conf(tmp_path, HUB + 'features_on = ["rig_choice", "map_objects"]\n')
    assert cfg.mobile_enabled and cfg.mobile_features == ("auth", "reads", "push", "map_objects")
    assert '"rig_choice" needs "responders"' in cfg.mobile_note


def test_the_update_alone_never_switches_the_app_on(tmp_path, monkeypatch):
    assert conf(tmp_path, HUB + ON).mobile_features == ()                      # nothing named anywhere
    env(monkeypatch, enabled="false", features="auth,reads")
    assert not conf(tmp_path, HUB + ON).mobile_enabled
    assert conf(tmp_path, HUB + 'features = ["auth"]\n' + ON.replace('"map_outlines", ', "")).mobile_features[0] == "auth"


@pytest.mark.parametrize("bad", ['features_on = ["a_later_one"]\n', 'features_on = "map_objects"\n', "features_on = [1]\n",
                                 'features = "auth"\n' + ON])
def test_a_bad_list_in_the_file_stops_startup(tmp_path, bad):
    with pytest.raises(ConfigError):
        conf(tmp_path, HUB + bad)


def test_the_hubs_own_file_switches_on_the_map_and_holds_the_base_map(monkeypatch):
    section = {"mobile": tomllib.loads(Path("deploy/hub/config.hub.toml").read_text())["mobile"]}
    env(monkeypatch, enabled="true", features="auth,reads,stream,push")
    got = _mobile_with_env(section, "hub", True)
    assert got["mobile_enabled"] and not got.get("mobile_note")
    assert got["mobile_features"] == ("auth", "reads", "stream", "push", "map_outlines", "map_objects", "alert_aircraft")


def test_the_health_panel_says_what_was_left_out_and_nothing_is_pushed(tmp_path):
    hub = Rig()
    assert "mobile_config" not in {a["key"] for a in hub.h.alerts()}
    hub.h.tick()
    assert "mobile_config" not in hub.h.active
    hub.h.mobile_note = "left out of SIZEUP_MOBILE_FEATURES: 'a_later_one' is not known to this version"
    hub.h.tick()
    said = next(a for a in hub.h.panel()["alerts"] if a["key"] == "mobile_config")
    assert said["severity"] == "warning" and "a_later_one" in said["text"] and not said["pushed"]
    hub.hub.now += 7 * 3600
    hub.h.tick()
    assert not [m for m in hub.n.msgs if "App settings" in m["title"]]


def test_a_bad_value_in_the_file_still_stops_startup(tmp_path):
    with pytest.raises(ConfigError):
        conf(tmp_path, HUB + 'features = ["stream"]\n')


def test_only_a_hub_reads_them(tmp_path, monkeypatch):
    env(monkeypatch, enabled="true")
    assert not conf(tmp_path, "[mobile]\nenabled = false\n").mobile_enabled
