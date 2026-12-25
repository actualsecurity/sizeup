"""The rig location spec (#1285), agreed before its handlers. Held here: a request can't name a unit, and places stay
out of the snapshot, so a moving rig never makes a phone read it again."""
from __future__ import annotations

from tests.test_api_v1_responders_spec import check, errors, load

RIGS = {
    "/api/v1/me/rig/position": "me-rig-position",
    "/api/v1/rigs": "rig-places",
}


def test_the_rig_spec_is_valid_and_its_examples_fit():
    check(RIGS)


def test_a_phone_says_where_and_never_which_unit():
    schema, good = load("schemas/RigFixes.yaml"), load("examples/RigFixes.yaml")
    assert not errors(schema, good)
    for extra in ({"unit_id": "7"}, {"unit": "E99"}):
        assert errors(schema, {**good, **extra})
        assert errors(schema, {"fixes": [{**good["fixes"][0], **extra}]})
    assert errors(schema, {"fixes": good["fixes"][:1] * 11})


def test_fixes_are_empty_only_when_not_in_the_rig():
    schema, good = load("schemas/RigFixes.yaml"), load("examples/RigFixes.yaml")
    assert not errors(schema, {"fixes": [], "not_in_rig": True})
    assert errors(schema, {"fixes": []}) and errors(schema, {**good, "not_in_rig": True})


def test_the_snapshot_says_whose_rig_and_never_where_anything_is():
    assert "my_rig" not in load("schemas/Snapshot.yaml")["required"]
    for name in ("MyRig", "Unit"):
        assert not {"lat", "lon", "position"} & set(load(f"schemas/{name}.yaml")["properties"])
