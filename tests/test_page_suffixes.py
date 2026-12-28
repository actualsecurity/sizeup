"""The street endings a page's address is read by (#1540). Street names from the public gazetteer or made up; invented
house numbers."""

from __future__ import annotations

import pytest

from sizeup import dispatch
from sizeup.cad import sources as src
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


@pytest.mark.parametrize("a, b, same", [
    ("12 Sample Dr North", "12 SAMPLE DR N", True), ("12 Sample Dr North", "12 N SAMPLE DR", True),
    ("12 North Sample Drive", "12 SAMPLE DR N", True), ("12 Sample Dr North", "12 SAMPLE DR", True),
    ("12 Sample Dr", "12 SAMPLE DR N", True),
    ("12 Sample Dr North", "12 SAMPLE DR S", False), ("12 North Sample Dr", "12 SAMPLE DR S", False),
    ("12 Sample Dr South", "12 N SAMPLE DR", False), ("12 N Sample Dr W", "12 W SAMPLE DR N", False),
    ("12 Route 9 North", "12 ROUTE 9 S", False),
    ("12 Sample Parkway North", "12 SAMPLE PKWY", False), ("12 Sample Highway North", "12 N SAMPLE HWY", False),
    ("12 Sample Dr North", "14 SAMPLE DR N", False), ("12 Sample Dr North", "12 SAMPLE RD N", False)])
def test_a_direction_at_either_end(a, b, same):
    assert src.same_place(a, b) is same and src.same_place(b, a) is same


@pytest.mark.parametrize("a, b", [("1212 Sample Dr North", "12 N SAMPLE DR"),
                                  ("1212 North Sample Dr", "12 SAMPLE DR")])
def test_a_doubled_number_with_a_direction_at_the_other_end(a, b):
    assert src.same_place_halved(a, b, True, False)


@pytest.mark.parametrize("listed, a, b, two", [
    (("Sample Dr N",), "12 North Sample Drive", "12 SAMPLE DR N", False),       # one street, written both ways
    (("Sample Dr N",), "12 Sample Drive", "12 SAMPLE DR N", False),
    (("Sample Dr", "Sample Dr N"), "12 Sample Drive", "12 Sample Drive North", True),
    (("Sample Dr", "Sample Dr N"), "12 North Sample Drive", "12 SAMPLE DR", True),
    (("N Sample Dr", "Sample Dr N"), "12 North Sample Drive", "12 SAMPLE DR N", True),
    (("Sample Dr N", "Sample Dr S"), "12 North Sample Drive", "12 South Sample Drive", True)])
def test_two_streets_with_a_direction_at_either_end(monkeypatch, listed, a, b, two):
    monkeypatch.setattr(src, "STREETS", src.STREETS)
    monkeypatch.setattr(src, "TWINS", src.TWINS)
    src.set_streets({"Port Chester": list(listed)})
    assert src.two_streets(a, b) is two and src.two_streets(b, a) is two


@pytest.mark.parametrize("listed, same", [(("Sample Dr N",), True), (("Sample Dr", "Sample Dr N"), True),
                                          (("N Sample Dr", "Sample Dr N"), False)])
def test_one_direction_at_two_ends_the_map_has_both(monkeypatch, listed, same):
    monkeypatch.setattr(src, "STREETS", src.STREETS)
    monkeypatch.setattr(src, "TWINS", src.TWINS)
    src.set_streets({"Port Chester": list(listed)})
    assert src.same_place("12 North Sample Drive", "12 SAMPLE DR N") is same


@pytest.mark.parametrize("words", ["2 patients Broadway", "1 patient Sleepy Hollow", "17:30 hours Broadway",
                                   "2 males Broadway", "3 cars Broadway", "2 engines Crossway"])
def test_a_counted_noun_is_no_part_of_a_name_with_no_type(words):
    assert addresses(f"Rye Brook Fire Department, respond to a fire alarm, {words}.") == []


