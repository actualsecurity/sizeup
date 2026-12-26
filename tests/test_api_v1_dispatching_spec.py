"""The "who is dispatching" spec (#1398), agreed before its handler. Held here: it is optional, a mode can be added later
without breaking a client, and it names nobody."""
from __future__ import annotations

from openapi_spec_validator import validate

from tests import openapi_spec as oas
from tests.test_api_v1_responders_spec import errors, load


def test_the_spec_is_valid_and_its_example_fits():
    validate(oas.spec())
    schema = load("schemas/Dispatching.yaml")
    assert not errors(schema, load("examples/Dispatching.yaml"))
    media = load("paths/snapshot.yaml")["get"]["responses"]["200"]["content"]["application/json"]
    assert media["example"]["dispatching"] == load("examples/Dispatching.yaml")
    assert not errors(media["schema"], media["example"])


def test_the_snapshot_may_leave_it_out_and_since_may_be_unknown():
    assert "dispatching" not in load("schemas/Snapshot.yaml")["required"]
    schema = load("schemas/Dispatching.yaml")
    assert schema["required"] == ["mode", "label"]
    assert not errors(schema, {"mode": "60control", "label": "60 Control is dispatching"})


def test_a_mode_added_later_breaks_no_client_and_nobody_is_named():
    schema = load("schemas/Dispatching.yaml")
    assert "enum" not in schema["properties"]["mode"]
    assert set(schema["properties"]) == {"mode", "label", "since"}


def test_a_switch_is_a_change_of_its_own_kind():
    assert "dispatching" in load("schemas/Change.yaml")["properties"]["kind"]["enum"]
