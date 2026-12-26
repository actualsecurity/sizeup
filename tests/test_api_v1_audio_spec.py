"""The live radio spec (#564): the listen's paths are served (sizeup/api/v1/listen.py); its lines are held to their shapes."""
from __future__ import annotations

import base64
import json

import yaml
from jsonschema import Draft202012Validator
from openapi_spec_validator import validate

from tests import openapi_spec as oas

def load(rel: str):
    f = oas.SPEC_DIR / rel
    return oas.bundle(yaml.safe_load(f.read_text()), f)


def errors(schema, value) -> list[str]:
    return [e.message for e in Draft202012Validator(schema).iter_errors(value)]


def test_a_listen_is_three_reads_that_need_a_signed_in_device():
    doc = oas.spec()
    validate(doc)
    for path in ("/api/v1/listen", "/api/v1/listen/{listen_id}/keep", "/api/v1/listen/{listen_id}/end"):
        assert set(doc["paths"][path]) == {"get"}                  # the app only reads, a listen included
        assert "security" not in doc["paths"][path]["get"]         # the document's: a device's token, never none


def test_every_line_of_the_example_listen_fits():
    media = load("paths/listen.yaml")["get"]["responses"]["200"]["content"]["application/x-ndjson"]
    lines = [json.loads(line) for line in media["example"].splitlines() if line]
    for line in lines:
        assert not errors(media["x-lines"], line), (line["type"], errors(media["x-lines"], line))
    assert lines[0]["type"] == "listen" and lines[-1]["type"] == "close"
    audio = next(x for x in lines if x["type"] == "audio")
    assert len(base64.b64decode(audio["data"])) == audio["ms"] * 8      # 8 kHz mu-law: a byte a sample


def test_the_line_types_are_these_and_each_is_held_to_its_shape():
    schema = load("schemas/ListenLine.yaml")
    assert errors(schema, {"type": "audio", "sid": "x"}) and errors(schema, {})
    # "a line whose type the app does not know is ignored" is the app's rule; the hub sends only these
    assert {s["properties"]["type"]["const"] for s in schema["oneOf"]} == {
        "listen", "stream", "audio", "end", "alert", "status", "close"}
