"""The automatic-answer spec (#1334): what the agreed schemas take, before the handler. Everything is invented."""
from __future__ import annotations

import yaml
from jsonschema import Draft202012Validator

from tests import openapi_spec as oas


def errors(name: str, value) -> list[str]:
    f = oas.SPEC_DIR / "schemas" / f"{name}.yaml"
    return [e.message for e in Draft202012Validator(oas.bundle(yaml.safe_load(f.read_text()), f)).iter_errors(value)]


def test_a_write_may_say_it_is_automatic_or_withdraw_and_older_bodies_still_fit():
    by_hand = {"status": "responding", "to": "station", "seq": 4, "age_s": 1.0}
    assert not errors("ResponseWrite", by_hand)
    assert not errors("ResponseWrite", by_hand | {"auto": True})
    assert not errors("ResponseWrite", {"status": "withdrawn", "seq": 5, "age_s": 0})
    assert errors("ResponseWrite", by_hand | {"auto": "yes"})


def test_only_an_answer_may_be_marked_and_withdrawn_is_never_one():
    mine = {"person": {"id": "1", "name": "Casey Rivera", "callsign": "E1"}, "status": "responding", "to": "station",
            "eta_at": None, "updated_at": 100.0, "auto": True}
    assert not errors("Response", mine)
    f = oas.SPEC_DIR / "schemas" / "Response.yaml"
    assert "withdrawn" not in yaml.safe_load(f.read_text())["properties"]["status"]["enum"]
