"""The incoming-page button (#1229) on a phone: one notification with the ring's, a press warns even when its call is
already in (silently on a phone that has heard that call), and one person's presses sound critically only so often.
Over the real pre-alert and button code."""
from __future__ import annotations

import uuid

import pytest

from sizeup.incoming import IncomingPages
from sizeup.prealert import PreAlerts
from sizeup.push import service, sns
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


def test_a_press_and_the_ring_after_it_are_one_notification_with_one_sound(pages):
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


# -- the first press that joins a ring sounds once more (the admin's decision) --------------------------------------

def sounds(pages, endpoint=None):
    """(seconds after the first send, title, level) of each send with a sound, of every kind."""
    sent = [(e, p) for e, p, _ in pages.hub.sns.sent if endpoint is None or endpoint in e]
    t0 = sent[0][1]["sizeup"]["sent_at"] if sent else 0
    return [(round(p["sizeup"]["sent_at"] - t0), p["aps"]["alert"]["title"], p["aps"]["interruption-level"])
            for _, p in sent if "sound" in p["aps"]]


def tick(pages, n=2):
    for _ in range(n):
        pages.hub.tick()


def loud(pages):
    return [(title, level) for _, title, level in sounds(pages)]


RING, JOINED = ("Possible call", "critical"), ("Incoming call", "critical")


def test_ring_press_95_s_later_and_the_call_18_s_after_that(pages):
    pages.ring()
    pages.hub.clock.t += 92
    pages.press()                                   # (1 s before the watcher's look)
    pages.hub.clock.t += 16
    pages.call()
    tick(pages, 4)
    assert [(t, title) for t, title, _ in sounds(pages)][:2] == [(0, "Possible call"), (95, "Incoming call")]
    [ring, press, call] = sounds(pages)
    assert ring[2] == press[2] == "critical" and call[0] == 113 and not call[1].startswith(("Possible", "Incoming"))
    assert pages.pages()[-1] == ("The call is in", "Station phone ringing and incoming page", "passive", False, "ended")
    assert len({p["sizeup"]["id"] for _, p, _ in pages.hub.sns.sent if p["sizeup"]["kind"] == "prealert"}) == 1


def test_a_press_seconds_after_the_ring_sounds_at_once(pages):
    pages.ring()
    pages.button.raise_page(JORDAN, str(uuid.uuid4()), 0.0, False)
    pages.hub.tick(0.1)
    assert loud(pages) == [RING, JOINED]


def test_the_presss_sound_is_at_each_persons_own_level_and_none_for_off(pages):
    for who, device, choice in (("lee@example.org", "d2", "ordinary"), ("sam@example.org", "d3", "off")):
        pages.hub.people[who] = {"active": True, "may": "viewer"}
        pages.hub.phone(device, who)
        pages.hub.svc.set_choices(who, {k: choice if k == "prealert" else "ordinary" for k in service.KINDS})
    pages.hub.clock.t += 5
    pages.ring()
    pages.press()
    levels = {}
    for endpoint, p, _ in pages.hub.sns.sent:
        if "sound" in p["aps"]:
            levels.setdefault(endpoint[-4:], []).append(p["aps"]["interruption-level"])
    assert levels == {"abd1": ["critical", "critical"], "abd2": ["active", "active"]}       # (none to d3)


def test_only_the_first_press_sounds_again(pages):
    pages.ring()
    key, _ = pages.press()
    assert loud(pages) == [RING, JOINED]
    pages.button.describe(JORDAN, key, "MVA", "")
    tick(pages)
    pages.hub.clock.t += 5
    pages.button.describe(JORDAN, key, "STRU", "")
    tick(pages)
    pages.press(VAL)                                                # already raised
    pages.button.cancel(JORDAN, key)
    tick(pages, 5)
    assert pages.pages()[-1][0] == "Possible call"
    pages.press(VAL)                                                # joins again, after the withdrawal
    tick(pages, 5)
    assert pages.pages()[-1][0] == "Incoming call"
    assert loud(pages) == [RING, JOINED]


def test_press_first_then_the_ring_adds_no_sound_even_after_a_withdrawal(pages):
    key, _ = pages.press()
    pages.ring()
    pages.button.cancel(JORDAN, key)
    tick(pages, 5)
    pages.press(VAL)
    tick(pages, 5)
    assert loud(pages) == [("Incoming call", "critical")]


@pytest.mark.parametrize("how", ["matched", "dismissed", "expired", "withdrawn"])
def test_a_sound_not_yet_sent_is_not_made_once_that_is_past(pages, how):
    pages.ring()
    pages.hub.sns.fail = [sns.SnsError("made up", "Throttling", 400)] * 9   # refused: certainly not sent
    key, _ = pages.press()
    assert loud(pages) == [RING]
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
    pages.hub.sns.fail = []
    for _ in range(6):
        pages.hub.tick(20)
    assert [s for s in sounds(pages) if s[1] in ("Possible call", "Incoming call")] == sounds(pages)[:1]


