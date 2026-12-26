"""The in-the-area spec (D5), in its own file. Its privacy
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


@pytest.mark.parametrize("name, required, optional", [
    ("AreaReport", {"inside", "seq", "age_s"}, {"at", "for_s"}),
    ("AreaSharingWrite", {"sharing", "seq", "age_s"}, set())])
def test_a_phone_can_send_nothing_but_these(name, required, optional):
    schema = load(f"schemas/{name}.yaml")
    assert schema["additionalProperties"] is False and set(schema["required"]) == required
    assert set(schema["properties"]) == required | optional
    assert errors(schema, {**load(f"examples/{name}.yaml"), "lat": 0.0})


def test_an_older_report_still_fits_and_a_firehouse_comes_with_its_time():
    schema = load("schemas/AreaReport.yaml")
    old = {"inside": True, "seq": 1, "age_s": 0}
    assert not errors(schema, old) and not errors(schema, {**old, "at": "", "for_s": 5})
    assert errors(schema, {**old, "at": ""}) and errors(schema, {**old, "for_s": 5})


def test_a_report_cannot_turn_sharing_on():
    assert "sharing" not in load("schemas/AreaReport.yaml")["properties"]
