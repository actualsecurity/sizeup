"""Is a page only a test (sizeup/cad/testpage.py, #1682). Invented words in the shapes heard on the air."""
import pytest

from sizeup.cad.testpage import better, is_test
from sizeup.dispatch import parse

TESTS = [
    "60 control to Port Chester on a test, test only, ten forty one",
    "6 to control on a test. Test only. One two three four five",
    "60 on the test, only 1409",
    "Port-Chester test test only 1234554321",
    "Six control, four shots, only test, test only, eighteen twelve",
    "60 control to Port Chester Fire Department on a test, test only, 1812 hours",
    "Rye Brook test only",
    "60 control, poor jester, test, test only, 1409",       # two words lost, the test said twice
    "60 control to Port Chester on the test. Test only. Portsch ester test. Test only. It's 1041.",
    "They control port test on a test test only. 671-1458.",
]

REAL = [
    "test the alarm at 12 Sample Street",
    "smoke from a test kitchen",
    "fire alarm test, now an active alarm",
    "a patient after a covid test",
    "testicle pain",
    "disregard the test, structure fire",
    "test only, this is not a test",
    "test test, disregard",
    "on a test, test only, respond to 12 Sample Street",
    "Port Chester on a test, Engine 60",
    "Port Chester, test only, 12 Sample",
    "Port Chester, test only, Sample Avenue",
    "Port Chester, test only, at Sample's",
    "Port Chester, test only, the diner",
    "test only, man down",
    "test only, shots fired",
    "test only, help",
    "test only, water in the basement",
    "test only, Yonkers",
    "test only, mumble mumble mumble mumble",                # too many words left over
    "poor jester on a test",                                  # said once: nothing may be left over
    "60 control to Port Chester, ten forty one",              # no test said
    "Port Chester, the test",
    "airport drill, test only",
    "",
]


def check(text):
    d = parse(text)
    return is_test(text, type_=d.incident_type, address=d.location, cross=d.cross_street, units=d.units)


@pytest.mark.parametrize("text", TESTS)
def test_a_test_page(text):
    assert check(text)


@pytest.mark.parametrize("text", REAL)
def test_a_real_page(text):
    assert not check(text)


def test_a_location_of_test_words_and_numbers_is_no_address():
    assert is_test("Port Chester test only", address="port test on a test 671-1458")
    assert not is_test("Port Chester test only", address="671 port street")
    assert not is_test("Port Chester test only", address="671 sample")
    assert not is_test("Port Chester on a test, its Sample")         # "its" is filler only before a time


@pytest.mark.parametrize("text, card", [
    ("unused.", False), ("on a tess, tess only", False), ("Port Chester, 412 Sample Road", True),
    ("commercial alarm", True), ("man trapped", True), ("Engine 60", True), ("at the Sample School", True)])
def test_what_read_later_makes_a_noted_test_a_card(text, card):
    d = parse(text)
    assert better(text, type_=d.incident_type, address=d.location, cross=d.cross_street, units=d.units) is card


@pytest.mark.parametrize("named", [{"type_": "Structure fire"}, {"address": "12 Sample Street"},
                                   {"place": "Sample School"}, {"cross": "Sample Road"}, {"units": ["Engine 60"]}])
def test_anything_named_is_a_card(named):
    assert is_test("Port Chester test only")
    assert not is_test("Port Chester test only", **named)
