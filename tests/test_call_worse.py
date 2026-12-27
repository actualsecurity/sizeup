"""An open call that turns into something worse is announced, once (sizeup/cad/worse.py): the call follows it, one undo,
the app's alert sounds again. Invented places and words only."""
from __future__ import annotations

import pytest

from sizeup.cad import worse
from sizeup.dispatch import parse
from sizeup.push import service
from sizeup.push.store import Store
from tests import test_auto_release as release_tests
from tests import test_street_twins as twins
from tests.test_dispatch_modes import AutoRig
from tests.test_early_accept import on_call
from tests.test_full_department import R
from tests.test_opchannel import ROWS
from tests.test_street_twins import gaz  # noqa: F401 (a fixture)
from tests.test_incident_sources import T0, Rig
from tests.test_push import ARN, FakeSns, SignIn, no_street_lists  # noqa: F401 (a fixture)
from tests.test_settings_no_redraw import Site
from tests.test_push_merges import Phones

AT = "12 EXAMPLE AVE"
WHERE = "12 Example Avenue, cross of Sample Street. Time out 1440."
UNITS = ("E60", "R40")


def page(words: str) -> str:
    return f"Port Chester Fire Department, {words}. {WHERE}"


FIRE_PAGE = page("respond to a working structure fire")
CO_PAGE = page("respond to a carbon monoxide investigation")


def rig_of(tmp_path, mode="60control", typ="INVEST/CO-NO", county=True):
    rig = Rig(tmp_path)
    if mode != "default":
        rig.cad.dispatch_mode({"mode": mode, "operator": "Lt. Test"})
    rig.poll()
    phones = Phones(rig, tmp_path)
    iid = None
    if county:
        rig.at(10)
        rig.feed.put("A1", type=typ, location=AT, units=UNITS, times={"dispatched": T0})
        rig.poll()
        [inc] = rig.incidents()
        iid = inc["id"]
        phones.tick()
    return rig, phones, iid


def sounds(phones):
    return [p for p in phones.payloads() if "sound" in p["aps"]]


def card(rig, iid):
    return rig.cad.store.incident(iid)


def now_lines(rig, iid):
    return [e["text"] for e in rig.cad.store.q("SELECT text FROM events WHERE incident_id = ? AND text LIKE 'Now: %' "
                                               "ORDER BY id", (iid,))]


def say(rig, phones, text, dt=200, pid="p1", fresh=False):
    rig.at(dt)
    got = rig.page(pid, text, fresh=fresh)
    phones.tick()
    phones.tick()
    return got


def county_says(rig, phones, typ, dt=300):
    rig.at(dt)
    rig.feed.change("A1", type=typ)
    rig.poll()
    phones.tick()
    phones.tick()


def restart(rig, phones, tmp_path):
    """The hub restarted, or handed over: a new CAD and push service on the same files."""
    from tests.test_cad import make_cad
    rig.cad.shutdown()
    rig.cad = make_cad(tmp_path, clock=rig.clock)
    rig.runner.sink = rig.sink
    old = phones.svc
    phones.svc = service.PushService(
        Store(tmp_path / "hub.sqlite"), old_apps(), rig.cad, lambda e: {"active": True, "may": "viewer"},
        signin=SignIn(), sns=phones.sns, active=lambda: True, critical_on=True, clock=rig.clock, log=lambda m: None,
        submit=lambda fn: fn())


def old_apps():
    from sizeup.push import sns
    return sns.Apps(apns=ARN)


@pytest.mark.parametrize("mode", ["default", "pcfd", "60control"])
def test_county_first_then_a_fire_page_is_announced_once(tmp_path, mode):
    rig, phones, iid = rig_of(tmp_path, mode)
    assert len(sounds(phones)) == 1
    assert say(rig, phones, FIRE_PAGE)["id"] == iid
    inc = card(rig, iid)
    assert (inc["type"], inc["emergency"]) == ("STRU", 1)
    assert now_lines(rig, iid) == ["Now: Working fire"]
    first, second = sounds(phones)
    assert second["aps"]["alert"]["title"] == "Now: Working fire"
    assert second["sizeup"]["id"] == first["sizeup"]["id"] and second["sizeup"]["phase"] == "new"
    assert second["sizeup"]["at"] > first["sizeup"]["at"]
    assert second["aps"]["interruption-level"] == first["aps"]["interruption-level"] == "critical"
    assert rig.cad.state()["incidents"][0]["worse"]["label"] == "Working fire"
    # the page again, another wording, the county saying it too: nothing more
    say(rig, phones, FIRE_PAGE, 230)
    say(rig, phones, page("reported structure fire, smoke showing"), 250, "p2")
    county_says(rig, phones, "STRU")
    restart(rig, phones, tmp_path)
    say(rig, phones, page("house fire"), 400, "p3")
    rig.poll()
    phones.tick(), phones.tick()
    assert len(sounds(phones)) == 2 and now_lines(rig, iid) == ["Now: Working fire"]


