"""What the incoming-page button says became of its messages (`delivery`, docs/mobile-api.md section 4.1): the answer
push gives over its own outbox, and the hub's wiring of it (sizeup/app.py make_server). Invented people."""
from __future__ import annotations

import threading
import time
import uuid

import pytest

from sizeup.push import service, sns
from tests.test_api_v1_auth import CASEY
from tests.test_api_v1_push_signin import Hub as RealHub
from tests.test_cloud import hub_cfg
from tests.test_push_pages import JORDAN, Pages
from tests.test_settings import post

NONE = {"state": "none", "phones": None}


def queued(n):
    return {"state": "queued", "phones": n}


def sent(n):
    return {"state": "handed_off", "phones": n}


class Button(Pages):
    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        self.button.delivery = self.hub.svc.delivery

    def tap(self, age=0.0):
        """A press, with no look by the watcher yet -> (its page's delivery)."""
        return self.button.raise_page(JORDAN, str(uuid.uuid4()), age)["page"]["delivery"]

    def now(self):
        [item] = self.button.listing(JORDAN)["items"]
        return item["delivery"]

    def second_phone(self):
        self.hub.phone("d2", "lee@example.org")
        self.hub.clock.t += 5


@pytest.fixture
def button(tmp_path):
    return Button(tmp_path)


def refused(code="EndpointDisabled"):
    return sns.SnsError("made up", code, 400)


def test_a_press_is_queued_until_the_push_service_takes_it(button):
    assert button.tap() == queued(1)
    button.hub.tick()
    assert button.now() == sent(1) and len(button.hub.sns.sent) == 1


def test_two_phones_are_counted(button):
    button.second_phone()
    assert button.tap() == queued(2)
    button.hub.tick()
    assert button.now() == sent(2)


def test_push_off_says_not_sent_at_once(button):
    button.hub.svc.active = lambda: False
    assert button.tap() == NONE


def test_no_phone_says_not_sent_at_once(button):
    button.hub.svc.unregister("d1")
    assert button.tap() == NONE


def test_everyone_choosing_off_says_not_sent_at_once(button):
    button.hub.svc.set_choices("pat@example.org", {**service.DEFAULT_CHOICES, "prealert": "off"})
    assert button.tap() == NONE
    button.hub.tick()
    assert button.now() == NONE and not button.hub.sns.sent


def test_pre_alerts_switched_off_say_not_sent(button):
    button.hub.policy = {"prealert": {"on": False}}
    assert button.tap() == NONE
    button.hub.tick()
    assert button.now() == NONE


def test_no_hourly_limit_drops_a_page(button):
    button.hub.policy = {"prealert": {"per_hour": 1}}
    button.button.cancel(JORDAN, button.press()[0])
    button.hub.clock.t += 60
    button.button.raise_page(JORDAN, str(uuid.uuid4()), 0.0, True)
    button.hub.tick()
    assert button.button.listing(JORDAN)["items"][0]["delivery"] == sent(1)


@pytest.mark.parametrize("code", ["EndpointDisabled", "AuthorizationError", "InvalidParameter"])
def test_refused_by_the_push_service_says_not_sent(button, code):
    button.tap()
    button.hub.sns.fail = [refused(code)]
    button.hub.tick()
    assert button.now() == NONE and not button.hub.sns.sent


def test_partly_refused_counts_the_phones_that_have_it(button):
    button.second_phone()
    button.tap()
    button.hub.sns.fail = [refused()]
    button.hub.tick()
    assert button.now() == sent(1) and len(button.hub.sns.sent) == 1


def test_one_phone_still_being_tried_is_not_counted(button):
    button.second_phone()
    button.tap()
    button.hub.sns.fail = [refused("Throttling")]
    button.hub.tick(0.1)
    assert button.now() == sent(1)


def test_nothing_taken_long_after_says_not_sent_and_a_later_success_is_still_said(button):
    button.tap()
    button.hub.sns.fail = [refused("Throttling")]
    button.hub.tick(0.1)
    assert button.now() == queued(1)
    button.hub.clock.t += service.PAGE_LATE_S
    assert button.now() == NONE
    button.hub.tick()
    assert button.now() == sent(1)


