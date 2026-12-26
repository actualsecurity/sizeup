"""Who is dispatching (#1398), served: the snapshot and the change stream of a real hub (test_api_v1_change_kinds.py's),
switched as the console switches it. Invented people."""
from __future__ import annotations

import pytest
from jsonschema import Draft202012Validator

from tests.test_api_v1_auth import RIVA
from tests.test_api_v1_change_kinds import Phone, Real
from tests.test_api_v1_responders_spec import load


@pytest.fixture
def hub(tmp_path, monkeypatch):
    h = Real(tmp_path, monkeypatch, ("auth", "reads", "stream", "dispatching"))      # (it starts in PCFD mode)
    yield h
    h.stop()


def said(phone) -> dict:
    return phone.get("/api/v1/snapshot")["dispatching"]


def test_a_switch_is_heard_at_once_and_the_snapshot_already_says_it(hub):
    phone = Phone(hub, RIVA)
    phone.quiet(1.5)
    before = phone.get("/api/v1/snapshot")
    assert before["dispatching"]["mode"] == "pcfd" and before["dispatching"]["label"] == "PCFD is dispatching"
    hub.app.cad.auto.set_mode("60control", "Lt. Ruiz")
    assert phone.hears("dispatching", "current") < 2.0
    after = phone.get("/api/v1/snapshot")
    assert after["rev"] != before["rev"]
    assert set(after["dispatching"]) == {"mode", "label", "since"}
    assert after["dispatching"]["label"] == "60 Control is dispatching"
    assert after["dispatching"]["since"] > before["dispatching"]["since"]
    Draft202012Validator(load("schemas/Dispatching.yaml")).validate(after["dispatching"])
    hub.app.cad.auto.set_mode("60control", "Lt. Ruiz")                   # no switch: nothing to tell
    assert not [c for c in phone.quiet(2.0) if c["kind"] == "dispatching"]


def test_a_mode_never_switched_has_no_since(hub):
    with hub.app.cad.store.tx() as db:
        db.execute("DELETE FROM settings_overrides WHERE section = 'dispatch_mode'")
    assert said(Phone(hub, RIVA)) == {"mode": "60control", "label": "60 Control is dispatching"}


def test_with_the_feature_off_nothing_is_said_or_told(tmp_path, monkeypatch):
    hub = Real(tmp_path, monkeypatch, ("auth", "reads", "stream"))
    try:
        phone = Phone(hub, RIVA)
        assert "dispatching" not in phone.get("/api/v1/snapshot")
        hub.app.cad.auto.set_mode("60control", "Lt. Ruiz")
        assert phone.quiet(2.0) == []
    finally:
        hub.stop()