@pytest.mark.parametrize("mode", ["default", "pcfd", "60control"])
def test_county_first_then_its_own_type_change_is_announced_once(tmp_path, mode):
    rig, phones, iid = rig_of(tmp_path, mode)
    county_says(rig, phones, "STRU", 100)
    assert card(rig, iid)["type"] == "STRU" and now_lines(rig, iid) == ["Now: Structure fire"]
    assert [p["aps"]["alert"]["title"] for p in sounds(phones)][1:] == ["Now: Structure fire"]
    say(rig, phones, FIRE_PAGE, 150)
    restart(rig, phones, tmp_path)
    say(rig, phones, FIRE_PAGE, 170, "p2")
    assert len(sounds(phones)) == 2 and len(now_lines(rig, iid)) == 1


@pytest.mark.parametrize("mode", ["default", "pcfd", "60control"])
def test_page_first_saying_fire_is_heard_once(tmp_path, mode):
    rig, phones, _ = rig_of(tmp_path, mode, county=False)
    say(rig, phones, FIRE_PAGE, 10)
    assert len(sounds(phones)) == 1
    rig.at(40)
    rig.feed.put("A1", type="INVEST/CO-NO", location=AT, units=UNITS, times={"dispatched": T0 + 10})
    rig.poll()
    phones.tick(), phones.tick()
    [iid] = [i["id"] for i in rig.incidents() if i["status"] != "dismissed"]
    say(rig, phones, FIRE_PAGE, 100)
    county_says(rig, phones, "STRU")
    assert len(sounds(phones)) == 1 and now_lines(rig, iid) == []
    assert card(rig, iid)["type"] == "STRU"


def test_page_first_and_mild_then_the_county_and_a_worse_page(tmp_path):
    rig, phones, _ = rig_of(tmp_path, county=False)
    say(rig, phones, CO_PAGE, 10)
    rig.at(40)
    rig.feed.put("A1", type="INVEST/CO-NO", location=AT, units=UNITS, times={"dispatched": T0 + 10})
    rig.poll()
    phones.tick()
    [iid] = [i["id"] for i in rig.incidents() if i["status"] != "dismissed"]
    say(rig, phones, page("a person not breathing"), 200, "p2")
    assert card(rig, iid)["type"] == "ALS" and now_lines(rig, iid) == ["Now: Not breathing"]
    assert len(sounds(phones)) == 2


def test_a_page_only_card_that_a_later_reading_makes_worse(tmp_path):
    rig, phones, _ = rig_of(tmp_path, county=False)
    iid = say(rig, phones, CO_PAGE, 10)["id"]
    say(rig, phones, page("a working structure fire"), 70, "p2")
    assert card(rig, iid)["type"] == "STRU" and len(sounds(phones)) == 2
    say(rig, phones, page("a working structure fire"), 90, "p3")
    assert len(sounds(phones)) == 2 and len(now_lines(rig, iid)) == 1


@pytest.mark.parametrize("words,label,typ", [
    ("a second alarm", "2nd alarm", "INVEST"),
    ("a person not breathing", "Not breathing", "ALS"),
    ("CPR in progress", "CPR", "ALS"),
    ("a confirmed gas leak", "Gas leak", "HAZARD"),
    ("an explosion", "Explosion", "INVEST"),
    ("a person trapped under a vehicle", "People trapped", "INVEST"),
])
def test_each_step(tmp_path, words, label, typ):
    rig, phones, iid = rig_of(tmp_path)
    say(rig, phones, page(f"respond, {words}"))
    assert now_lines(rig, iid) == [f"Now: {label}"]
    assert card(rig, iid)["type"] == typ and len(sounds(phones)) == 2
    say(rig, phones, page(f"again, {words}"), 260)
    assert len(sounds(phones)) == 2


