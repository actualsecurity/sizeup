"""The rig location spec (#1285), agreed before its handlers. Held here: a request can't name a unit, and places stay
out of the snapshot, so a moving rig never makes a phone read it again."""
from __future__ import annotations

from tests import openapi_spec as oas
from tests.test_api_v1_responders_spec import check, errors, load

RIGS = {
    "/api/v1/me/rig/position": "me-rig-position",
    "/api/v1/me/rig/phone": "me-rig-phone",
    "/api/v1/rigs": "rig-places",
}


def test_the_rig_spec_is_valid_and_its_examples_fit():
    assert set(RIGS) <= set(oas.spec()["paths"])                  # served, so in openapi.yaml
    check(RIGS)


def test_a_phone_says_where_and_never_which_unit():
    schema, good = load("schemas/RigFixes.yaml"), load("examples/RigFixes.yaml")
    assert not errors(schema, good)
    for extra in ({"unit_id": "7"}, {"unit": "E99"}):
        assert errors(schema, {**good, **extra})
        assert errors(schema, {"fixes": [{**good["fixes"][0], **extra}]})
    assert errors(schema, {"fixes": good["fixes"][:1] * 11})


def test_an_unknown_heading_or_speed_does_not_lose_the_fix():
    schema = load("schemas/RigFixes.yaml")
    assert not errors(schema, {"fixes": [{"lat": 0, "lon": 0, "age_s": 0, "heading": -1, "speed": -1}]})
    assert errors(schema, {"fixes": []})


def test_choosing_a_phone_names_neither_a_unit_nor_a_device():
    schema = load("schemas/RigPhoneWrite.yaml")
    assert schema["additionalProperties"] is False and set(schema["properties"]) == {"in_rig", "already_out"}


def test_the_snapshot_says_whose_rig_and_never_where_anything_is():
    assert "my_rig" not in load("schemas/Snapshot.yaml")["required"]
    for name in ("MyRig", "Unit"):
        assert not {"lat", "lon", "position"} & set(load(f"schemas/{name}.yaml")["properties"])
