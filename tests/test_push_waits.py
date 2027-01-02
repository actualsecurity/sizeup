"""A new page card's alert waits for its second reading when it may be a county call of ours (#1585,
sizeup/push/sources.py _waits): the card shows at once, one alert in all, 20 s at most. Over the real matching code;
test_push's phone and fake SNS. Invented streets."""
from __future__ import annotations

import time

import pytest

from sizeup.push import sources as push_sources
from tests.test_app import wait
from tests.test_channels import fake_aws  # noqa: F401 - a fixture
from tests.test_incident_sources import T0
from tests.test_page_nest import say, streets  # noqa: F401 - the invented street map
from tests.test_page_second_reading import RIGHT, hubs  # noqa: F401 - the two-engine hub
from tests.test_push import Hub, sounds, titles
from tests.test_push_nested import WHERE, Nest, inside

MISHEARD = "Dumberfield"                                    # the first reading: no number, and no street of ours


@pytest.fixture
def nest(tmp_path):
    n = Nest(tmp_path)
    n.owed = True
    n.rig.cad.second_owed = lambda ref: n.owed
    return n


def county(n, typ="ALARM/COMM"):
    call = n.county(typ)
    n.look()
    assert sounds(n.hub) == [True]
    n.hub.sns.sent.clear()
    return call


def card(n, where=MISHEARD, tail="commercial alarm", pid="p1", text=""):
    n.rig.clock.t = max(n.rig.clock.t, T0 + 42)
    iid = n.rig.page(pid, text or say(where, tail))["id"]
    assert not inside(n, iid) and n.rig.cad.store.incident(iid)["status"] == "queued"      # the card shows at once
    return iid


def test_a_reading_that_never_comes_alerts_at_twenty_seconds_with_its_whole_life(nest):
    county(nest)
    page = card(nest)
    born = nest.rig.cad.store.incident(page)["created_at"]
    while nest.rig.clock.t + 2 - born < push_sources.HOLD_S:
        nest.look()
        assert sounds(nest.hub) == []
    nest.look()
    assert sounds(nest.hub) == [True]
    row = nest.hub.svc.store.one("SELECT expires, fresh FROM push_alerts WHERE id = ?", (f"dispatch:{page}",))
    assert row["expires"] - nest.rig.clock.t == pytest.approx(600, abs=2)
    for _ in range(30):
        nest.look()
    assert sounds(nest.hub) == [True]


@pytest.mark.parametrize("behind, heard", [(0.02, []), (0.15, []), (3600, [True])])
def test_a_card_made_while_a_look_waited_for_it_waits_too(nest, behind, heard):
    """That look read the clock before it got to the card. (By an hour it is a clock set back: nothing waits for that.)"""
    county(nest)
    page = card(nest)
    nest.rig.clock.t = nest.rig.cad.store.incident(page)["created_at"]
    nest.hub.tick(-behind)
    assert sounds(nest.hub) == heard


def test_a_reading_that_says_it_is_another_call_alerts_at_once(nest):
    county(nest)
    card(nest)
    for _ in range(5):
        nest.look()
    nest.owed = False
    nest.look()
    assert sounds(nest.hub) == [True]


def test_two_county_calls_open(nest):
    county(nest, "BLS")
    from tests.test_street_only import feed_event
    feed_event(nest.rig, "A2", "9 PATTERNWOOD AVE", ("PCFD",), typ="ALARM/COMM", dt=5)
    nest.look()
    nest.hub.sns.sent.clear()
    card(nest)
    nest.look()
    assert sounds(nest.hub) == []                                   # one of the two may be it


def test_a_restart_in_the_hold_sends_it(nest):
    county(nest)
    card(nest)
    nest.look()
    assert sounds(nest.hub) == []
    nest.rig.cad.second_owed = None                                 # a new process: nothing is waited for
    nest.hub.svc = nest.hub.make()
    nest.look()
    assert sounds(nest.hub) == [True]


def test_any_trouble_asking_sends_it(nest):
    county(nest)

    def broken(ref):
        raise RuntimeError("x")

    nest.rig.cad.second_owed = broken
    card(nest)
    nest.look()
    assert sounds(nest.hub) == [True]


def test_a_broken_hold_is_logged_once(nest, monkeypatch):
    county(nest)
    said = []
    monkeypatch.setattr(push_sources, "_WAIT_SAID", set())
    monkeypatch.setattr(nest.rig.cad, "log", said.append)

    def broken(ref):
        raise KeyError("x")

    nest.rig.cad.second_owed = broken
    card(nest)
    for _ in range(3):
        nest.look()
    assert [x for x in said if "second reading" in x] == ["push: the wait for a second reading: Error: KeyError"]