@pytest.mark.parametrize("words, first", [
    ("3 cars Broadway and then 40 Sample Road", "40 sample road"),
    ("40 Broadway and then 12 Sample Road", "12 sample road"),
    ("12 Broadway Terrace", "12 broadway terrace"), ("12 Broadway Circle", "12 broadway circle"),
    ("40 Broadway", "40 broadway")])
def test_a_typed_address_comes_before_a_name_with_no_type(words, first):
    text = f"Rye Brook Fire Department, respond to a fire alarm, {words}."
    assert addresses(text)[0] == first and parse(text).location == first



@pytest.fixture
def town_streets(monkeypatch):
    """The lists the gazetteer gives (names from it): with the direction, without it, both."""
    monkeypatch.setattr(dispatch, "_town_streets", {})
    dispatch.set_town_streets({"Port Chester": ["Bowman Ave", "King St", "Greyrock Rd N", "Sample St N"],
                               "Rye Brook": ["Wyman St", "Wyman St N", "Bowman Ave", "Sample St N"],
                               "Rye": ["Ridge St"]})


@pytest.mark.parametrize("tail", ["in Rye Brook", "and a smell of smoke", "at the dead end", "reporting smoke",
                                  "for a fire alarm", "Rye Brook"])
def test_a_direction_stays_when_ordinary_words_follow(town_streets, tail):
    text = f"Port Chester Fire Department, respond to 12 Sample Street North {tail}."
    assert parse(text).location == "12 sample street north"


@pytest.mark.parametrize("said, street", [
    ("12 Wyman Street North in Rye Brook", "12 wyman street north"),       # listed with it (and without)
    ("12 Greyrock Road North reporting smoke", "12 greyrock road north"),  # ... with it only
    ("12 Bowman Avenue North reporting smoke", "12 bowman avenue"),        # only without it: as before
    ("12 King Street South and a smell of smoke", "12 king street"),
    ("12 Ridge Street East reporting smoke in Rye", "12 ridge street")])
def test_the_towns_list_decides_when_both_readings_are_possible(town_streets, said, street):
    assert page(said).location == street


@pytest.mark.parametrize("tail", ["north end", "north bound", "north side of the building", "north of the school",
                                  "north wing", "south Main Street entrance", "North White Plains", "West Harrison"])
def test_a_part_a_street_or_a_town_after_is_no_part_of_the_name(town_streets, tail):
    assert page(f"12 Sample Street {tail}").location == "12 sample street"


@pytest.mark.parametrize("words", ["2 patients in cir", "1 male trapped in the mews", "4 females in the cir"])
def test_people_in_a_place_are_no_address(words):
    assert addresses(f"Rye Brook Fire Department, {words}.") == []
    assert not parse(words).location[:1].isdigit()


def test_a_street_after_people_is_read_as_before():
    assert addresses("2 patients in 40 Sample Road") == ["40 sample road"]
    assert addresses("2 females stuck inside Sample Terrace") == ["2 females stuck inside sample terrace"]


@pytest.mark.parametrize("said, street", [
    ("12 Bowmans Avenue North in Port Chester", "12 bowmans avenue"),     # misheard: no list has it
    ("12 Model Street East reporting smoke", "12 model street")])
def test_a_street_the_list_has_not_keeps_no_direction(town_streets, said, street):
    assert page(said).location == street


@pytest.mark.parametrize("tail", ["north basement", "north stairwell", "north stairs", "north garage", "north rear",
                                  "north front"])
def test_more_parts_of_a_place_are_no_part_of_the_name(town_streets, tail):
    assert page(f"12 Sample Street {tail}").location == "12 sample street"


def test_with_no_list_the_direction_is_read_as_before(monkeypatch):
    monkeypatch.setattr(dispatch, "_town_streets", {})
    assert page("12 Sample Street North reporting smoke").location == "12 sample street"