@pytest.mark.parametrize("words", [
    "respond to a carbon monoxide detector activation", "respond to a smoke detector activation",
    "respond to an activated fire alarm", "there is no fire", "not a structure fire", "no smoke or fire",
    "respond to an odor of gas", "a possible gas leak", "nobody trapped", "no one is trapped", "the house fire is out",
    "a gas leak detector", "a second alarm activation", "an odor of smoke in the building", "a structure fire drill",
    "a patient with difficulty breathing",
    "a brush fire", "a cat trapped", "12 Blast Sample Road",
])
def test_not_worse(tmp_path, words):
    rig, phones, iid = rig_of(tmp_path)
    say(rig, phones, page(words))
    assert now_lines(rig, iid) == [] and card(rig, iid)["type"] == "INVEST" and len(sounds(phones)) == 1


@pytest.mark.parametrize("words", ["1075 Sample Street", "10 75 Example Avenue"])
def test_a_house_number_is_not_a_working_fire(words):
    assert worse.word_steps(f"respond to a water leak, {words}") == {}
    assert "fire" in worse.word_steps("we have a 10 75, all units")


def test_a_person_set_the_type_only_the_announcement(tmp_path):
    rig, phones, iid = rig_of(tmp_path, "pcfd")
    rig.cad.update(iid, {"type": "SERVICE", "subtype": "MISC", "operator": "JD"})
    phones.tick()
    say(rig, phones, FIRE_PAGE)
    assert card(rig, iid)["type"] == "SERVICE" and now_lines(rig, iid) == ["Now: Working fire"]
    assert [p["aps"]["alert"]["title"] for p in sounds(phones)][-1] == "Now: Working fire"
    county_says(rig, phones, "STRU")
    assert card(rig, iid)["type"] == "SERVICE" and len(sounds(phones)) == 2


def test_the_county_type_change_on_a_type_a_person_set(tmp_path):
    rig, phones, iid = rig_of(tmp_path, "pcfd")
    rig.cad.update(iid, {"type": "SERVICE", "subtype": "MISC", "operator": "JD"})
    county_says(rig, phones, "STRU")
    assert card(rig, iid)["type"] == "SERVICE" and now_lines(rig, iid) == ["Now: Structure fire"]
    assert len(sounds(phones)) == 2


def test_a_persons_change_to_worse_is_announced_and_putting_it_back_is_not(tmp_path):
    rig, phones, iid = rig_of(tmp_path, "pcfd")
    rig.cad.update(iid, {"type": "STRU", "subtype": "", "operator": "JD"})
    phones.tick(), phones.tick()
    assert now_lines(rig, iid) == ["Now: Structure fire"] and len(sounds(phones)) == 2
    for typ in ("ALARM", "STRU"):
        rig.cad.update(iid, {"type": typ, "subtype": "", "operator": "JD"})
        phones.tick(), phones.tick()
    assert len(sounds(phones)) == 2 and len(now_lines(rig, iid)) == 1


def test_a_call_that_began_as_a_fire_is_not_announced_again(tmp_path):
    rig, phones, iid = rig_of(tmp_path, typ="STRU")
    county_says(rig, phones, "ALARM", 100)
    county_says(rig, phones, "STRU", 200)
    say(rig, phones, FIRE_PAGE, 250)
    assert now_lines(rig, iid) == [] and len(sounds(phones)) == 1


def test_one_undo_and_it_stays_undone(tmp_path):
    rig, phones, iid = rig_of(tmp_path)
    say(rig, phones, FIRE_PAGE)
    inc = next(i for i in rig.cad.state()["incidents"] if i["id"] == iid)
    [step] = [s for s in inc["auto"]["steps"] if s["kind"] == "worse"]
    assert step["undo"] and step["source"] == "radio"
    rig.cad.auto_undo(iid, {"step": step["id"], "operator": "JD"})
    phones.tick(), phones.tick()
    after = card(rig, iid)
    assert (after["type"], after["subtype"]) == ("INVEST", "CO-NO")
    assert "worse" not in next(i for i in rig.cad.state()["incidents"] if i["id"] == iid)
    say(rig, phones, FIRE_PAGE, 300, "p2")
    county_says(rig, phones, "STRU", 400)
    assert card(rig, iid)["type"] == "INVEST" and len(sounds(phones)) == 2
    assert sounds(phones)[-1]["aps"]["alert"]["title"] == "Now: Working fire"    # nothing sounded for the undo


