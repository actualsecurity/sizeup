"""The review of the test-page rule (#1682): real pages that stayed a notice. Invented words and places."""
from __future__ import annotations

import pytest

from sizeup.cad.testpage import is_test
from sizeup.dispatch import parse
from tests.test_channels import fake_aws  # noqa: F401 - a fixture
from tests.test_page_second_reading import hubs  # noqa: F401 - a real hub
from tests.test_testpage import REAL, TEST, Later, Phone, notices, pushed, reread, say

LATER = ["60 control to Port Chester, person drowning.", "Port Chester, people stranded on the Sample River.",
         "unused."]


def check(text, **kw):
    d = parse(text)
    return is_test(text, type_=d.incident_type, address=d.location, cross=d.cross_street, units=d.units, **kw)


@pytest.mark.parametrize("text", [
    "porch collapse, test only", "electrocution, test only", "anaphylaxis, 412 test only", "drowning, test only",
    "Port Chester, stranded, test only", "test only, trapped", "test only, wires down", "test only, lockout",
    "test only, mayday", "test only, tree", "test only, hazmat", "Port Chester test test only, mumble mumble mumble"])
def test_trouble_beside_the_test_is_a_page(text):
    assert not check(text)


def test_the_departments_on_the_tones_are_no_leftover():
    both = "60 control to Port Chester and Harrison on a test, test only, 1812"
    assert not check(both)                                             # a town nobody toned: a page
    assert check(both, who=("Port Chester FD", "Harrison FD"))
    assert not check("Harrison, structure fire, test only", who=("Harrison FD",))


def hub_of(hubs, tmp_path, second):
    h = hubs(second)
    h.phone = Phone(tmp_path / "push", cad=h.app.cad, clock=Later())
    h.phone.phone()
    return h


@pytest.fixture
def hub(hubs, tmp_path):
    return hub_of(hubs, tmp_path, "")                                  # the other engine hears nothing


@pytest.mark.parametrize("later", LATER)
def test_any_later_words_that_are_no_test_make_its_own_card_and_alert(hub, later):
    say(hub, REAL)
    pushed(hub)
    hub.phone.sns.sent.clear()
    say(hub, TEST, "pg2")
    reread(hub, later, "pg2")
    assert [i.pages for i in hub.app.store.incidents] == [["pg1"], ["pg2"]]     # never joined to the open call
    assert len(hub.cards()) == 2 and notices(hub) == [] and pushed(hub)


def test_empty_words_are_no_reading(hub):
    say(hub, TEST)
    reread(hub, "")
    assert hub.cards() == [] and len(notices(hub)) == 1


@pytest.mark.parametrize("later", LATER[:2])
def test_the_other_engine_hearing_something_else_makes_the_card(hubs, tmp_path, later):
    h = hub_of(hubs, tmp_path, later)
    say(h, TEST)
    assert h.settled()
    assert len(h.cards()) == 1 and notices(h) == [] and pushed(h)
    assert [i.pages for i in h.app.store.incidents] == [["pg1"]]


def test_the_other_engine_saying_the_test_too_keeps_the_notice(hubs, tmp_path):
    h = hub_of(hubs, tmp_path, TEST)
    say(h, TEST)
    assert h.settled()
    assert h.cards() == [] and len(notices(h)) == 1


def test_the_other_engine_s_text_already_there(hub):
    hub.page("pg1")
    hub.the_page().alt_text = LATER[0]
    hub.whisper(TEST)
    assert len(hub.cards()) == 1 and notices(hub) == []


def test_a_persons_correction_that_is_no_test_makes_the_card(hub):
    say(hub, TEST)
    hub.app.cad.stt_fix.save("pg1", {"corrected": "Port Chester, person drowning.", "operator": "Jordan Sample"})
    assert len(hub.cards()) == 1 and notices(hub) == [] and pushed(hub)


def test_two_departments_on_one_tone_out_are_one_notice(hub):
    both = "60 control to Port Chester and Harrison on a test, test only, eighteen twelve."
    hub.page("pg1", names=("Port Chester FD", "Harrison FD"))
    hub.whisper(both)
    hub.page("pg2", names=("Harrison FD", "Port Chester FD"))
    hub.whisper(both)
    assert hub.cards() == [] and [n["dept"] for n in notices(hub)] == ["Harrison Fire, Port Chester Fire"]
    hub.page("pg3", names=("Port Chester FD", "Harrison FD"))
    hub.whisper("Port Chester and Harrison, commercial alarm, 412 Sample Road.")
    assert len(hub.cards()) == 1


def test_a_card_stays_when_the_other_engine_read_more_than_a_test(hubs, tmp_path):
    h = hub_of(hubs, tmp_path, TEST)
    say(h, REAL)
    assert h.settled()
    h.app._retext("pg1", TEST, "done", None, "aws-transcribe", alt={"text": REAL, "model": "ggml-small.en.bin"})
    assert len(h.cards()) == 1 and notices(h) == []
