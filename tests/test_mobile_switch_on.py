"""What switching the app on takes (#556): the `reads` feature from a config, and [mobile] keys from the hub's
environment. The values here are invented."""

from __future__ import annotations

import json
import re
from types import SimpleNamespace

import pytest

from sizeup import rbac
from sizeup.api.v1.handler import V1
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.routes import ROUTES
from sizeup.api.v1.switches import Switches
from sizeup.config import MOBILE_CRITICAL_ENV, MOBILE_ENV, ConfigError
from tests.test_api_v1_auth import conf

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
        "/api/v1/units", "/api/v1/alarms", "/api/v1/layers", "/api/v1/layers/{key}"}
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
    {"enabled": "yes"}, {"features": "stream"}, {"features": "push"}, {"features": "auth,pushes"},
    {"features": "incoming_page"}, {"features": "responders"}, {"features": "auth,rig_choice"}, {"clients": "not json"},
    {"clients": CLIENTS.replace("https://", "http://")}, {"clients": CLIENTS.replace("/app/signed-in", "/*")},
    {"apple_team_id": "abc"}, {"apple_bundle_ids": "org.example.sizeup,"}])
def test_a_bad_value_leaves_the_app_off_and_the_hub_starts(tmp_path, monkeypatch, bad):
    env(monkeypatch, **{"enabled": "true", **bad})
    cfg = conf(tmp_path, HUB)
    assert not cfg.mobile_enabled and re.match(r"off: a SIZEUP_MOBILE_ value", cfg.mobile_note)


def test_a_bad_value_in_the_file_still_stops_startup(tmp_path):
    with pytest.raises(ConfigError):
        conf(tmp_path, HUB + 'features = ["stream"]\n')


def test_only_a_hub_reads_them(tmp_path, monkeypatch):
    env(monkeypatch, enabled="true")
    assert not conf(tmp_path, "[mobile]\nenabled = false\n").mobile_enabled
