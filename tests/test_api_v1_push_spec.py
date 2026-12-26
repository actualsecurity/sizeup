"""The device push payload and choices (#563): the examples are what the schema says."""
from __future__ import annotations

import yaml
from jsonschema import Draft202012Validator

from sizeup.push import payload
from tests import openapi_spec as oas

PAYLOADS = sorted((oas.SPEC_DIR / "examples").glob("PushPayload*.yaml"))


def load(rel: str):
    f = oas.SPEC_DIR / rel
    return oas.bundle(yaml.safe_load(f.read_text()), f)


def errors(schema, value) -> list[str]:
    return [e.message for e in Draft202012Validator(schema).iter_errors(value)]


def test_every_payload_example_fits_and_only_a_critical_one_has_the_critical_sound():
    schema = load("schemas/PushPayload.yaml")
    assert len(PAYLOADS) >= 9
    for f in PAYLOADS:
        p = yaml.safe_load(f.read_text())
        assert not errors(schema, p), (f.name, errors(schema, p))
        aps, info = p["aps"], p["sizeup"]
        assert isinstance(aps.get("sound"), dict) == (aps["interruption-level"] == "critical"), f.name
        assert ("sound" in aps) == (info["phase"] == "new"), f.name          # updates and endings are silent
        assert ("content-available" in aps) == (info["kind"] in payload.WAKES), f.name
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
