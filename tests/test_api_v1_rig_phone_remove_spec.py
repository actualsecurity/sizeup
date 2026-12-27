"""The spec for taking a phone off its rig (#1392): a DELETE beside the PUT, naming nobody."""
from __future__ import annotations

from tests import openapi_spec as oas
from tests.test_api_v1_responders_spec import errors

PATH = "/api/v1/me/rig/phone"


def test_the_spec_and_its_example_fit():
    op = oas.spec()["paths"][PATH]["delete"]
    assert "security" not in op and "requestBody" not in op       # a device's token, and nobody to name
    media = op["responses"]["200"]["content"]["application/json"]
    assert not errors(media["schema"], media["example"])
    assert media["example"]["my_rig"]["this_phone"] is None       # no phone is chosen
    assert {"401", "403", "404", "429", "503"} <= set(op["responses"])
