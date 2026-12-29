"""The incoming-page button (#1229) on a phone: one notification with the ring's, a press warns even when its call is
already in (silently on a phone that has heard that call), and one person's presses sound critically only so often.
Over the real pre-alert and button code."""
from __future__ import annotations

import uuid

import pytest

from sizeup.incoming import IncomingPages
from sizeup.prealert import PreAlerts
from sizeup.push import service
from tests.test_push import Hub
from tests.test_roles import JORDAN, VAL, people
from tests.test_settings import post


class Pages:
    def __init__(self, tmp_path):
        self.hub = Hub(tmp_path)
        ids = people(self.hub.cad, admin=True)
        self.pa = PreAlerts(self.hub.cad, log=lambda m: None)
        self.hub.cad.prealert = self.pa
        self.button = self.pa.page = IncomingPages(self.pa)
        for name in ("Jordan", "Val"):
            post(self.hub.cad, "users", action="edit", id=ids[name], can_page=True)
        self.n = 0
        self.hub.phone()
        self.hub.clock.t += 5

    def press(self, email=JORDAN, another=False):
        key = str(uuid.uuid4())
        out = self.button.raise_page(email, key, 0.0, another)
        self.hub.clock.t += 1
        self.hub.tick()
        self.hub.tick()
        return key, out

    def ring(self):
        self.n += 1
        self.pa.ring({"id": f"m{self.n}", "topic": "example", "time": self.hub.clock(),
                      "title": "STATION PHONE RINGING", "message": "Incoming call on the station line."})
        self.hub.tick()
        self.hub.tick()

    def call(self):
        self.hub.cad.create({"type": "STRU", "address": "12 Example Ave", "emergency": True, "operator": "Casey"})

    def pages(self):
        """(title, body, level, sounds, phase) of each send of kind prealert."""
        return [(p["aps"]["alert"]["title"], p["aps"]["alert"]["body"], p["aps"]["interruption-level"],
                 "sound" in p["aps"], p["sizeup"]["phase"])
                for _, p, _ in self.hub.sns.sent if p["sizeup"]["kind"] == "prealert"]


@pytest.fixture
def pages(tmp_path):
    return Pages(tmp_path)


def test_a_press_and_the_ring_are_one_notification_with_one_sound(pages):
    pages.press()
    pages.ring()
    assert pages.pages() == [("Incoming call", "Incoming page", "critical", True, "new"),
                             ("Incoming call", "Station phone ringing and incoming page", "active", False, "changed")]
    assert len({p["sizeup"]["id"] for _, p, _ in pages.hub.sns.sent}) == 1


def test_a_cancelled_page_says_so_without_a_sound(pages):
    key, _ = pages.press()
    pages.button.cancel(JORDAN, key)
    pages.hub.tick(3)
    assert pages.pages()[-1] == ("Cancelled", "Incoming page", "passive", False, "ended")


def test_a_second_source_restarts_the_window(pages):
    pages.press()
    first = pages.hub.sns.sent[-1][1]["sizeup"]["expires_at"]
    pages.hub.clock.t += 60
    pages.ring()
    assert pages.hub.sns.sent[-1][1]["sizeup"]["expires_at"] >= first + 60


def test_a_press_matched_at_once_to_a_call_the_phone_has_not_heard_sounds(pages):
    pages.hub.policy = {"dispatch": {"on": False}}    # this phone is not told of calls
    pages.call()
    pages.press()
    assert pages.button.pa.state()["open"] == []
    assert pages.pages() == [("Incoming call", "Incoming page", "critical", True, "new")], pages.hub.sns.sent
    pages.hub.tick()
    assert len(pages.pages()) == 1


def test_a_press_matched_to_a_call_the_phone_heard_critically_is_silent(pages):
    pages.call()
    pages.hub.tick()
    pages.press()
    assert pages.pages() == [("The call is in", "Incoming page", "active", False, "changed")]
    pages.hub.tick()
    pages.hub.tick()
    assert len(pages.pages()) == 1


def test_a_ring_matched_at_once_is_as_before(pages):
    pages.call()
    pages.ring()
    assert pages.pages() == []


def test_one_persons_presses_sound_critically_once_in_a_while_and_every_one_still_arrives(pages):
    pages.press()
    for _ in range(3):
        pages.hub.clock.t += 20
        pages.press(another=True)
    assert [(level, sound) for _, _, level, sound, phase in pages.pages() if phase == "new"] == \
        [("critical", True), ("active", True), ("active", True), ("active", True)]
    pages.hub.clock.t += service.PRESS_AGAIN_S + 1
    pages.press(another=True)
    assert pages.pages()[-1][2] == "critical"


