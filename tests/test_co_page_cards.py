"""A CO page never recommends fewer rigs than a "CO alarm" page's own card: a type it gives (with or without
symptoms) that has no run card of its own is read by the ALARM card for what the page says of the place."""

import pytest

from sizeup.cad import runcards
from sizeup.push.sources import _type_of
from tests.test_incident_sources import Rig
from tests.test_street_only import feed_event, open_incidents

PAGE = "Port Chester Fire Department, respond to {}. 21 Samplewood Street."
# (the words for the place, the ALARM subtype a "CO alarm" page had for them)
PLACES = [("a residential CO alarm", "CO-RESD"), ("a commercial CO alarm", "CO-COMM"), ("a CO alarm", "")]
SYMPTOMS = [(" with symptoms", "CO-YES"), (" negative symptoms", "CO-NO"), ("", "")]


def rigs(rec: dict) -> list[str]:
    return [u["name"] for u in rec["units"]]


def admins_alarm_card(rig) -> None:
    runcards.save(rig.cad.store, "ALARM", [{"kind": "engine", "count": 2}, {"kind": "ladder|tower", "count": 1},
                                             {"all": "Port Chester FD"}], "", "")


def paged(rig, words: str) -> dict:
    rig.page("p1", PAGE.format(words))
    (inc,) = open_incidents(rig)
    return rig.cad.store.incident(inc["id"])


@pytest.mark.parametrize("own_alarm_card", [False, True])
@pytest.mark.parametrize("symptoms, co", SYMPTOMS)
@pytest.mark.parametrize("words, premises", PLACES)
def test_a_co_pages_rigs_are_those_of_a_co_alarm(tmp_path, words, premises, symptoms, co, own_alarm_card):
    rig = Rig(tmp_path)
    if own_alarm_card:
        admins_alarm_card(rig)
    inc = paged(rig, words + symptoms)
    assert (inc["type"], inc["subtype"]) == (("INVEST", co) if co else ("ALARM", premises))
    got = rig.cad.recommend(inc["id"], {})
    want = runcards.recommend(rig.cad.store, "ALARM", premises, inc["id"])
    assert (got["card"], rigs(got), got["full"]) == (want["card"], rigs(want), want["full"])
    # the console's upgrade box names the event's own type: the same answer
    assert rigs(rig.cad.recommend(inc["id"], {"type": inc["type"], "subtype": inc["subtype"]})) == rigs(want)
    # an emergency as a "CO alarm" was, and the phone's alert says what it is
    assert inc["emergency"] and rig.cad.lists.is_emergency(inc["type"], inc["subtype"]) \
        == rig.cad.lists.is_emergency("ALARM", premises)
    assert "CO" in _type_of(rig.cad, inc) or not (co or premises)


def test_the_admins_own_card_for_the_type_is_the_one_used(tmp_path):
    rig = Rig(tmp_path)
    admins_alarm_card(rig)
    runcards.save(rig.cad.store, "INVEST/CO-YES", [{"kind": "engine", "count": 1}], "", "")
    inc = paged(rig, "a commercial CO alarm with symptoms")
    assert rig.cad.recommend(inc["id"], {})["card"] == "INVEST/CO-YES"


def test_a_feeds_own_co_type_keeps_its_card(tmp_path):
    rig = Rig(tmp_path)
    admins_alarm_card(rig)
    a = feed_event(rig, "A1", "21 SAMPLEWOOD ST PORT_CHESTER", ("E60",), typ="INVEST/CO-NO")
    rig.at(6)
    rig.page("p1", PAGE.format("a CO alarm negative symptoms"))
    assert rig.cad.recommend(a, {})["card"] == "INVEST"


@pytest.mark.parametrize("words, premises", PLACES)
def test_a_feeds_bare_alarm_gets_the_pages_place_as_before(tmp_path, words, premises):
    rig = Rig(tmp_path)
    a = feed_event(rig, "A1", "21 SAMPLEWOOD ST PORT_CHESTER", ("E60",), typ="ALARM")
    rig.at(6)
    rig.page("p1", PAGE.format(words + " negative symptoms"))
    inc = rig.cad.store.incident(a)
    assert len(open_incidents(rig)) == 1 and (inc["type"], inc["subtype"]) == ("ALARM", premises)


@pytest.mark.parametrize("words, premises", PLACES)
def test_a_bare_alarm_arriving_after_the_page_keeps_its_place(tmp_path, words, premises):
    rig = Rig(tmp_path)
    rig.page("p1", PAGE.format(words + " negative symptoms"))
    rig.at(6)
    a = feed_event(rig, "A1", "21 SAMPLEWOOD ST PORT_CHESTER", ("E60",), typ="ALARM")
    (inc,) = open_incidents(rig)
    inc = rig.cad.store.incident(inc["id"])
    assert (inc["type"], inc["subtype"]) == ("ALARM", premises)