@pytest.mark.parametrize("why", ["closed", "mutual", "town", "notice", "old", "off"])
def test_never(tmp_path, why):
    typ = {"mutual": "MA/FIRE", "notice": "NOTIF/WATER"}.get(why, "INVEST/CO-NO")
    rig, phones, iid = rig_of(tmp_path, "pcfd", typ=typ)
    before = len(sounds(phones))
    if why == "closed":
        rig.cad.accept(iid, {"operator": "JD"}) if card(rig, iid)["status"] == "queued" else None
        rig.cad.close(iid, {"disposition": "COMPLETE", "operator": "JD"})
    if why == "town":
        rig.cad.store.update_incident(iid, {"address": "12 Example Ave, Harrison", "address_raw": "12 Example Ave, Harrison",
                                            "lat": None, "lon": None, "geo_label": ""})
    if why == "old":
        rig.at(1200)                       # aired soon after the call, processed twenty minutes later
        inc = rig.monitor.on_page("p1", ["Port Chester FD"], parse(FIRE_PAGE), at=T0 + 60)
        rig.cad.from_monitor(inc)
        phones.tick()
    elif why == "off":
        phones.svc.settings = lambda: {"dispatch": {"on": False}}
        say(rig, phones, FIRE_PAGE)
    elif why == "notice":                  # the present rule: an emergency page on it sounds, as before
        say(rig, phones, FIRE_PAGE)
        before += 1
    else:
        county_says(rig, phones, "STRU", 150)
        if why != "closed":
            say(rig, phones, FIRE_PAGE)
    assert len(sounds(phones)) == before
    if why != "off":
        assert now_lines(rig, iid) == []


def test_a_page_card_merged_into_the_call_follows_without_a_second_sound(tmp_path):
    rig, phones, iid = rig_of(tmp_path)
    other = say(rig, phones, "Port Chester Fire Department, respond to a working structure fire. 9 Model Street. "
                             "Time out 1440.", 100)["id"]
    assert other != iid and len(sounds(phones)) == 2          # its own card, its own alert
    rig.cad.merge(other, {"into": iid, "operator": "JD"})
    phones.tick(), phones.tick()
    assert card(rig, iid)["type"] == "STRU" and len(sounds(phones)) == 2 and now_lines(rig, iid) == []
    county_says(rig, phones, "STRU", 130)
    assert len(sounds(phones)) == 2 and now_lines(rig, iid) == []


# -- words: whole statements only -------------------------------------------------------------------------------------

@pytest.mark.parametrize("words", [
    "a commercial fire sprinkler system activation", "a commercial fire suppression system", "a building fire protection "
    "system alarm", "a commercial fire pull station", "the building fire panel", "a commercial fire alarm",
    "an apartment fire door", "check for a structure fire", "no evidence of a structure fire", "no sign of any house fire",
    "this is not going to be a working fire", "it is not a structure fire", "the kitchen fire is out",
    "a house fire extinguished on arrival", "a car is fully involved", "this is a drill, working structure fire",
    "the second alarm for this location today", "a second alarm company is on the way", "the second alarm tonight",
    "this is the second alarm of the night", "a second alarm from the same building", "cancel the second alarm",
    "the second alarm is cancelled", "a person trapped in the elevator", "a child locked in, trapped behind a door",
    "a resident is trapped in a lock out", "people trapped", "reported structure collapse",
    "an accident with impossible entrapment", "an accident, unknown entrapment", "cpr precautions recommended",
])
def test_routine_words_are_not_a_step(words):
    assert worse.word_steps(page(words)) == {}


@pytest.mark.parametrize("words,step", [
    ("a reported structure fire", "fire"), ("a possible structure fire", "fire"), ("a kitchen fire", "fire"),
    ("a garage fire", "fire"), ("the house is fully involved", "fire"), ("fire showing from the roof", "fire"),
    ("no smoke, but a working fire", "fire"), ("a second alarm", "alarm2"), ("transmit a second alarm", "alarm2"),
    ("second alarm assignment", "alarm2"), ("this is now a second alarm", "alarm2"), ("going to a second alarm", "alarm2"),
    ("the 2nd alarm has been transmitted", "alarm2"), ("patient not conscious and not breathing", "arrest"),
    ("a person trapped in the fire", "trapped"), ("a worker trapped in machinery", "trapped"),
    ("a man fell and is trapped", "trapped"),
])
def test_statements_are_a_step(words, step):
    assert step in worse.word_steps(page(words))


