"""The street endings a page's address is read by (#1540). Street names from the public gazetteer or made up; invented
house numbers."""

from __future__ import annotations

import pytest

from sizeup.cad.sources import same_place
from sizeup.dispatch import addresses, parse


def page(where: str):
    return parse(f"Port Chester Fire Department, respond to a fire alarm, {where}.")


@pytest.mark.parametrize("said", [
    # written and spoken endings the gazetteer's streets have
    "12 Lincoln Ter", "12 Lincoln Terr", "12 Avon Cir", "12 Washington Mews", "12 Tree Top Cres", "12 Gateway Plz",
    "12 Cayuga Trl", "12 Broadway", "12 East Broadway", "12 Crossway", "12 South Crossway", "12 Bluebird Hollow",
    "12 Eagles Bluff", "12 Robins Roost",
    # a type word inside the name
    "12 Country Ridge Drive", "12 Anderson Hill Road", "12 Terrace Avenue", "12 Country Ridge Close",
    "12 Country Ridge Circle", "12 Rye Ridge Plaza", "12 Ridge Boulevard", "12 Parkway Drive", "12 Hill Street",
    # the street's own first word
    "12 Old Orchard Road", "12 Old White Plains Road", "12 Cross Street",
    # the direction the name ends in
    "12 Grey Rock Road North", "12 Lake Drive South", "12 James Street East", "12 Church Street West"])
def test_the_whole_street_is_read(said):
    assert page(said).location == said.lower()
    assert addresses(f"Fire alarm, {said}.") == [said.lower()]


@pytest.mark.parametrize("tail", ["apartment 2", "cross of Sample Road", "between Sample Street and Model Street",
                                  "for a water condition", "12 Lake Drive South", "Port Chester"])
def test_a_direction_stays_when_the_words_go_on(tail):
    assert parse(f"Port Chester Fire Department, respond to 12 Lake Drive South {tail}.").location == "12 lake drive south"


@pytest.mark.parametrize("words, street", [
    ("12 Sample Road north of the school", "12 sample road"),
    ("12 Sample Road south Main Street entrance", "12 sample road"),
    ("12 Sample Road southbound side", "12 sample road"),
    ("12 Sample Road north side of the building", "12 sample road"),
    ("12 Sample Road. North side of the building", "12 sample road"),
    ("12 Sample Parkway north", "12 sample parkway"),
    ("12 Sample Road close to the school", "12 sample road"),
    ("12 Sample Hill close to the school", "12 sample hill")])
def test_words_after_the_street_are_not_its_name(words, street):
    assert page(words).location == street


@pytest.mark.parametrize("talk", [
    "his blood pressure is 120 over 80 ter", "be advised 200 sq feet of ceiling down", "engine 62 returning 10 4 sq",
    "I need 2 more units at the hwy", "a circuit breaker in the terminal", "the mewsroom is filled with smoke",
    "we have 2 lines on the roost"])
def test_ordinary_talk_is_no_address(talk):
    assert not parse(talk).location.startswith(("80 ", "200 ", "4 sq", "2 more"))
    assert addresses(talk) == []


def test_terr_is_the_same_street_as_terrace():
    assert same_place("12 Lincoln Terr", "12 LINCOLN TERRACE") and same_place("12 Lincoln Ter", "12 Lincoln Terr")
