"""The radio audio spec (#564), agreed before its handlers: its paths are not in openapi.yaml yet (a test keeps that and
the served routes the same set), so they are added to a copy here. A handler's pull request moves its path into
openapi.yaml and out of PENDING."""
from __future__ import annotations

import base64
import json

import yaml
from jsonschema import Draft202012Validator
from openapi_spec_validator import validate

from tests import openapi_spec as oas

PENDING = {
    "/api/v1/channels": "channels",
    "/api/v1/listen": "listen",
    "/api/v1/listen/{listen_id}/keep": "listen-keep",
    "/api/v1/listen/{listen_id}/end": "listen-end",
    "/api/v1/clips/{id}/audio": "clip-audio",
}


def load(rel: str):
    f = oas.SPEC_DIR / rel
    return oas.bundle(yaml.safe_load(f.read_text()), f)


def errors(schema, value) -> list[str]:
    return [e.message for e in Draft202012Validator(schema).iter_errors(value)]


def test_the_pending_spec_is_valid_and_its_examples_fit():
    doc = oas.spec()
    doc["paths"].update({path: load(f"paths/{name}.yaml") for path, name in PENDING.items()})
    validate(doc)
    checked = 0
    for path in PENDING:
        assert set(doc["paths"][path]) == {"get"}, path          # the app only reads, a listen included
        op = doc["paths"][path]["get"]
        assert "security" not in op, path                        # the document's: a device's token, never none
        for body in op["responses"].values():
            for media in (body.get("content") or {}).values():
                if "example" in media and "x-lines" not in media:
                    assert not errors(media["schema"], media["example"]), (path, errors(media["schema"], media["example"]))
                    checked += 1
    assert checked >= 3
    assert not any(p.startswith(("/api/v1/listen", "/api/v1/channels", "/api/v1/clips")) for p in oas.spec()["paths"])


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


def test_the_radio_rows_new_fields_wait_for_the_handler():
    schema = load("schemas/RadioAudio.yaml")
    assert not errors(schema, load("examples/RadioAudio.yaml"))
    row = load("schemas/IncidentDetail.yaml")["allOf"][1]["properties"]["radio"]["items"]
    assert not set(schema["properties"]) & set(row["properties"])      # served rows and the call's schema agree