@pytest.mark.parametrize("typ,sub,out", [("MVA", "", True), ("RESCUE", "ELEVATOR", False), ("SERVICE", "LIFT", False)])
def test_trapped_goes_by_the_type_too(typ, sub, out):
    assert ("trapped" in worse.word_steps("we have people trapped", typ, sub)) is out


@pytest.mark.parametrize("words", [
    "respond to a working structure fire, mutual aid requested", "working structure fire, FAST team to the scene",
    "working structure fire, relocate and stand by at headquarters", "working structure fire at the Training Center",
    "stand by for a structure fire",
])
def test_our_own_fire_is_not_dropped_for_a_word(tmp_path, words):
    rig, phones, iid = rig_of(tmp_path)
    say(rig, phones, page(words))
    assert len(now_lines(rig, iid)) == 1 and len(sounds(phones)) == 2


# -- memory ------------------------------------------------------------------------------------------------------------

def test_a_page_that_was_ignored_leaves_nothing_behind(tmp_path):
    rig, phones, iid = rig_of(tmp_path)
    say(rig, phones, page("a working structure fire, this is a drill"))
    say(rig, phones, page("a working structure fire"), 230, "p2")
    assert len(sounds(phones)) == 2 and now_lines(rig, iid) == ["Now: Working fire"]


@pytest.mark.parametrize("by", ["page", "county"])
def test_a_persons_correction_clears_what_was_said(tmp_path, by):
    rig, phones, iid = rig_of(tmp_path, "pcfd")
    say(rig, phones, FIRE_PAGE, 100)
    rig.at(120)
    rig.cad.update(iid, {"type": "ALARM", "subtype": "", "operator": "JD"})
    phones.tick(), phones.tick()
    assert "worse" not in rig.cad.state()["incidents"][0]
    say(rig, phones, FIRE_PAGE, 130)                                    # the same old page
    assert len(sounds(phones)) == 2
    if by == "page":
        say(rig, phones, page("a working structure fire"), 200, "p2")
    else:
        county_says(rig, phones, "STRU", 200)
    assert len(sounds(phones)) == 3 and len(now_lines(rig, iid)) == 2
    assert card(rig, iid)["type"] == "ALARM"


def test_an_unchanged_county_type_after_a_correction_says_nothing(tmp_path):
    rig, phones, iid = rig_of(tmp_path, "pcfd", typ="STRU/RESD")
    rig.at(100)
    rig.cad.update(iid, {"type": "ALARM", "subtype": "", "operator": "JD"})
    county_says(rig, phones, "STRU/COMM", 200)
    assert len(sounds(phones)) == 1 and now_lines(rig, iid) == []


def test_unmerge_undoes_what_the_merged_page_did(tmp_path):
    rig, phones, iid = rig_of(tmp_path)
    other = say(rig, phones, "Port Chester Fire Department, respond to a working structure fire. 9 Model Street. "
                             "Time out 1440.", 100)["id"]
    rig.cad.merge(other, {"into": iid, "operator": "JD"})
    assert card(rig, iid)["type"] == "STRU"
    rig.cad.merge(other, {"undo": True, "operator": "JD"})
    phones.tick(), phones.tick()
    assert (card(rig, iid)["type"], card(rig, iid)["subtype"]) == ("INVEST", "CO-NO") and now_lines(rig, iid) == []
    before = len(sounds(phones))
    county_says(rig, phones, "STRU", 200)                               # the call's own, later: news
    assert len(sounds(phones)) == before + 1 and now_lines(rig, iid) == ["Now: Structure fire"]


def steps_of(rig, iid):
    inc = next(i for i in rig.cad.state()["incidents"] if i["id"] == iid)
    return [s for s in inc["auto"]["steps"] if s["kind"] == "worse"]


def undo_step(rig, iid, text):
    [s] = [s for s in steps_of(rig, iid) if s["text"] == text]
    rig.cad.auto_undo(iid, {"step": s["id"], "operator": "JD"})


def test_undo_never_overrides_a_later_choice(tmp_path):
    rig, phones, iid = rig_of(tmp_path)
    say(rig, phones, FIRE_PAGE, 100)
    rig.at(120)
    rig.cad.update(iid, {"type": "SERVICE", "subtype": "MISC", "operator": "JD"})
    undo_step(rig, iid, "Now: Working fire")
    assert (card(rig, iid)["type"], card(rig, iid)["subtype"]) == ("SERVICE", "MISC")


