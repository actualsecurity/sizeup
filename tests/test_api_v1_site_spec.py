"""The site information spec (#1327): its paths are served (tests/test_api_v1_site.py), and hold to these rules."""
from __future__ import annotations

import yaml
from jsonschema import Draft202012Validator
from openapi_spec_validator import validate

from sizeup.cad import premise, preplan, preplan_docs
from tests import openapi_spec as oas

PATHS = ("/api/v1/site", "/api/v1/me/site-points/{key}", "/api/v1/me/site/points/{id}", "/api/v1/me/site-documents/{key}",
         "/api/v1/me/site/documents/{id}", "/api/v1/me/site-notes/{key}", "/api/v1/me/site/notes/{id}")


def load(rel: str):
    f = oas.SPEC_DIR / rel
    return oas.bundle(yaml.safe_load(f.read_text()), f)


def errors(schema, value) -> list[str]:
    return [e.message for e in Draft202012Validator(schema).iter_errors(value)]


def test_the_paths_are_valid_their_examples_fit_and_writes_are_the_persons_own():
    doc = oas.spec()
    validate(doc)
    for path in PATHS:
        for method, op in doc["paths"][path].items():
            assert "security" not in op, path                     # the document's: a device's token
            assert method == "get" or path.startswith("/api/v1/me/"), (method, path)
            for body in [op.get("requestBody", {}), *op["responses"].values()]:
                for media in (body.get("content") or {}).values():
                    if "example" in media:
                        assert not errors(media["schema"], media["example"]), (path, errors(media["schema"], media["example"]))


def test_the_bodies_say_one_building_and_a_direction_needs_a_place():
    ref = load("schemas/SiteRef.yaml")
    assert not errors(ref, {"place": "abc"}) and not errors(ref, {"lat": 41.5, "lon": -73.5})
    assert errors(ref, {}) and errors(ref, {"lat": 41.5}) and errors(ref, {"place": "abc", "lat": 41.5, "lon": -73.5})
    add = load("schemas/SiteDocumentAdd.yaml")
    body = {"kind": "photo", "title": "Example", "site": {"lat": 41.5, "lon": -73.5}}
    assert not errors(add, body) and errors(add, body | {"heading": 90}) and errors(add, body | {"lat": 41.5})
    assert not errors(add, body | {"lat": 41.5, "lon": -73.5, "heading": 0})
    assert errors(add, body | {"lat": 41.5, "lon": -73.5, "heading": 360})
    for name in ("SitePointChange", "SiteDocumentChange"):
        schema = load(f"schemas/{name}.yaml")
        assert errors(schema, {"note": "x"}) and not errors(schema, {"version": 1})     # never without the version


def test_the_limits_are_the_hubs():
    add, doc = load("schemas/SitePointAdd.yaml")["properties"], load("schemas/SiteDocumentAdd.yaml")["properties"]
    assert (add["label"]["maxLength"], add["note"]["maxLength"], add["level"]["maxLength"]) == (
        preplan.LABEL_MAX, preplan.NOTE_MAX, preplan.LEVEL_MAX)
    assert (doc["title"]["maxLength"], doc["floor"]["maxLength"]) == (preplan_docs.TITLE_MAX, preplan_docs.FLOOR_MAX)
    for name in ("SiteNoteAdd", "SiteNoteChange"):
        assert load(f"schemas/{name}.yaml")["properties"]["text"]["maxLength"] == premise.TEXT_MAX
    assert errors(load("schemas/SiteNoteChange.yaml"), {"text": "x"})                  # never without the version
    example = load("examples/Site.yaml")
    assert all(n["category"] in premise.CATEGORIES for n in example["notes"])
    assert all(p["kind"] in preplan.KINDS for p in example["points"])
    assert all(d["kind"] in preplan_docs.KINDS for d in example["documents"])


def test_me_says_what_may_be_added_and_the_header_fits_a_full_note():
    me = load("schemas/Me.yaml")
    assert "site_info" not in me["required"]                                          # absent while the feature is off
    site = me["properties"]["site_info"]
    assert not errors(site, {"add": False, "point_kinds": [], "document_kinds": []})
    assert errors(site, {"add": True})
    header = load("paths/me-site-document.yaml")["put"]["parameters"][1]
    assert header["schema"]["maxLength"] == 8192
