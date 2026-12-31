"""`unconfirmed` on a unit of a call (#1672) and on an alarm (#1664): sent only when the row says so. Synthetic only."""
from pathlib import Path

import pytest

from sizeup.api.v1.serialize import _assignment, alarm
from tests.openapi_spec import _load

SCHEMAS = Path(__file__).resolve().parents[1] / "api" / "openapi" / "v1" / "schemas"


@pytest.mark.parametrize("served", [lambda row: _assignment(row), lambda row: alarm(row, "open")])
def test_unconfirmed_is_sent_only_when_the_row_says_so(served):
    row = {"id": 1, "unit_id": 1, "name": "E1", "status": "ER"}
    assert served({**row, "unconfirmed": True})["unconfirmed"] is True
    assert all("unconfirmed" not in served(r) for r in (row, {**row, "unconfirmed": False}, {**row, "unconfirmed": 0}))


def test_a_persons_all_clear_drops_it_and_the_hubs_own_ending_keeps_it():
    row = {"id": 1, "unconfirmed": True, "clear_at": 2.0}
    assert all("unconfirmed" not in alarm({**row, "clear_by": who}, "recent") for who in ("Casey", "", "an operator"))
    assert alarm({**row, "clear_by": "new transcript: no mayday"}, "recent")["unconfirmed"] is True


def test_the_spec_has_it_and_does_not_require_it():
    for name in ("Assignment", "Alarm"):
        schema = _load(SCHEMAS / f"{name}.yaml")
        assert schema["properties"]["unconfirmed"]["type"] == "boolean"
        assert "unconfirmed" not in schema["required"]