def test_another_persons_first_page_and_the_station_phone_are_never_held_back(pages):
    pages.press()
    pages.hub.clock.t += 10
    pages.press(VAL, another=True)
    assert pages.pages()[-1][2] == "critical"
    pages.hub.clock.t += 200
    pages.ring()
    assert pages.pages()[-1][2:4] == ("critical", True)


def test_a_press_said_to_be_another_call_sounds_even_when_matched_to_one_the_phone_heard(pages):
    pages.call()
    pages.hub.tick()
    pages.press(another=True)
    assert pages.button.pa.state()["open"] == []                       # matched to that call at once
    assert pages.pages() == [("Incoming call", "Incoming page", "critical", True, "new")], pages.hub.sns.sent


def test_a_press_from_before_another_call_was_recorded_reads_as_not_said(pages):
    pages.call()
    pages.hub.tick()
    pages.button.raise_page(JORDAN, str(uuid.uuid4()), 0.0, True)
    with pages.hub.cad.store.tx() as db:                               # a table as it was before the column
        db.execute("ALTER TABLE incoming_pages DROP COLUMN another_call")
    pages.hub.clock.t += 1
    pages.hub.tick()
    pages.hub.tick()
    assert pages.pages() == [("The call is in", "Incoming page", "active", False, "changed")], pages.hub.sns.sent
    IncomingPages(pages.pa)                                            # the next start adds it
    assert pages.hub.cad.store.one("SELECT another_call FROM incoming_pages") == {"another_call": 0}
    pages.hub.clock.t += 200
    pages.press(another=True)
    assert pages.hub.cad.store.q("SELECT another_call FROM incoming_pages ORDER BY prealert_id")[-1] == {"another_call": 1}


def test_the_type_is_in_the_alert_and_the_note_never(pages):
    key = str(uuid.uuid4())
    pages.button.raise_page(JORDAN, key, 0.0, False, "STRU", "Smoke at 12 Example Ave")
    pages.hub.clock.t += 1
    pages.hub.tick()
    pages.hub.tick()
    assert pages.pages() == [("Incoming call: Structure fire", "Incoming page", "critical", True, "new")]
    pages.button.describe(JORDAN, key, "STRU", "Other words")            # only the note: no phone is told
    pages.hub.tick()
    pages.hub.tick()
    assert len(pages.pages()) == 1
    assert "Example" not in str(pages.hub.sns.sent) and "Other words" not in str(pages.hub.sns.sent)


def test_a_type_given_later_updates_the_alert_without_a_sound(pages):
    key, _ = pages.press()
    pages.button.describe(JORDAN, key, "MVA", "")
    pages.hub.tick()
    pages.hub.tick()
    assert pages.pages()[1:] == [("Incoming call: MVA", "Incoming page", "active", False, "changed")]
    assert len({p["sizeup"]["id"] for _, p, _ in pages.hub.sns.sent}) == 1
    pages.ring()
    pages.button.cancel(JORDAN, key)
    pages.hub.tick()
    pages.hub.tick()
    assert [x[:2] for x in pages.pages()[2:]] == [("Incoming call: MVA", "Station phone ringing and incoming page"),
                                                  ("Possible call", "Station phone ringing")]


@pytest.mark.parametrize("how, title", [("matched", "The call is in"), ("dismissed", "Dismissed"),
                                        ("expired", "No call came"), ("cancelled", "Cancelled")])
def test_an_ended_page_keeps_the_type_in_its_body(pages, how, title):
    key = str(uuid.uuid4())
    pages.button.raise_page(JORDAN, key, 0.0, False, "MVA", "")
    pages.hub.tick()
    pages.hub.tick()
    [open_one] = pages.button.pa.state()["open"]
    if how == "matched":
        pages.call()
    elif how == "dismissed":
        pages.button.pa.dismiss(int(open_one["id"]), {})
    elif how == "expired":
        pages.hub.clock.t += pages.button.pa.expire_s + 1
        pages.button.pa.tick()
    else:
        pages.button.cancel(JORDAN, key)
    pages.hub.tick(3)
    pages.hub.tick(3)
    assert pages.pages()[-1] == (title, "MVA · Incoming page", "passive", False, "ended")


def test_a_type_on_a_page_matched_at_once_is_in_the_title(pages):
    pages.hub.policy = {"dispatch": {"on": False}}
    pages.call()
    pages.button.raise_page(JORDAN, str(uuid.uuid4()), 0.0, False, "MVA", "")
    pages.hub.tick()
    pages.hub.tick()
    assert pages.pages() == [("Incoming call: MVA", "Incoming page", "critical", True, "new")]