def test_undo_of_an_earlier_step_leaves_the_later_one(tmp_path):
    rig, phones, iid = rig_of(tmp_path)
    say(rig, phones, page("a confirmed gas leak"), 100)
    say(rig, phones, FIRE_PAGE, 150, "p2")
    assert card(rig, iid)["type"] == "STRU"
    undo_step(rig, iid, "Now: Gas leak")
    assert card(rig, iid)["type"] == "STRU"
    undo_step(rig, iid, "Now: Working fire")
    assert (card(rig, iid)["type"], card(rig, iid)["subtype"]) == ("INVEST", "CO-NO")


def test_two_threads_write_a_step_once(tmp_path, monkeypatch):
    import threading
    import time
    rig, phones, iid = rig_of(tmp_path)
    real = worse.known

    def slow(*a, **k):
        got = real(*a, **k)
        time.sleep(0.2)
        return got
    monkeypatch.setattr(worse, "known", slow)
    run = [threading.Thread(target=worse.apply, args=(rig.cad, card(rig, iid), {"fire": "Structure fire"}, "radio", "Paging"))
           for _ in range(2)]
    [t.start() for t in run]
    [t.join() for t in run]
    assert now_lines(rig, iid) == ["Now: Structure fire"]
    assert len(rig.cad.store.q("SELECT 1 AS x FROM auto_steps WHERE kind = 'worse'")) == 1


# -- when ----------------------------------------------------------------------------------------------------------------

def test_a_county_type_change_after_an_hour_is_shown_and_not_sounded(tmp_path):
    rig, phones, iid = rig_of(tmp_path)
    county_says(rig, phones, "STRU", 3700)
    assert now_lines(rig, iid) == ["Now: Structure fire"]
    shown = rig.cad.state()["incidents"][0]["worse"]
    assert shown["label"] == "Structure fire" and len(sounds(phones)) == 1


def test_a_late_county_change_then_a_page_that_joins(tmp_path, monkeypatch):
    monkeypatch.setattr(worse, "LATE_S", 30.0)                # (a page joins a call only minutes after it)
    rig, phones, iid = rig_of(tmp_path)
    county_says(rig, phones, "STRU", 100)
    assert now_lines(rig, iid) == ["Now: Structure fire"] and len(sounds(phones)) == 1
    shown = rig.cad.state()["incidents"][0]["worse"]
    say(rig, phones, FIRE_PAGE, 200)                         # the phones were not told: a page saying it still sounds
    assert len(sounds(phones)) == 2 and sounds(phones)[-1]["aps"]["alert"]["title"] == "Now: Working fire"
    assert now_lines(rig, iid) == ["Now: Structure fire"]     # the console had it: no second line, no second tone
    assert rig.cad.state()["incidents"][0]["worse"]["at"] == shown["at"]
    say(rig, phones, FIRE_PAGE, 230, "p2")
    restart(rig, phones, tmp_path)
    say(rig, phones, FIRE_PAGE, 260, "p3")
    assert len(sounds(phones)) == 2


def untyped(tmp_path, words="respond"):
    rig, phones, _ = rig_of(tmp_path, county=False)
    iid = say(rig, phones, page(words), 10)["id"]
    assert card(rig, iid)["type"] == "" or words != "respond"
    assert len(sounds(phones)) == 1
    return rig, phones, iid


def test_another_page_on_a_card_with_no_type_sounds_once(tmp_path):
    rig, phones, iid = untyped(tmp_path)
    say(rig, phones, page("a working structure fire"), 70, "p2")
    assert card(rig, iid)["type"] == "STRU" and now_lines(rig, iid) == ["Now: Working fire"] and len(sounds(phones)) == 2
    say(rig, phones, page("a working structure fire"), 90, "p3")
    assert len(sounds(phones)) == 2


@pytest.mark.parametrize("county_type", ["STRU", "INVEST/CO-NO"])
def test_the_countys_first_type_on_a_card_with_no_type(tmp_path, county_type):
    rig, phones, iid = untyped(tmp_path)
    rig.at(40)
    rig.feed.put("A1", type=county_type, location=AT, units=UNITS, times={"dispatched": T0 + 10})
    rig.poll()
    phones.tick(), phones.tick()
    assert card(rig, iid)["type"] == county_type.split("/")[0]
    fire = county_type == "STRU"
    assert len(sounds(phones)) == 1 + fire and len(now_lines(rig, iid)) == fire


