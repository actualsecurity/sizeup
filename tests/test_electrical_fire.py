""""Electrical fire" is a fire in a building unless the page names what carries wires (#1585). Invented streets."""
from __future__ import annotations

import pytest

from sizeup.cad import pagenest, runcards
from sizeup.dispatch import parse


def heard(words: str):
    return parse(f"Port Chester Fire Department, respond to {words} at 4 Sample Drive.")


def typed(d) -> tuple[str, str]:
    return runcards.from_page(d.incident_type, d.category, d.text)[:2]


def test_an_electrical_fire_is_a_structure_fire():
    d = heard("an electrical fire")
    assert (d.incident_type, d.category, typed(d), d.location) == ("Structure fire", "fire", ("STRU", ""), "4 sample drive")


@pytest.mark.parametrize("words", [
    "an electrical fire, wires down", "an electrical fire on a wire", "an electrical fire on a pole",
    "an electrical fire at the transformer",
    "an electrical fire in a manhole", "an electrical fire in a vault", "an electrical fire, utility",
    "an electrical fire at the meter outside", "an electrical odor", "arcing wires", "a transformer fire", "a pole fire"])
def test_wires_named_are_a_wires_call_as_before(words):
    d = heard(words)
    assert d.incident_type == "Wires down" and typed(d) == ("HAZARD", "WIRES")


def test_an_electrical_fire_with_no_address_keeps_its_place():
    d = parse("Port Chester Fire Department, electrical fire, the Sample Towers.")
    assert d.incident_type == "Structure fire" and "sample towers" in d.location


def test_a_county_structure_fire_covers_an_electrical_fire():
    """The nesting's veto (an emergency word the county's type does not cover) reads it the same way."""
    none = lambda name: False                                                                   # noqa: E731
    assert pagenest.emergency("an electrical fire at 4 Sample Drive", "STRU", "", none) == ""
    assert pagenest.emergency("an electrical fire, wires down", "STRU", "", none) == "electrical"
    assert pagenest.emergency("an electrical fire", "BLS", "", none) == "fire"


def test_no_electrical_fire_is_none():
    d = heard("an odor, no electrical fire,")
    assert d.incident_type not in ("Structure fire", "Wires down")
    none = lambda name: False                                                                   # noqa: E731
    assert pagenest.emergency("there is no electrical fire at 4 Sample Drive", "BLS", "", none) == ""