def test_a_press_after_the_call_is_in_sounds_nothing_more(pages):
    pages.ring()
    pages.call()
    tick(pages)
    before = loud(pages)
    pages.press()
    tick(pages, 5)
    assert loud(pages) == before


@pytest.mark.parametrize("why", ["registered since", "the ring's send failed"])
def test_a_phone_that_never_got_the_ring_gets_one_sound(pages, why):
    if why == "registered since":
        pages.ring()
        pages.hub.sns.sent.clear()
        pages.hub.phone("d2", "lee@example.org")
        pages.hub.clock.t += 5
        endpoint = "abd2"
    else:
        pages.hub.sns.fail = [sns.SnsError("made up", "Throttling", 400)] * 9
        pages.ring()
        endpoint = "abd1"
        assert not pages.hub.sns.sent
        pages.hub.sns.fail = []
    pages.press()
    for _ in range(6):
        pages.hub.tick(20)
    mine = [p for e, p, _ in pages.hub.sns.sent if e.endswith(endpoint) and "sound" in p["aps"]]
    assert len(mine) == 1, pages.hub.sns.sent


def test_a_restart_between_the_ring_and_the_press_or_after_it(pages):
    pages.ring()
    pages.hub.svc = pages.hub.make()
    pages.press()
    pages.hub.svc = pages.hub.make()
    tick(pages, 5)
    assert loud(pages) == [RING, JOINED]


def test_a_press_the_push_service_first_sees_with_its_ring_is_one_sound(pages):
    pages.pa.ring({"id": "m", "topic": "example", "time": pages.hub.clock(), "title": "STATION PHONE RINGING",
                   "message": "Incoming call on the station line."})
    pages.button.raise_page(JORDAN, str(uuid.uuid4()), 0.0, False)
    tick(pages, 5)
    assert loud(pages) == [JOINED]


@pytest.mark.parametrize("error, again", [(("Network", 0), False), (("InternalError", 500), False),
                                          (("Throttling", 400), True)])
def test_a_retry_never_makes_a_second_sound_for_one_press(pages, error, again):
    pages.ring()
    code, status = error
    arrived = []
    publish = pages.hub.sns.publish

    def fail_once(endpoint, message, attributes=None):
        pages.hub.sns.publish = publish
        if not again:                                        # no answer: it may have arrived, and here it did
            publish(endpoint, message, attributes)
        arrived.append(1)
        raise sns.SnsError("made up", code, status)

    pages.hub.sns.publish = fail_once
    pages.press()
    for _ in range(6):
        pages.hub.tick(20)
    assert arrived and loud(pages) == [RING, JOINED], pages.hub.sns.sent
    assert pages.pages()[-1][0] == "Incoming call"


def test_the_presss_sound_keeps_the_limit_between_one_persons_critical_sounds(pages):
    key, _ = pages.press()
    pages.button.cancel(JORDAN, key)
    pages.hub.clock.t += 10
    pages.ring()                                             # (joins nothing: that page was cancelled)
    pages.hub.clock.t += 10
    pages.press()
    assert [level for _, _, level in sounds(pages)] == ["critical", "critical", "active"]
    pages.hub.clock.t += service.PRESS_AGAIN_S + 1
    pages.press(another=True)
    assert sounds(pages)[-1][2] == "critical"


def test_a_page_of_another_call_right_after_the_presss_sound_is_limited(pages):
    pages.ring()
    pages.press()
    pages.hub.clock.t += 20
    pages.press(another=True)
    assert [level for _, _, level in sounds(pages)] == ["critical", "critical", "active"]


@pytest.mark.parametrize("how", ["matched", "dismissed"])
def test_a_press_sound_is_not_made_when_the_end_comes_between_the_look_and_the_send(pages, how):
    pages.ring()
    pages.hub.sns.fail = [sns.SnsError("made up", "Throttling", 400)] * 9
    pages.press()
    pages.hub.sns.fail = []
    [open_one] = pages.button.pa.state()["open"]
    if how == "matched":
        pages.call()
    else:
        pages.button.pa.dismiss(int(open_one["id"]), {})
    pages.hub.clock.t += 60
    pages.hub.svc._pick()                                  # the queued send goes, with no new look by the watcher
    assert loud(pages) == [RING], pages.hub.sns.sent


def test_a_refused_press_withdrawn_and_pressed_again_is_heard_once(pages):
    pages.ring()
    pages.hub.sns.fail = [sns.SnsError("made up", "Throttling", 400)] * 9
    key, _ = pages.press()
    pages.button.cancel(JORDAN, key)
    tick(pages)
    pages.hub.sns.fail = []
    pages.press()
    for _ in range(6):
        pages.hub.tick(20)
    pages.button.cancel(JORDAN, pages.press()[0])
    tick(pages, 5)
    assert loud(pages) == [RING, JOINED], pages.hub.sns.sent
