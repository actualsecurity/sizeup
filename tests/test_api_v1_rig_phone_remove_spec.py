"""The spec for taking a phone off its rig (#1392), agreed before its handler: a DELETE beside the PUT. It waits in a
file of its own until it is served, when its block moves into paths/me-rig-phone.yaml."""
from __future__ import annotations

from openapi_spec_validator import validate

from tests import openapi_spec as oas
from tests.test_api_v1_responders_spec import errors, load

PATH = "/api/v1/me/rig/phone"


def test_the_spec_is_valid_and_its_example_fits():
    doc = oas.spec()
    assert "delete" not in doc["paths"][PATH]                     # not served yet
    doc["paths"][PATH].update(load("paths/me-rig-phone-remove.yaml"))
    validate(doc)
    op = doc["paths"][PATH]["delete"]
    assert "security" not in op and "requestBody" not in op       # a device's token, and nobody to name
    media = op["responses"]["200"]["content"]["application/json"]
    assert not errors(media["schema"], media["example"])
    assert media["example"]["my_rig"]["this_phone"] is None       # no phone is chosen
    assert {"401", "403", "404", "429", "503"} <= set(op["responses"])
