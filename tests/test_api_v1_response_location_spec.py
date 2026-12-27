"""The spec for location from the rig choice (#1380), agreed before its handlers. Held here: the same position request
and share answer as a tied phone's, people on the way apart from units, and nothing new that names a unit or a phone."""
from __future__ import annotations

from tests import openapi_spec as oas
from tests.test_api_v1_responders_spec import check, errors, load

SERVED = {"/api/v1/me/rig/sharing": "me-rig-sharing"}
PHASES = ["on_way", "at_firehouse", "left", "in_rig"]


def test_the_spec_is_valid_and_its_examples_fit():
    assert set(SERVED) <= set(oas.spec()["paths"])
    check(SERVED)


def test_the_consent_is_a_yes_or_no_and_nothing_else():
    schema = load("schemas/RigSharingWrite.yaml")
    assert not errors(schema, {"on": True}) and not errors(schema, {"on": False})
    for bad in ({}, {"on": "yes"}, {"on": True, "unit_id": "7"}, {"on": True, "device": "x"}):
        assert errors(schema, bad)


def test_one_position_request_and_answers_older_apps_still_read():
    assert set(load("schemas/RigFixes.yaml")["properties"]) == {"fixes"}
    assert load("schemas/RigPhoneWrite.yaml")["required"] == ["in_rig"]
    for name, new in (("MyRig", {"by", "phase", "ask", "place", "incident_id"}), ("RigFixResult", {"phase", "ask"}),
                      ("Snapshot", {"rig_sharing"}), ("ResponseResult", {"my_rig"}), ("RigPlaces", {"people"})):
        schema = load(f"schemas/{name}.yaml")
        assert new <= set(schema["properties"]) and not new & set(schema["required"]), name
    for name in ("MyRig", "RigFixResult"):
        assert load(f"schemas/{name}.yaml")["properties"]["phase"]["enum"] == PHASES


def test_a_person_on_the_way_is_no_unit():
    schema = load("schemas/RigPerson.yaml")
    assert not {"unit_id", "status", "live", "eta_at"} & set(schema["properties"])
    assert schema["properties"]["state"]["enum"] == ["on_way", "at_firehouse"]
    person = {"person": {"id": "7", "name": "Alex Sample", "callsign": ""}, "rig": {"id": "3", "name": "E99"},
              "incident_id": "1042", "place": {"id": "example-engine-1", "name": "Example Engine Co. 1"},
              "state": "at_firehouse", "lat": None, "lon": None, "at": None, "stale": False}
    places = load("schemas/RigPlaces.yaml")
    assert not errors(places, {**load("examples/RigPlaces.yaml"), "people": [person]})
    assert not errors(places, {**load("examples/RigPlaces.yaml"),
                              "people": [{**person, "state": "on_way", "lat": 0.001, "lon": 0.002, "at": 1.0}]})


def test_no_place_is_served_of_someone_at_the_firehouse():
    person = {"person": {"id": "7", "name": "Alex Sample", "callsign": ""}, "rig": {"id": "3", "name": "E99"},
              "incident_id": "1042", "place": {"id": "example-engine-1", "name": "Example Engine Co. 1"},
              "state": "at_firehouse", "lat": None, "lon": None, "at": None, "stale": False}
    schema = load("schemas/RigPerson.yaml")
    assert not errors(schema, person)
    for field in ("lat", "lon", "at"):
        assert errors(schema, {**person, field: 0.001}), field


def test_already_out_is_a_yes_of_its_own_and_only_a_yes():
    """#1401: the new field is optional, goes only with in_rig true, and the offer is no new phase."""
    write = load("schemas/RigPhoneWrite.yaml")
    assert not errors(write, {"in_rig": True}) and not errors(write, {"in_rig": True, "already_out": True})
    assert errors(write, {"in_rig": False, "already_out": True}) and errors(write, {"already_out": True})
    for name in ("MyRig", "RigFixResult"):
        schema = load(f"schemas/{name}.yaml")
        assert schema["properties"]["in_rig_offer"]["enum"] == ["ask", "open", "too_far"]
        assert "in_rig_offer" not in schema["required"]
