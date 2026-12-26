"""The responder and duty spec (#567): its four paths, agreed before their handlers and now SERVED, held to the rules
they were agreed with. A path agreed ahead of its handler is listed in PENDING instead: it is added to a copy of
openapi.yaml and held to the same rules. (What the hub answers: tests/test_api_v1_responders.py.)"""
from __future__ import annotations

import pytest
import yaml
from jsonschema import Draft202012Validator
from openapi_spec_validator import validate

from tests import openapi_spec as oas

SERVED = {
    "/api/v1/incidents/{id}/responders": "responders",
    "/api/v1/me/incidents/{id}/response": "me-response",
    "/api/v1/duty": "duty",
    "/api/v1/me/duty": "me-duty",
}
PENDING: dict[str, str] = {}


def load(rel: str):
    f = oas.SPEC_DIR / rel
    return oas.bundle(yaml.safe_load(f.read_text()), f)


def with_paths(pending: dict) -> dict:
    doc = oas.spec()
    doc["paths"].update({path: load(f"paths/{name}.yaml") for path, name in pending.items()})
    return doc


def errors(schema, value) -> list[str]:
    return [e.message for e in Draft202012Validator(schema).iter_errors(value)]


def check(pending: dict) -> None:
    """A valid document, every example fits its schema, the only writes are a person's own, and none is public."""
    doc = with_paths(pending)
    validate(doc)
    for path in pending:
        for method, op in doc["paths"][path].items():
            assert "security" not in op, path                     # the document's: a device's token
            bodies = [op.get("requestBody", {}), *op["responses"].values()]
            found = [m for b in bodies for m in (b.get("content") or {}).values() if "example" in m]
            assert len(found) == (2 if method == "put" else 1), (method, path)
            for media in found:
                assert not errors(media["schema"], media["example"]), (method, path, errors(media["schema"], media["example"]))
            if method != "get":
                assert method in ("put", "delete") and path.startswith("/api/v1/me/"), (method, path)


def test_the_spec_is_valid_and_its_examples_fit():
    assert set(SERVED) <= set(oas.spec()["paths"])                 # served, so in openapi.yaml
    check({**SERVED, **PENDING})


@pytest.mark.parametrize("name", ["ResponseWrite", "DutyWrite"])
def test_a_write_cannot_go_without_what_orders_it(name):
    schema = load(f"schemas/{name}.yaml")
    assert {"seq", "age_s"} <= set(schema["required"])
    good = load(f"examples/{name}.yaml")
    for field in ("seq", "age_s"):
        assert errors(schema, {k: v for k, v in good.items() if k != field})
    assert errors(schema, {**good, "age_s": -1}) and errors(schema, {**good, "age_s": 86401})


def test_nobody_is_named_in_a_write_and_nobody_is_shown_by_email():
    for name in ("ResponseWrite", "DutyWrite"):
        assert not {"person", "person_id", "email", "unit_id"} & set(load(f"schemas/{name}.yaml")["properties"])
    assert not {"email", "role"} & set(load("schemas/Person.yaml")["properties"])      # a title is no role