def test_a_watcher_that_never_looks_ends_as_not_sent(button):
    button.tap()
    assert button.now() == queued(1)
    button.hub.clock.t += service.PAGE_LATE_S + 1
    assert button.now() == NONE


def test_what_was_sent_stays_said_after_push_is_switched_off(button):
    button.press()
    button.hub.svc.active = lambda: False
    assert button.now() == sent(1)


def test_a_press_on_a_ring_the_phones_already_have(button):
    button.ring()
    assert button.now() == sent(1)
    assert button.tap() == sent(1)         # (they have the ring's; the press's own send, with its sound, is still to go)
    button.hub.tick()
    button.hub.tick()
    assert button.now() == sent(1)
    assert [sound for *_, sound, _ in button.pages()] == [True, True]


def test_a_press_already_matched_to_its_call(button):
    button.call()
    button.hub.tick()
    assert button.tap() == queued(1)
    button.hub.tick()
    assert button.now() == sent(1)


def held_store(button):
    """The send path's lock, held by another thread -> release()."""
    held, done = threading.Event(), threading.Event()

    def hold():
        with button.hub.svc.store.locked():
            held.set()
            done.wait(10)

    t = threading.Thread(target=hold, daemon=True)
    t.start()
    assert held.wait(5)
    return lambda: (done.set(), t.join())


def test_a_sent_page_reads_sent_while_the_send_path_holds_the_store(button):
    button.press()
    button.hub.clock.t += service.PAGE_LATE_S + 30
    release = held_store(button)
    began = time.monotonic()
    try:
        assert button.now() == sent(1)
        assert time.monotonic() - began < 2 and not button.hub.svc.problem
    finally:
        release()


def test_what_cannot_be_read_is_never_not_sent(button, monkeypatch):
    button.tap()
    button.hub.clock.t += service.PAGE_LATE_S + 30

    def broken():
        raise OSError("made up")

    with monkeypatch.context() as m:
        m.setattr(button.hub.svc.store, "aside", broken)
        assert button.now() == queued(None)
    button.hub.tick()
    assert button.now() == sent(1)
    monkeypatch.setattr(button.hub.svc.store, "aside", broken)
    assert button.now() == sent(1)


def test_a_late_press_is_waited_for_from_when_the_hub_took_it(button):
    button.hub.clock.t += 60                             # (the phone was registered before the tap)
    assert button.tap(age=35.0) == queued(1)
    button.hub.tick()
    assert button.now() == sent(1)


def test_sent_stays_sent_when_that_phone_signs_out(button):
    button.press()
    assert button.now() == sent(1)
    button.hub.svc.unregister("d1")
    assert button.now() == sent(1)


# -- as the hub builds it ---------------------------------------------------------------------------------------------

@pytest.fixture
def real(tmp_path, monkeypatch):
    """The real-sign-in hub of test_api_v1_push_signin, with the button on."""
    monkeypatch.setattr(service, "TICK_S", 3600.0)                       # the test looks, not the watcher's thread
    monkeypatch.setattr("tests.test_api_v1_push_signin.hub_cfg", lambda path, **kw: hub_cfg(
        path, **{**kw, "mobile_features": ("auth", "push", "incoming_page"), "prealert_enabled": True}))
    h = RealHub(tmp_path, monkeypatch)
    who = h.app.cad.settings.known_person(CASEY)
    post(h.app.cad, "users", action="edit", id=who["id"], can_page=True)
    yield h
    h.stop()


def test_the_hub_answers_for_a_press_from_its_own_outbox(real):
    tok = real.sign_in()
    assert real.register(tok)[0] == 200
    s, said = real.api("PUT", f"/api/v1/me/incoming-pages/{uuid.uuid4()}", tok, {"age_s": 0})
    assert s == 200 and said["result"] == "raised" and said["page"]["delivery"] == queued(1), said
    real.push.tick()
    end = time.monotonic() + 10
    while time.monotonic() < end and real.push._busy:
        time.sleep(0.02)
    assert [p["aps"]["alert"]["title"] for _, p, _ in real.sns.sent] == ["Incoming call"]
    s, listed = real.api("GET", "/api/v1/incoming-page", tok)
    assert s == 200 and listed["items"][0]["delivery"] == sent(1), listed
