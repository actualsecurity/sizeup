"""An open call that turns into something worse is announced, once (sizeup/cad/worse.py): the call follows it, one undo,
the app's alert sounds again. Invented places and words only."""
from __future__ import annotations

import pytest

from sizeup.cad import worse
from sizeup.dispatch import parse
from sizeup.push import service
from sizeup.push.store import Store
from tests.test_incident_sources import T0, Rig
from tests.test_push import ARN, FakeSns, SignIn, no_street_lists  # noqa: F401 (a fixture)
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
    ("people trapped", "People trapped", "INVEST"),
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
    "mutual aid, a working structure fire", "stand by for a structure fire", "a patient with difficulty breathing",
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
