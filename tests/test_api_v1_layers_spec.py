"""The map layers spec (#565): its paths are served (tests/test_api_v1_layers.py), and hold to these rules."""
from __future__ import annotations

import yaml
from jsonschema import Draft202012Validator
from openapi_spec_validator import validate

from tests import openapi_spec as oas

PATHS = {"/api/v1/layers": "layers", "/api/v1/layers/{key}": "layer"}


def load(rel: str):
    f = oas.SPEC_DIR / rel
    return oas.bundle(yaml.safe_load(f.read_text()), f)


def errors(schema, value) -> list[str]:
    return [e.message for e in Draft202012Validator(schema).iter_errors(value)]


def test_the_paths_are_in_the_spec_and_only_read():
    doc = oas.spec()
    validate(doc)
    for path in PATHS:
        assert set(doc["paths"][path]) == {"get"}, path
        assert "security" not in doc["paths"][path]["get"], path      # the document's: a device's token, never none


def test_a_read_says_nothing_about_where_the_phone_is():
    for path, name in PATHS.items():
        params = load(f"paths/{name}.yaml")["get"]["parameters"]
        assert {(p["name"], p["in"]) for p in params} <= {("key", "path"), ("If-None-Match", "header")}, path


def test_the_examples_fit_and_agree():
    listed, points = load("examples/LayerList.yaml"), load("examples/LayerPoints.yaml")
    assert not errors(load("schemas/LayerList.yaml"), listed)
    assert not errors(load("schemas/LayerPoints.yaml"), points)
    of = {x["key"]: x for x in listed["layers"]}[points["key"]]
    assert of["version"] == points["version"] and of["count"] == len(points["points"])
