"""A house number a page says after the word "number" (#1585): "Number four, Sample Drive, between ..." is 4 Sample
Drive; a rig's number is not. Invented streets."""
from __future__ import annotations

import pytest

from sizeup.dispatch import addresses, parse


def page(where: str) -> str:
    return f"Port Chester Fire Department, respond to a fire alarm, {where}."


@pytest.mark.parametrize("said", [
    "Number four, Sample Drive, between Model Street and Specimen Road", "Number 4, Sample Drive",
    "Number four, number four, Sample Drive", "number four, four, Sample Drive", "Number four Sample Drive",
    "Engine 60, number four, Sample Drive"])
def test_the_number_said_so_is_the_house(said):
    assert parse(page(said)).location == "4 sample drive"
    assert addresses(page(said)) == ["4 sample drive"]


@pytest.mark.parametrize("said", [
    "Engine number four, Sample Drive", "Engine number one, number four, Sample Drive",
    "engine number one and number four, Sample Drive", "Ladder number 2 and number 4, Sample Drive",
    "Engines number one, two, four, Sample Drive", "number one and four, Sample Drive",
    "box number four, respond to Sample Drive"])
def test_a_rigs_number_or_a_list_is_no_house(said):
    assert addresses(page(said)) == []