def read_again(rig, phones, words):
    inc = rig.monitor.incidents[-1]
    inc.page_text[-1], inc.incident_type, inc.category = page(words), "Structure fire", "fire"
    rig.cad.from_monitor(inc)
    phones.tick(), phones.tick()


def test_the_same_page_read_again_on_a_card_with_no_type_is_silent_and_the_next_one_sounds(tmp_path):
    rig, phones, iid = untyped(tmp_path)
    read_again(rig, phones, "a working structure fire")
    assert card(rig, iid)["type"] == "STRU" and len(sounds(phones)) == 1 and now_lines(rig, iid) == []
    say(rig, phones, page("a working structure fire"), 70, "p2")
    assert len(sounds(phones)) == 2 and len(now_lines(rig, iid)) == 1


def test_the_countys_first_type_after_a_second_reading_filled_it(tmp_path):
    rig, phones, iid = untyped(tmp_path)
    read_again(rig, phones, "a working structure fire")
    rig.at(40)
    rig.feed.put("A1", type="STRU", location=AT, units=UNITS, times={"dispatched": T0 + 10})
    rig.poll()
    phones.tick(), phones.tick()
    assert len(sounds(phones)) == 2 and len(now_lines(rig, iid)) == 1


def test_a_first_page_that_said_it_with_no_type_is_not_heard_twice(tmp_path):
    rig, phones, _ = rig_of(tmp_path, county=False)
    rig.at(10)
    got = rig.monitor.on_page("p1", ["Port Chester FD"], parse(page("respond")), at=T0 + 10)
    got.page_text[0] = page("a second alarm")                   # said, and no type from it
    iid = rig.cad.from_monitor(got)["id"]
    phones.tick()
    assert card(rig, iid)["type"] == ""
    say(rig, phones, page("a second alarm"), 70, "p2")
    assert len(sounds(phones)) == 1 and now_lines(rig, iid) == []


@pytest.mark.parametrize("words", ["possibly not breathing", "cpr instructions being given"])
def test_breathing_as_the_dispatcher_says_it(words):
    assert "arrest" in worse.word_steps(page(words))


# -- the rest of the call ------------------------------------------------------------------------------------------------

def test_a_call_turned_fire_keeps_its_accept_units_and_close(tmp_path):
    rig = AutoRig(tmp_path)
    rig.poll()
    rig.at(10)
    rig.created(type="INVEST/CO-NO", location=AT, units=UNITS, times={"dispatched": T0})
    before = rig.inc()
    assert before["status"] == "active" and before["number"]
    units = [(a["name"], a["status"], a["cleared_at"]) for a in before["assignments"]]
    rig.at(100)
    rig.page("p1", FIRE_PAGE)
    after = rig.inc()
    assert (after["type"], after["status"], after["number"]) == ("STRU", "active", before["number"])
    assert [(a["name"], a["status"], a["cleared_at"]) for a in after["assignments"]] == units
    assert rig.cad.recommend(after["id"], {})
    rig.at(400)
    rig.change(times={"dispatched": T0, "in_service": T0 + 390})
    assert rig.inc()["status"] == "closed"


# -- with automatic release and close (#1411), CO typing and the further page (#1414) ------------------------------------

@pytest.mark.parametrize("turns", [False, True])
def test_a_call_turned_fire_is_not_closed_sooner_and_a_freed_rig_stays_off(tmp_path, turns):
    rig = R(tmp_path)
    rig.cad.source_rows = lambda: ROWS
    iid = release_tests.own_call(rig)
    for name in ("R40", "E60"):
        release_tests.by_hand(rig, name)
    release_tests.wait(rig, 120)
    before = rig.cad.auto.rel.judge(rig.cad.store.incident(iid))
    if turns:
        rig.change_(type="STRU")
        assert rig.cad.store.incident(iid)["type"] == "STRU" and now_lines(rig, iid) == ["Now: Structure fire"]
    after = rig.cad.auto.rel.judge(rig.cad.store.incident(iid))
    assert after["due"] >= before["due"] and after["ask"] >= before["ask"]
    assert on_call(rig, iid) == []                                      # the county still lists them: not put back
    release_tests.wait(rig, before["due"] - rig.clock.t - 30)
    assert rig.cad.store.incident(iid)["status"] in ("pending", "active")


