"""The draft spec for "in the rig until they aren't" (#1401). Held here: no new request field, status or route, only
optional fields an older app ignores."""
from __future__ import annotations

from tests.test_api_v1_responders_spec import errors, load


def test_responding_with_the_rig_is_an_answer_that_exists():
    write = load("schemas/ResponseWrite.yaml")
    assert not errors(write, {"status": "responding", "to": "scene", "rig": "3", "seq": 1, "age_s": 0})
    assert write["properties"]["status"]["enum"] == ["responding", "arrived", "not_coming", "withdrawn"]
    assert write["properties"]["to"]["enum"] == ["station", "scene"]


def test_older_apps_read_what_they_did():
    for name, new in (("RigChoice", "scene_rigs"), ("Response", "by_hub")):
        schema = load(f"schemas/{name}.yaml")
        assert new in schema["properties"] and new not in schema["required"], name
    assert set(load("schemas/RigPhoneWrite.yaml")["properties"]) == {"in_rig"}
