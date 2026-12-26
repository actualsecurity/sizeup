"""The incoming-page spec (#1229): its paths are served (tests/test_incoming.py), and hold to these rules."""
from __future__ import annotations

import yaml
from jsonschema import Draft202012Validator
from openapi_spec_validator import validate

from tests import openapi_spec as oas

PATHS = ("/api/v1/incoming-page", "/api/v1/me/incoming-pages/{key}", "/api/v1/me/incoming-pages/{key}/cancellation",
         "/api/v1/me/incoming-pages/{key}/details")


def load(rel: str):
    f = oas.SPEC_DIR / rel
    return oas.bundle(yaml.safe_load(f.read_text()), f)


def errors(schema, value) -> list[str]:
    return [e.message for e in Draft202012Validator(schema).iter_errors(value)]


def test_the_spec_is_valid_and_its_examples_fit():
    doc = oas.spec()
    validate(doc)
    for path in PATHS:
        for method, op in doc["paths"][path].items():
            assert "security" not in op, path                     # the document's: a device's token
            assert method == "get" or (method == "put" and path.startswith("/api/v1/me/")), (method, path)
            for body in [op.get("requestBody", {}), *op["responses"].values()]:
                for media in (body.get("content") or {}).values():
                    if "example" in media:
                        assert not errors(media["schema"], media["example"]), (path, errors(media["schema"], media["example"]))


def test_no_answer_can_claim_delivery():
    states = load("schemas/Delivery.yaml")["properties"]["state"]["enum"]
    assert "delivered" not in states and "sent" not in states


def test_a_press_names_nobody_and_cannot_go_without_its_age():
    schema = load("schemas/IncomingPageRaise.yaml")
    assert set(schema["properties"]) == {"age_s", "another_call", "type", "note"} and schema["required"] == ["age_s"]
    assert errors(schema, {}) and errors(schema, {"age_s": -1})


def test_a_source_is_the_phone_or_the_button_whatever_the_persons_role():
    source = load("schemas/IncomingPage.yaml")["properties"]["sources"]["items"]["properties"]
    assert source["kind"]["enum"] == ["phone", "button"]
