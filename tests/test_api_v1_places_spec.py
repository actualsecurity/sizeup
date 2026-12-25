"""The place look-up spec (#1257), agreed before its handlers: its paths are not in openapi.yaml yet (a test keeps that
and the served routes the same set), so they are added to a copy here and held to the same rules. The handler's pull
request moves them into openapi.yaml and out of PENDING."""
from __future__ import annotations

import yaml
from jsonschema import Draft202012Validator
from openapi_spec_validator import validate

from tests import openapi_spec as oas

PENDING = {"/api/v1/places": "places", "/api/v1/places/size-up": "places-size-up"}


def doc() -> dict:
    out = oas.spec()
    for path, name in PENDING.items():
        f = oas.SPEC_DIR / "paths" / f"{name}.yaml"
        out["paths"][path] = oas.bundle(yaml.safe_load(f.read_text()), f)
    return out


def test_the_spec_with_the_pending_paths_is_valid_openapi():
    validate(doc())


def test_the_examples_validate_against_their_schemas():
    d = doc()
    for path in PENDING:
        media = d["paths"][path]["get"]["responses"]["200"]["content"]["application/json"]
        errs = list(Draft202012Validator(media["schema"]).iter_errors(media["example"]))
        assert not errs, [e.message for e in errs][:3]


def test_a_places_size_up_has_every_part_of_an_incidents_in_the_same_shape():
    d = doc()

    def props(path):
        schema = d["paths"][path]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
        out = {}
        for s in schema.get("allOf", [schema]):
            out.update(s.get("properties") or {})
        return out

    def shape(node):
        """The non-null schema of a part, without its wording."""
        for option in node.get("oneOf") or [node]:
            if option.get("type") != "null":
                return strip(option)

    def strip(node):
        if isinstance(node, dict):
            return {k: strip(v) for k, v in node.items() if k != "description"}
        return [strip(v) for v in node] if isinstance(node, list) else node

    place = props("/api/v1/places/size-up")
    for path, parts in (("/api/v1/incidents/{id}/size-up", ("hydrants", "building", "history")),
                        ("/api/v1/incidents/{id}", ("premise", "preplan"))):
        for part in parts:
            assert shape(place[part]) == shape(props(path)[part]), part


def test_around_and_documents_are_the_shapes_of_an_incidents_size_up():
    place = yaml.safe_load((oas.SPEC_DIR / "schemas" / "PlaceSizeUp.yaml").read_text())["properties"]
    assert place["around"] == {"$ref": "./Around.yaml"}
    assert place["documents"]["items"] == {"$ref": "./SiteDocument.yaml"}