@pytest.mark.parametrize("by", ["county", "page"])
def test_a_co_call_that_now_has_symptoms_is_not_a_step(tmp_path, by):
    rig, phones, iid = rig_of(tmp_path)
    if by == "county":
        county_says(rig, phones, "INVEST/CO-YES", 100)
    else:
        say(rig, phones, page("respond to a carbon monoxide alarm with symptoms"), 100)
    assert now_lines(rig, iid) == [] and len(sounds(phones)) == 1


def test_a_further_page_joined_as_saying_nothing_new_never_sounds(tmp_path, gaz):
    rig = twins.rigged(tmp_path, gaz)
    phones = Phones(rig, tmp_path)
    a = twins.feed_event(rig, "A1", "21 SAMPLEWOOD ST PORT_CHESTER", ("E60", "L31"), typ="INVEST/INSIDE")
    say(rig, phones, twins.FIRST, 20)
    before = len(sounds(phones))
    say(rig, phones, twins.MORE, 290, "p2", fresh=True)
    assert [i["id"] for i in twins.open_incidents(rig)] == [a]
    assert len(sounds(phones)) == before and now_lines(rig, a) == []


# -- another call's stand-by and relocation pages, a subtype picked, the page table's rows ------------------------------

@pytest.mark.parametrize("words", [
    "stand by at your headquarters, units operating at a structure fire", "stand by in your quarters for a working fire",
    "respond to headquarters and stand by, units are at a structure fire",
    "relocate to headquarters while units are operating at a house fire",
    "all members report to quarters, stand by during the building fire",
])
@pytest.mark.parametrize("typ", ["INVEST/CO-NO", ""])
def test_a_stand_by_page_naming_no_address_neither_sounds_nor_retypes(tmp_path, words, typ):
    if typ:
        rig, phones, iid = rig_of(tmp_path, typ=typ)
        say(rig, phones, CO_PAGE, 20)                                  # our own page first: the monitor joins the next
    else:
        rig, phones, iid = untyped(tmp_path)
    before, count = card(rig, iid), len(sounds(phones))
    said = f"Port Chester Fire Department, {words}."                      # (no address: it joins the latest call)
    say(rig, phones, said, 70, "p2")
    assert (card(rig, iid)["type"], card(rig, iid)["subtype"]) == (before["type"], before["subtype"])
    assert now_lines(rig, iid) == [] and len(sounds(phones)) == count and len(rig.incidents()) == 1


@pytest.mark.parametrize("sub", ["COMM", ""])
def test_a_subtype_picked_in_the_console_clears_nothing(tmp_path, monkeypatch, sub):
    site = Site(tmp_path, monkeypatch)
    try:
        cad = site.cad
        iid = cad.store.create_incident(address="12 Example Ave", type="INVEST", subtype="CO-NO", source="CAD feed",
                                        source_ref="feed:county:S1", status="queued")
        worse.apply(cad, cad.store.incident(iid), {"fire": "Working fire"}, "radio", "Paging")
        code, _ = site.j("POST", f"/api/cad/incident/{iid}/accept",      # as cad.js sends both together
                         {"type": "STRU", "subtype": sub, "operator": "JD"})
        assert code == 200 and worse.told(cad.store, [iid])[iid]["label"] == "Working fire"
        assert cad.store.one("SELECT 1 AS x FROM incident_worse_fixed WHERE incident_id = ?", (iid,)) is None
        code, _ = site.j("POST", f"/api/cad/incident/{iid}", {"type": "ALARM", "subtype": "COMM", "operator": "JD"})
        assert code == 200 and worse.told(cad.store, [iid]) == {}           # another main type: a correction
    finally:
        site.ws.shutdown()


def test_a_subtype_edit_that_takes_an_announced_step_away_is_a_correction(tmp_path):
    rig, phones, iid = rig_of(tmp_path)
    say(rig, phones, page("a confirmed gas leak"), 100)
    rig.cad.update(iid, {"type": "HAZARD", "subtype": "WIRES", "operator": "JD"})
    assert worse.told(rig.cad.store, [iid]) == {}


def test_the_pages_read_are_pruned(tmp_path):
    rig, phones, iid = rig_of(tmp_path)
    say(rig, phones, CO_PAGE, 100)
    say(rig, phones, CO_PAGE, 2000, "p2")
    assert [r["page_id"] for r in rig.cad.store.q("SELECT page_id FROM incident_worse_pages")] == ["p2"]
