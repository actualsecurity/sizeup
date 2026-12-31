"""A page that is only a test, the whole way through a real hub (#1682, sizeup/cad/testnotice.py): page event and words
in, a quiet notice out. Invented words and streets."""
from __future__ import annotations

import time

import pytest

from sizeup.cad.testnotice import NOTICE_S
from tests.test_channels import fake_aws  # noqa: F401 - a fixture
from tests.test_page_second_reading import hubs  # noqa: F401 - a real hub
from tests.test_push import Hub as Phone
from tests.test_push import titles

TEST = "60 control to Port Chester on a test, test only, eighteen twelve."
REAL = "60 control to Port Chester, commercial alarm, 412 Sample Road."
WRONG = "60 control to Port Chester, 412 Sample Road."          # better words: an address


class Later:
    """The phone's clock: now, plus what its ticks moved on."""
    t = 0.0

    def __call__(self) -> float:
        return time.time() + self.t


@pytest.fixture
def hub(hubs, tmp_path):
    h = hubs("unused")                                  # the other engine hears nothing in any page
    h.phone = Phone(tmp_path / "push", cad=h.app.cad, clock=Later())
    h.phone.phone()
    return h


def say(h, words, pid="pg1"):
    h.page(pid)
    h.whisper(words)


def reread(h, words, pid="pg1"):
    h.app._retext(pid, words, "done", None, "better")


def notices(h):
    return h.app.cad.tests.shown()


def pushed(h):
    h.phone.tick()
    return titles(h.phone)


@pytest.mark.parametrize("mode", ["pcfd", "60control"])
def test_a_test_page_is_a_notice_and_nothing_else(hub, mode):
    hub.app.cad.auto.set_mode(mode)
    say(hub, TEST)
    assert hub.cards() == [] and not hub.app.store.incidents
    assert [(n["dept"], n["page"], n["text"]) for n in notices(hub)] == [("Port Chester Fire", "pg1", TEST)]
    assert hub.app.cad.sources.incoming() == [] and pushed(hub) == []
    assert hub.app.cad.sources_state()["tests"] == notices(hub)
    assert hub.row()["text"] == TEST                                        # in Radio and search as any page


def test_twice_is_one_notice_and_it_goes_after_30_minutes(hub):
    say(hub, TEST)
    say(hub, TEST, "pg2")
    assert len(notices(hub)) == 1 and notices(hub)[0]["page"] == "pg2"
    assert hub.app.cad.tests.shown(notices(hub)[0]["until"] + 1) == []
    assert notices(hub)[0]["until"] - notices(hub)[0]["at"] == NOTICE_S


def test_a_real_page_right_after_makes_its_card_and_alerts(hub):
    say(hub, TEST)
    say(hub, REAL, "pg2")
    [card] = hub.cards()
    assert "412 Sample" in card["address"] and pushed(hub)
    assert [i.pages for i in hub.app.store.incidents] == [["pg2"]]


def test_a_test_after_a_real_page_never_joins_it(hub):
    say(hub, REAL)
    say(hub, TEST, "pg2")
    assert len(hub.cards()) == 1 and [i.pages for i in hub.app.store.incidents] == [["pg1"]]
    assert len(notices(hub)) == 1


def test_another_garble_of_it_never_joins_the_open_call(hub):
    say(hub, REAL)
    say(hub, TEST, "pg2")
    reread(hub, "unused.", "pg2")                     # the other engine's reading, nothing in it
    hub.app._page_incident(hub.the_page("pg2"), ["Port Chester FD"], hub.app._dispatch("unused."))
    assert [i.pages for i in hub.app.store.incidents] == [["pg1"]] and len(hub.cards()) == 1
    assert [n["text"] for n in notices(hub)] == [TEST]
    assert not hub.app.cad.store.q("SELECT 1 FROM radio_links WHERE traffic_id = 'pg2'")


def test_better_words_make_the_card(hub):
    say(hub, TEST)
    reread(hub, WRONG)
    [card] = hub.cards()
    assert "412 Sample" in card["address"] and notices(hub) == [] and pushed(hub)


def test_better_words_that_say_only_a_test_take_the_card_back(hub):
    say(hub, WRONG)
    assert len(hub.cards()) == 1
    reread(hub, TEST)
    assert hub.cards() == [] and len(notices(hub)) == 1
    assert all(i.status == "closed" for i in hub.app.store.incidents)
    reread(hub, WRONG)                                                      # and back again
    assert len(hub.cards()) == 1 and notices(hub) == []


def test_taking_back_a_card_that_alerted_tells_phones_as_a_dismissal_does_with_no_second_alert(hub):
    say(hub, WRONG)
    [card] = hub.cards()
    hub.phone.tick()
    [first] = [p for _, p, _ in hub.phone.sns.sent]
    assert first["aps"]["interruption-level"] == "critical"
    hub.phone.sns.sent.clear()
    reread(hub, TEST)
    for _ in range(3):
        hub.phone.tick(30)
    [closing] = [p for _, p, _ in hub.phone.sns.sent]
    assert closing["aps"]["alert"]["title"] == "Cancelled"
    assert "sound" not in closing["aps"] and closing["aps"]["interruption-level"] != "critical", closing["aps"]
    assert hub.app.cad.store.incident(card["id"])["status"] == "dismissed"


def test_a_card_a_person_touched_stays(hub):
    say(hub, REAL)                                      # (accepting takes a type)
    [card] = hub.cards()
    hub.app.cad.store.accept(card["id"])
    reread(hub, TEST)
    assert [c["id"] for c in hub.cards()] == [card["id"]] and notices(hub) == []


def test_kept_over_a_restart(hub):
    say(hub, TEST)
    hub.restart()
    assert len(notices(hub)) == 1 and hub.app.cad.tests.has("pg1") and hub.cards() == []
    reread(hub, WRONG)
    assert len(hub.cards()) == 1 and notices(hub) == []


def test_the_switch_off_makes_a_card_as_before(hub):
    hub.app.cad.settings.post("dispatch", {"action": "set", "key": "test_pages", "value": False})
    say(hub, TEST)
    assert len(hub.cards()) == 1 and notices(hub) == []
