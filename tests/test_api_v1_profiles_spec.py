"""The profile spec (#1273): its path, held to the same rules as the responder paths. (What the hub answers:
tests/test_api_v1_profiles.py.)"""
from __future__ import annotations

from tests import openapi_spec as oas
from tests.test_api_v1_responders_spec import check, errors, load

SERVED = {"/api/v1/me/profile": "me-profile"}


def test_the_spec_is_valid_and_its_examples_fit():
    assert set(SERVED) <= set(oas.spec()["paths"])
    check(SERVED)


def test_the_app_writes_the_company_and_nothing_else():
    schema = load("schemas/ProfileWrite.yaml")
    assert set(schema["properties"]) == {"company"} and schema["required"] == ["company"]
    assert not errors(schema, {"company": None})
    assert errors(schema, {})


def test_a_person_with_no_company_and_no_title_is_as_before():
    person = load("schemas/Person.yaml")
    assert person["required"] == ["id", "name", "callsign"]
    assert not errors(person, {"id": "1", "name": "Casey Example", "callsign": ""})


def test_a_persons_primary_unit_is_an_optional_board_code():
    person = load("schemas/Person.yaml")
    assert "primary_unit" not in person["required"] and person["properties"]["primary_unit"]["type"] == "string"
    assert load("examples/MyProfile.yaml")["person"]["primary_unit"] == "E99"
    assert set(load("schemas/ProfileWrite.yaml")["properties"]) == {"company"}      # not the person's to write
    assert not errors(load("schemas/MyProfile.yaml"), load("examples/MyProfile.yaml"))


def test_the_examples_with_titles_fit():
    for name in ("ResponseList", "DutyRoster"):
        assert not errors(load(f"schemas/{name}.yaml"), load(f"examples/{name}.yaml"))


def test_the_app_role_is_on_ones_own_me_only_and_optional():
    me = load("schemas/Me.yaml")
    assert "app_role" not in me["required"]
    assert "app_role_name" not in me["required"]
    assert not {"app_role", "app_role_name"} & set(load("schemas/Person.yaml")["properties"])


def test_the_admins_app_roles_are_not_a_fixed_list():
    me = load("schemas/Me.yaml")
    assert "enum" not in me["properties"]["app_role"] and me["properties"]["app_role"]["type"] == "string"
    mine = {"email": "casey@example.org", "name": "Casey Example", "role": "viewer", "tier": "read", "device_id": "dv1",
            "app_role": "probationary", "app_role_name": "Probationary"}
    assert not errors(me, mine)
