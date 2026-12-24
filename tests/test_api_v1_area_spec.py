"""The in-the-area spec (D5, proposed), apart from the responder spec so it can be dropped without it. Its privacy
rules are held here: the phone says in or out, and a body cannot carry anything else."""
from __future__ import annotations

import pytest

from tests.test_api_v1_responders_spec import PENDING, check, errors, load

AREA = {
    "/api/v1/area": "area",
    "/api/v1/me/area/sharing": "me-area-sharing",
    "/api/v1/me/area": "me-area",
}


def test_the_area_spec_is_valid_beside_the_responder_spec_and_its_examples_fit():
    check({**PENDING, **AREA})


@pytest.mark.parametrize("name, fields", [("AreaReport", {"inside", "seq", "age_s"}),
                                          ("AreaSharingWrite", {"sharing", "seq", "age_s"})])
def test_a_phone_can_send_nothing_but_these(name, fields):
    schema = load(f"schemas/{name}.yaml")
    assert schema["additionalProperties"] is False and set(schema["properties"]) == set(schema["required"]) == fields
    assert errors(schema, {**load(f"examples/{name}.yaml"), "lat": 0.0})


def test_a_report_cannot_turn_sharing_on():
    assert "sharing" not in load("schemas/AreaReport.yaml")["properties"]
