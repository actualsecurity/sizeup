"""The profile spec (#1273), agreed before its handler: its path is not in openapi.yaml yet, so it is added to a copy and
held to the same rules as the responder paths. The handler's pull request moves it into openapi.yaml."""
from __future__ import annotations

from tests.test_api_v1_responders_spec import check, errors, load

PENDING = {"/api/v1/me/profile": "me-profile"}


def test_the_pending_spec_is_valid_and_its_examples_fit():
    check(PENDING)


def test_the_app_writes_the_company_and_nothing_else():
    schema = load("schemas/ProfileWrite.yaml")
    assert set(schema["properties"]) == {"company"} and schema["required"] == ["company"]
    assert not errors(schema, {"company": None})
    assert errors(schema, {})


def test_a_person_with_no_company_and_no_title_is_as_before():
    person = load("schemas/Person.yaml")
    assert person["required"] == ["id", "name", "callsign"]
    assert not errors(person, {"id": "1", "name": "Casey Example", "callsign": ""})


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
