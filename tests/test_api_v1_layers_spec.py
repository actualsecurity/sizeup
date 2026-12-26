"""The map layers spec (#565), agreed before its handlers: its paths are not in openapi.yaml yet (a test keeps that and
the served routes the same set), so they are added to a copy here. The handler's pull request moves them into
openapi.yaml."""
from __future__ import annotations

import yaml
from jsonschema import Draft202012Validator
from openapi_spec_validator import validate

from tests import openapi_spec as oas

PENDING = {"/api/v1/layers": "layers", "/api/v1/layers/{key}": "layer"}


def load(rel: str):
    f = oas.SPEC_DIR / rel
    return oas.bundle(yaml.safe_load(f.read_text()), f)


def errors(schema, value) -> list[str]:
    return [e.message for e in Draft202012Validator(schema).iter_errors(value)]


def test_the_pending_paths_are_valid_and_only_read():
    doc = oas.spec()
    doc["paths"].update({path: load(f"paths/{name}.yaml") for path, name in PENDING.items()})
    validate(doc)
    for path in PENDING:
        assert set(doc["paths"][path]) == {"get"}, path
        assert "security" not in doc["paths"][path]["get"], path      # the document's: a device's token, never none
    assert not any(p.startswith("/api/v1/layers") for p in oas.spec()["paths"])


def test_a_read_says_nothing_about_where_the_phone_is():
    for path, name in PENDING.items():
        params = load(f"paths/{name}.yaml")["get"]["parameters"]
        assert {(p["name"], p["in"]) for p in params} <= {("key", "path"), ("If-None-Match", "header")}, path


def test_the_examples_fit_and_agree():
    listed, points = load("examples/LayerList.yaml"), load("examples/LayerPoints.yaml")
    assert not errors(load("schemas/LayerList.yaml"), listed)
    assert not errors(load("schemas/LayerPoints.yaml"), points)
    of = {x["key"]: x for x in listed["layers"]}[points["key"]]
    assert of["version"] == points["version"] and of["count"] == len(points["points"])
