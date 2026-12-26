"""Acknowledging a notice (#1349): the spec, held to the rules of the responder writes. (What the hub answers:
tests/test_api_v1_acknowledge.py.)"""
from __future__ import annotations

import yaml

from tests import openapi_spec as oas
from tests.test_api_v1_responders_spec import check, errors, load

SERVED = {"/api/v1/me/incidents/{id}/acknowledgement": "me-acknowledgement"}


def example(name: str):
    return yaml.safe_load((oas.SPEC_DIR / "examples" / f"{name}.yaml").read_text())


def test_the_path_and_its_examples_fit():
    assert set(SERVED) <= set(oas.spec()["paths"])
    check(SERVED)


def test_the_write_names_nobody_and_cannot_go_without_what_orders_it():
    schema, good = load("schemas/AcknowledgementWrite.yaml"), example("AcknowledgementWrite")
    assert set(schema["properties"]) == set(schema["required"]) == {"seq", "age_s"}
    for field in good:
        assert errors(schema, {k: v for k, v in good.items() if k != field})


def test_who_acknowledged_is_a_field_of_its_own_and_a_person_is_never_an_email():
    inc = load("schemas/Incident.yaml")
    assert "acknowledged" not in inc["required"]
    item = inc["properties"]["acknowledged"]["items"]
    assert set(item["properties"]) == {"person", "at"} and "email" not in item["properties"]["person"]["properties"]
    for answers in ("Response", "ResponseList"):                                        # never among the answers
        assert "acknowledg" not in (oas.SPEC_DIR / "schemas" / f"{answers}.yaml").read_text()


def test_a_notices_alert_has_its_own_category():
    schema, good = load("schemas/PushPayload.yaml"), example("PushPayloadDispatch")
    notice = {**good, "aps": {**good["aps"], "category": "notice"}}
    assert not errors(schema, notice)
    for change in ({"kind": "prealert"}, {"phase": "ended"}, {"drill": True}, {"test": True}):
        assert errors(schema, {**notice, "sizeup": {**good["sizeup"], **change}}), change
