"""A house number a page says after the word "number" (#1585): "Number four, Sample Drive, between ..." is 4 Sample
Drive; a rig's number is not. Invented streets."""
from __future__ import annotations

import pytest

from sizeup.dispatch import addresses, parse


def page(where: str) -> str:
    return f"Port Chester Fire Department, respond to a fire alarm, {where}."


@pytest.mark.parametrize("said", [
    "Number four, Sample Drive, between Model Street and Specimen Road", "Number 4, Sample Drive",
    "Number four, number four, Sample Drive", "number four, four, Sample Drive", "Number four Sample Drive"])
def test_the_number_said_so_is_the_house(said):
    words = f"Port Chester Fire Department, respond to a fire alarm. {said}."
    assert parse(words).location == "4 sample drive"
    assert addresses(words) == ["4 sample drive"]


@pytest.mark.parametrize("lead", ["respond to", "for", "at"])
def test_after_to_for_or_at(lead):
    words = f"Port Chester Fire Department, {lead} number four, Sample Drive."
    assert parse(words).location == "4 sample drive" and addresses(words) == ["4 sample drive"]


def test_the_shape_60_control_says_it_in_twice():
    words = ("Rye Brook. Number four, Sample Drive, between Model Street and Specimen Road, for an activated fire alarm, "
             "Rye Brook response, number four, Sample Drive.")
    assert parse(words).location == "4 sample drive"
    assert addresses(words) == ["4 sample drive"]


# the number is another thing's: read as before #1585, the street alone
@pytest.mark.parametrize("said", [
    "Engine number four, Sample Drive", "Engine number one, number four, Sample Drive",
    "engine number one and number four, Sample Drive", "Ladder number 2 and number 4, Sample Drive",
    "Engines number one, two, four, Sample Drive", "number one and four, Sample Drive",
    "box number four, respond to Sample Drive", "Engine 60, number four, Sample Drive",
    "pole number four, Sample Drive", "pole, number four, Sample Drive", "alarm number two, Sample Drive",
    "box number four, Sample Drive", "building number four, Sample Drive", "hydrant number four, Sample Drive",
    "company number four, Sample Drive", "station number four, Sample Drive", "firehouse number four, Sample Drive",
    "exit number four, Sample Drive", "apartment number four, Sample Drive",
    "Engine company number four, Sample Drive", "meet at exit number two, Sample Drive"])
def test_another_things_number_is_no_house(said):
    words = page(said)
    assert parse(words).location == "sample drive"
    assert addresses(words) == []