def test_a_card_dismissed_while_it_waits_sends_nothing(nest):
    """A person has said it is no call: no alert then, and none when the time is up."""
    county(nest)
    page = card(nest)
    nest.look()
    nest.rig.cad.dismiss(page, {})
    assert nest.rig.cad.store.incident(page)["status"] == "dismissed"
    for _ in range(20):
        nest.look()
    assert sounds(nest.hub) == [], titles(nest.hub)


@pytest.mark.parametrize("tail", [
    "commercial alarm, mayday mayday", "commercial alarm, firefighter down", "mutual aid to the scene",
    "second alarm", "commercial alarm, entrapment", "commercial alarm, a person shot"])
def test_what_a_person_must_hear_at_once_never_waits(nest, tail):
    county(nest)
    card(nest, tail=tail)
    nest.look()
    assert len([s for s in sounds(nest.hub) if s]) >= 1, titles(nest.hub)


def test_another_town_never_waits(nest):
    county(nest)
    card(nest, text=f"Port Chester Fire Department, mutual response in Harrison, {MISHEARD}, commercial alarm.")
    nest.look()
    assert sounds(nest.hub) == [True], titles(nest.hub)


def test_an_emergency_the_county_type_does_not_cover_never_waits(nest):
    county(nest, "BLS")
    card(nest, tail="structure fire")
    nest.look()
    assert True in sounds(nest.hub)


def test_a_confirmed_address_never_waits(nest):
    county(nest)
    page = card(nest)
    with nest.rig.cad.store.tx() as db:
        db.execute("UPDATE incidents SET geo_label = '9 Sample Rd' WHERE id = ?", (page,))
    nest.look()
    assert sounds(nest.hub) == [True]


def test_a_card_a_person_has_touched_never_waits(nest):
    county(nest)
    page = card(nest)
    with nest.rig.cad.store.tx() as db:
        nest.rig.cad.store._event(db, page, "note", "seen")
    nest.look()
    assert sounds(nest.hub) == [True]


@pytest.mark.parametrize("why", ["no county call", "an old county call", "a page on it already"])
def test_with_no_county_call_about_it_alerts_with_no_added_time(nest, why):
    if why != "no county call":
        county(nest)
    if why == "an old county call":
        nest.rig.clock.t = T0 + 400
    if why == "a page on it already":
        nest.page()                                                  # WHERE: nests into the call
        nest.look()
        nest.hub.sns.sent.clear()
    if why == "a page on it already":
        nest.rig.clock.t += 1
        page = nest.rig.page("p9", say(MISHEARD), fresh=True)["id"]
        assert not inside(nest, page)
    else:
        page = card(nest, pid="p9")
    made = nest.rig.cad.store.incident(page)["created_at"]
    nest.look(0)
    assert sounds(nest.hub) == [True] and nest.rig.clock.t - made <= 2, titles(nest.hub)


# -- on the hub, both readings ---------------------------------------------------------------------------------------

FIRST = "Port Chester Fire Department, respond to Sampler Rode for an activated fire alarm."


def held_second(h, monkeypatch) -> list:
    """Amazon Transcribe's second reading is asked and not sent until the test lets it go."""
    held, real = [], h.app.aws.submit
    monkeypatch.setattr(h.app.aws, "submit", lambda *a, **k: held.append(lambda: real(*a, **k)))
    return held


@pytest.fixture
def both(hubs, monkeypatch, tmp_path):
    h = hubs()
    phone = Hub(tmp_path / "push", cad=h.app.cad, clock=time.time)
    phone.phone()
    time.sleep(1.1)                                              # registered before the calls
    held = held_second(h, monkeypatch)
    call = h.county("412 sample road")
    phone.svc.tick()
    assert sounds(phone) == [True]
    phone.sns.sent.clear()
    yield h, phone, held, call
    phone.svc.store.close()


def test_the_whole_sequence_is_one_alert_and_one_card(both):
    h, phone, held, call = both
    h.page()
    h.whisper(FIRST)
    assert wait(lambda: len(h.cards()) == 2, 5)                  # the page's own card shows at once
    for _ in range(3):
        phone.svc.tick()
    assert sounds(phone) == [], titles(phone)
    held.pop()()                                                 # the second reading arrives: the number
    assert h.settled()
    assert wait(lambda: h.app.cad.store.one("SELECT 1 AS x FROM page_merges WHERE into_id = ?", (call,)) is not None
                or len(h.cards()) == 1, 10)
    for _ in range(3):
        phone.svc.tick()
    assert True not in sounds(phone), titles(phone)


def test_the_hub_owes_nothing_once_settled_or_after_a_restart(both):
    h, phone, held, call = both
    h.page()
    h.whisper(FIRST)
    assert wait(lambda: len(h.cards()) == 2, 5)
    ref = h.cards()[1]["source_ref"]
    assert h.app.second_owed(ref) and not h.app.second_owed("monitor:none")
    h.restart()
    assert not h.app.second_owed(ref)
