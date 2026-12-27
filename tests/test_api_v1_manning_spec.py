"""The spec for which rigs are manned (#1441), agreed before its handler. Held here: one optional object on a unit that
older apps pass over, an open state, the area as a number only, and no change to what the change log holds."""
from __future__ import annotations

from tests import openapi_spec as oas
from tests.test_api_v1_responders_spec import errors, load


def test_the_spec_is_valid():
    assert "/api/v1/units" in oas.spec()["paths"]


def test_a_unit_without_it_is_as_before():
    unit = load("schemas/Unit.yaml")
    assert "manning" in unit["properties"] and "manning" not in unit["required"]


def test_the_object():
    schema = load("schemas/Manning.yaml")
    assert schema["required"] == ["state"] and "enum" not in schema["properties"]["state"]
    person = {"id": "7", "name": "Alex Sample", "callsign": ""}
    for good in (load("examples/Manning.yaml"), {"state": "could_be", "area": 1}, {"state": "could_be", "by": [person]},
                 {"state": "a_later_one"}, {"state": "crew_coming", "crew_coming": 1}, {"state": "manned", "crew_coming": 2}, {"state": "coming", "coming": [{"person": person, "at": 1767225600.0}]},
                 {"state": "coming", "coming": [{"person": person, "at": 1767225600.0, "eta_at": 1767225900.0}]}):
        assert not errors(schema, good), good
    for bad in ({}, {"state": "could_be", "area": 0}, {"state": "manned", "by": []},
                {"state": "could_be", "area": [person]}, {"state": "coming", "coming": [{"person": person}]},
                {"state": "coming", "coming": []}, {"state": "crew_coming", "crew_coming": 0}):
        assert errors(schema, bad), bad


def test_the_stream_says_it_changed_and_the_log_does_not():
    assert "manning" in load("schemas/StreamEvents.yaml")["properties"]
    assert "manning" not in str(load("schemas/Change.yaml"))
