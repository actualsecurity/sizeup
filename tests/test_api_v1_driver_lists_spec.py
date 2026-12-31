"""The spec for driver lists (#1393) and a chief's answer putting a unit on the call (#1422), agreed before their
handlers. Held here: both only add optional fields to what the app reads, no request changes, and nothing of it is
anyone else's."""
from __future__ import annotations

from tests import openapi_spec as oas
from tests.test_api_v1_responders_spec import errors, load


def test_the_spec_is_valid():
    assert {"/api/v1/me/incidents/{id}/response", "/api/v1/incidents/{id}/responders"} <= set(oas.spec()["paths"])


def test_older_apps_read_what_they_did():
    for name, new in (("RigChoice", "from_list"), ("ResponseResult", "my_unit"), ("ResponseList", "my_unit")):
        schema = load(f"schemas/{name}.yaml")
        assert new in schema["properties"] and new not in schema["required"], name
    # no request says a unit: the hub goes by the answer and the tie
    assert set(load("schemas/ResponseWrite.yaml")["properties"]) == {"status", "auto", "to", "eta_s", "place", "rig",
                                                                     "seq", "age_s"}


def test_crew_is_optional_on_an_answer():
    schema = load("schemas/Response.yaml")
    assert "crew" in schema["properties"] and "crew" not in schema["required"]


def test_what_became_of_my_unit():
    schema = load("schemas/MyUnit.yaml")
    assert schema["properties"]["state"]["enum"] == ["waiting", "on", "not_put", "off"]
    for good in ({"id": "3", "name": "99X", "state": "on"},
                 {"id": "3", "name": "99X", "state": "not_put", "why": "no_location"}):
        assert not errors(schema, good)
    for bad in ({"id": "3", "name": "99X"}, {"id": "3", "name": "99X", "state": "moved"}):
        assert errors(schema, bad)


def test_only_ones_own():
    """Never on another person's answer."""
    assert "my_unit" not in load("schemas/Response.yaml")["properties"]
