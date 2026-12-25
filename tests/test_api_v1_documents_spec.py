"""The site documents spec (#1256), agreed before its handlers: its paths are not in openapi.yaml yet (a test keeps that and
the served routes the same set), so they are added to a copy here. The handler's pull request moves its paths into
openapi.yaml and `documents` into SizeUp.yaml."""
from __future__ import annotations

import yaml
from jsonschema import Draft202012Validator
from openapi_spec_validator import validate

from sizeup.cad.preplan_docs import KINDS, MAX_BYTES
from tests import openapi_spec as oas

PENDING = {
    "/api/v1/documents/{id}/file": "document-file",
    "/api/v1/documents/{id}/pages/{page}": "document-page",
}


def load(rel: str):
    f = oas.SPEC_DIR / rel
    return oas.bundle(yaml.safe_load(f.read_text()), f)


def test_the_pending_paths_are_valid_and_only_read():
    doc = oas.spec()
    doc["paths"].update({path: load(f"paths/{name}.yaml") for path, name in PENDING.items()})
    validate(doc)
    for path in PENDING:
        assert set(doc["paths"][path]) == {"get"}, path
        assert "security" not in doc["paths"][path]["get"], path      # the document's: a device's token, never none
    assert not any(p.startswith("/api/v1/documents") for p in oas.spec()["paths"])


def test_the_example_list_fits_and_waits_for_the_handler():
    schema, example = load("schemas/SizeUpDocuments.yaml"), load("examples/SizeUpDocuments.yaml")
    assert not [e.message for e in Draft202012Validator(schema).iter_errors(example)]
    assert "documents" not in load("schemas/SizeUp.yaml")["properties"]
    for d in example["documents"]:
        assert d["kind"] in KINDS and d["bytes"] <= MAX_BYTES
