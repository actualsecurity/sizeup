"""The device push spec (#563), agreed before its handlers: its paths are not in openapi.yaml yet (a test keeps that
and the served routes the same set), so they are added to a copy here. The handler's pull request moves them into
openapi.yaml and out of PENDING."""
from __future__ import annotations

import yaml
from jsonschema import Draft202012Validator
from openapi_spec_validator import validate

from tests import openapi_spec as oas

PENDING = {
    "/api/v1/me/push": "me-push",
    "/api/v1/me/push-choices": "me-push-choices",
    "/api/v1/me/push-tests/{key}": "me-push-test",
}
PAYLOADS = sorted((oas.SPEC_DIR / "examples").glob("PushPayload*.yaml"))


def load(rel: str):
    f = oas.SPEC_DIR / rel
    return oas.bundle(yaml.safe_load(f.read_text()), f)


def errors(schema, value) -> list[str]:
    return [e.message for e in Draft202012Validator(schema).iter_errors(value)]


def test_the_pending_spec_is_valid_and_its_examples_fit():
    doc = oas.spec()
    doc["paths"].update({path: load(f"paths/{name}.yaml") for path, name in PENDING.items()})
    validate(doc)
    for path in PENDING:
        assert path.startswith("/api/v1/me/")
        for op in doc["paths"][path].values():
            assert "security" not in op, path                     # the document's: a device's token
            for body in [op.get("requestBody", {}), *op["responses"].values()]:
                for media in (body.get("content") or {}).values():
                    if "example" in media:
                        assert not errors(media["schema"], media["example"]), (path, errors(media["schema"], media["example"]))


def test_every_payload_example_fits_and_only_a_critical_one_has_the_critical_sound():
    schema = load("schemas/PushPayload.yaml")
    assert len(PAYLOADS) >= 9
    for f in PAYLOADS:
        p = yaml.safe_load(f.read_text())
        assert not errors(schema, p), (f.name, errors(schema, p))
        aps, info = p["aps"], p["sizeup"]
        assert isinstance(aps.get("sound"), dict) == (aps["interruption-level"] == "critical"), f.name
        assert ("sound" in aps) == (info["phase"] == "new"), f.name          # updates and endings are silent
        assert len(info["id"].encode()) <= 64                                # APNs' collapse id limit


def test_only_the_three_loud_kinds_can_be_critical():
    props = load("schemas/PushChoices.yaml")
    loud = {k for k in props["properties"]}
    schema = load("schemas/PushChoices.yaml")
    base = yaml.safe_load((oas.SPEC_DIR / "examples" / "PushChoices.yaml").read_text())
    assert loud == set(base)
    for kind, allowed in (("dispatch", True), ("prealert", True), ("emergency", True), ("aircraft", False), ("radio", False)):
        assert (not errors(schema, {**base, kind: "critical"})) is allowed, kind


def test_only_an_open_calls_dispatch_can_be_answered_from_the_alert():
    schema = load("schemas/PushPayload.yaml")
    good = yaml.safe_load((oas.SPEC_DIR / "examples" / "PushPayloadDispatch.yaml").read_text())
    assert good["aps"]["category"] == "call" and not errors(schema, good)
    for change in ({"kind": "prealert"}, {"phase": "ended"}, {"drill": True}, {"test": True}):
        assert errors(schema, {**good, "sizeup": {**good["sizeup"], **change}}), change
    assert errors(schema, {**good, "sizeup": {k: v for k, v in good["sizeup"].items() if k != "incident"}})
    assert errors(schema, {**good, "aps": {**good["aps"], "category": "other"}})
    for f in PAYLOADS:
        p = yaml.safe_load(f.read_text())
        if p["sizeup"]["kind"] != "dispatch" or p["sizeup"]["phase"] == "ended":
            assert "category" not in p["aps"], f.name
