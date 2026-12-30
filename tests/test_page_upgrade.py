""""Upgrade of your last alarm" (#1650): the second page goes on the open call, which sounds again and gets the full
department, instead of a second card. sizeup/cad/upgrade.py, Sources, worse.upgraded, fulldept.

Synthetic only: made-up streets, businesses, numbers and times."""

from __future__ import annotations

import pytest

from sizeup.cad import sources as src
from sizeup.cad.upgrade import Call, Choice, read_upgrade, which_call
from tests.test_full_department import R
from tests.test_incident_sources import Rig
from tests.test_page_feed_score import state_inc
from tests.test_street_only import feed_event, open_incidents

MAP = {"port chester": ["Sampleford Ave", "Modelton St", "Specimen Pl", "Patternwood Ave"]}
FIRST = "Port Chester Fire Department, 47 Sampleford Avenue, commercial alarm. Time out 1431."
UP = "Port Chester, upgrade of your last alarm, a full department response, {where}, structure fire. Time out 1439."


@pytest.fixture(autouse=True)
def streets():
    old, unindexed = src.STREETS, src._UNINDEXED
    src.set_streets(MAP)
    yield
    src.STREETS, src._UNINDEXED = old, unindexed


def up(where: str = "47 Sampleford Avenue") -> str:
    return UP.format(where=where)


# -- the phrase --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("said", [
    "upgraded your last alarm", "upgrade of your last alarm", "upgrade of your alarm", "upgrade your left alarm",
    "upgraded Vlasso Alarm", "update last assignment", "Upgrade to the last assignment",
    "Mark up here the last alarm. Full department respond", "upgrade. Full assignment to standby at headquarters",
    "on a re-dispatch. Now a full department response", "re-dispatch upgraded to a full department response"])
def test_the_phrase_as_speech_to_text_writes_it(said):
    assert read_upgrade(f"Port Chester, {said}, 47 Sampleford Avenue") == "upgrade"


@pytest.mark.parametrize("said,kind", [
    ("update on your last alarm, the caller says it is out", "news"),
    ("your last alarm at 47 Sampleford Avenue has been canceled", "cancel"),
    ("upgrade canceled on your last alarm", "cancel"),
    ("upgrading to an alert level 2", ""),
    ("full department response, 47 Sampleford Avenue, commercial alarm", ""),
    ("re-dispatch, your ladder, 47 Sampleford Avenue", ""),
    ("", "")])
def test_what_is_no_upgrade(said, kind):
    assert read_upgrade(said) == kind


# -- which call ----------------------------------------------------------------------------------------------------------


def call(i, address="47 SAMPLEFORD AVE", age=480, paged=True, closed=None, depts=()):
    return Call(i, (address,), 1000.0 - age, paged, depts, None if closed is None else 1000.0 - closed)


@pytest.mark.parametrize("said,calls,want", [
    (["47 Sampleford Avenue"], [call(1, paged=False)], (1, None)),
    (["4747 Sampleford Avenue"], [call(1)], (1, None)),                       # the number said twice
    (["Sampleford Avenue"], [call(1)], (1, None)),
    ([], [call(1, age=900), call(2, age=100)], (2, None)),                    # no address: the newest paged
    ([], [call(1, paged=False)], (None, None)),
    ([], [call(1, age=7 * 3600)], (None, None)),
    (["12 Modelton Street"], [call(1)], (None, 1)),                           # elsewhere: never joined, asked
    (["49 Sampleford Avenue"], [call(1)], (None, 1)),
    (["47 Sampleford Avenue"], [call(1), call(2, age=60)], (None, 2)),        # two calls there
    (["47 Sampleford Avenue"], [call(1, closed=300)], (None, 1)),             # closed: not reopened
    (["47 Sampleford Avenue"], [call(1, closed=3600)], (None, None)),
    (["12 Modelton Street"], [call(1), call(2, "12 MODELTON ST", paged=False)], (2, None)),
])
def test_which_call(said, calls, want):
    got = which_call(said, 1000.0, calls)
    assert (got.join, got.ask) == want, got


def test_another_department_or_town_is_never_joined_without_the_address():
    assert which_call([], 1000.0, [call(1, depts=("port chester",))], departments=("rye brook",)).join is None
    assert which_call([], 1000.0, [call(1)], other_town=True) == Choice(why="another town, no address")


# -- the whole path ------------------------------------------------------------------------------------------------------


def scene(tmp_path, first=True, mode="60control"):
    rig = Rig(tmp_path)
    rig.cad.auto.set_mode(mode, "test")
    a = feed_event(rig, "A1", "47 SAMPLEFORD AVE", ("E60",), typ="ALARM/COMM")
    if first:
        rig.at(30)
        rig.page("p1", FIRST)
    return rig, a


def calls(rig):
    return [i for i in rig.incidents() if i["status"] not in ("dismissed",)]


def worse(rig, iid):
    return state_inc(rig, iid).get("worse")


def lines(rig, iid):
    return [e["text"] for e in rig.cad.store.q("SELECT text FROM events WHERE incident_id = ? ORDER BY id", (iid,))]


def phone_title(rig, iid):
    from sizeup.push import sources as push
    got = {x.incident: x for x in push.dispatches(rig.cad, rig.clock.t, 0.0) if not x.merged_into}
    return got[str(iid)]


@pytest.mark.parametrize("dt", [90, 480])
def test_the_second_page_goes_on_the_open_call(tmp_path, dt):
    rig, a = scene(tmp_path)
    rig.at(dt)
    before = phone_title(rig, a).raised
    got = rig.page("p2", up(), fresh=True)
    assert got["id"] == a and [i["id"] for i in calls(rig)] == [a]
    assert worse(rig, a)["label"].startswith("Upgrade: full department response")
    assert any(x.startswith("Upgraded ") for x in lines(rig, a))
    assert state_inc(rig, a)["scope"]["short"] == "Full dept"
    alert = phone_title(rig, a)
    assert alert.title.startswith("Upgrade: full department response") and alert.raised > before


def test_once_though_read_twice_and_corrected(tmp_path):
    rig, a = scene(tmp_path)
    rig.at(480)
    rig.page("p2", up(), fresh=True)
    told = worse(rig, a)["at"]
    rig.at(500)
    inc = rig.monitor.incidents[-1]
    rig.cad.from_monitor(inc)                                   # the second engine's reading
    inc.page_text[-1] = up() + " Smoke showing."
    rig.cad.from_monitor(inc)
    rig.at(530)
    rig.page("p3", up(), fresh=True)                            # and sent out again
    assert worse(rig, a)["at"] == told and [i["id"] for i in calls(rig)] == [a]
    assert sum(x.startswith("Upgraded ") for x in lines(rig, a)) == 1


def test_the_monitor_takes_it_for_the_same_page(tmp_path):
    rig, a = scene(tmp_path)
    rig.at(90)
    rig.page("p2", up())                                        # merged into the first page's monitor incident
    assert [i["id"] for i in calls(rig)] == [a] and worse(rig, a)["label"].startswith("Upgrade")


def test_no_address_goes_on_the_newest_paged_call(tmp_path):
    rig, a = scene(tmp_path)
    rig.at(480)
    rig.page("p2", "Port Chester, upgrade of your last alarm, a full department response.", fresh=True)
    assert [i["id"] for i in calls(rig)] == [a] and worse(rig, a)


def test_another_address_gets_its_own_card_with_the_question(tmp_path):
    rig, a = scene(tmp_path)
    rig.at(480)
    p = rig.page("p2", up("12 Modelton Street"), fresh=True)["id"]
    offer = state_inc(rig, p)["merge_offer"]
    assert p != a and offer["into"] == a and offer["upgrade"] and not worse(rig, a)
    rig.cad.sources.merge_page(p, a, "JD")                      # "Add to #N"
    assert [i["id"] for i in calls(rig)] == [a]


@pytest.mark.parametrize("text", ["Port Chester, update on your last alarm, the occupant has a key.",
                                  "Port Chester, your last alarm at 47 Sampleford Avenue has been canceled."])
def test_news_and_a_cancel_alert_nothing(tmp_path, text):
    rig, a = scene(tmp_path)
    rig.at(480)
    rig.page("p2", text, fresh=True)
    assert not worse(rig, a)


@pytest.mark.parametrize("county_first", [True, False])
def test_the_county_changing_it_at_the_same_moment_is_one_alert(tmp_path, county_first):
    rig, a = scene(tmp_path)

    def county():
        feed_event(rig, "A1", "47 SAMPLEFORD AVE", ("E60", "L31"), typ="STRU/COMM")

    rig.at(470)
    if county_first:
        county()
        rig.at(490)
        first = phone_title(rig, a).raised
        rig.page("p2", up(), fresh=True)
    else:
        rig.page("p2", up(), fresh=True)
        first = phone_title(rig, a).raised
        rig.at(490)
        county()
    assert phone_title(rig, a).raised == first and [i["id"] for i in calls(rig)] == [a]
    on = [r["unit_id"] for r in rig.cad.store.q("SELECT unit_id FROM assignments WHERE incident_id = ? AND "
                                                "cleared_at IS NULL", (a,))]
    assert len(on) == len(set(on))


UP_412 = "Port Chester, upgrade of your last alarm, a full department response, 412 Sample Road, structure fire."


@pytest.mark.hand_dispatch_gate
def test_the_open_call_gets_the_full_department(tmp_path):
    rig = R(tmp_path)
    rig.county(units=("E60",))                                  # the county's rig only
    rig.at(30)
    rig.paged()
    rig.tick()
    assert rig.rigs() == ["E60"]
    rig.at(900)                                                 # long past the set's own 10 minutes
    rig.paged("p2", UP_412, new=True)
    rig.tick()
    got = rig.rigs()
    assert {"E60", "E61", "E62", "TL2"} <= set(got) and len(got) == len(set(got)) and len(rig.full_lines()) == 1
    assert len(rig.cad.store.q("SELECT 1 FROM incidents WHERE status != 'dismissed'")) == 1


@pytest.mark.hand_dispatch_gate
def test_a_taken_off_rig_comes_back_only_when_the_page_names_it(tmp_path):
    rig = R(tmp_path)
    rig.county(units=("E60", "E61"))
    rig.at(30)
    rig.paged()
    rig.cad.clear_units(rig.iid(), {"unit_ids": [rig.uid("E60"), rig.uid("E61")], "operator": "Lt. Test"}) \
        if hasattr(rig.cad, "clear_units") else [rig.person(n, "AQ") for n in ("E60", "E61")]
    assert rig.rigs() == []
    rig.at(480)
    rig.paged("p2", "Port Chester, upgrade of your last alarm, a full department response, Engine 61, 412 Sample Road.",
              new=True)
    rig.tick()
    assert "E61" in rig.rigs() and "E60" not in rig.rigs() and "E62" in rig.rigs()


def test_separate_takes_it_apart_and_it_stays_apart(tmp_path):
    rig, a = scene(tmp_path)
    rig.at(480)
    rig.page("p2", up(), fresh=True)
    card = state_inc(rig, a)["upgraded_by"][0]["card"]
    rig.cad.sources.unmerge_page(card, "JD")
    assert sorted(i["id"] for i in calls(rig)) == [a, card] and not worse(rig, a)
    rig.cad.from_monitor(rig.monitor.incidents[-1])
    assert sorted(i["id"] for i in calls(rig)) == [a, card] and not worse(rig, a)


def test_pcfd_dispatching_attaches_and_alerts_and_puts_no_rigs(tmp_path):
    rig, a = scene(tmp_path, mode="pcfd")
    rig.cad.store.accept(a, "JD") if rig.cad.store.incident(a)["status"] == "queued" else None
    rig.at(480)
    rig.page("p2", up(), fresh=True)
    assert worse(rig, a) and not [u for u in rig.cad.store.units() if u["incident_id"] == a]


def test_a_page_card_with_no_county_call_takes_it(tmp_path):
    rig = Rig(tmp_path)
    a = rig.page("p1", FIRST)["id"]
    rig.at(480)
    rig.page("p2", up(), fresh=True)
    assert [i["id"] for i in calls(rig)] == [a] and worse(rig, a)
    rig.at(500)
    rig.cad.from_monitor(rig.monitor.incidents[-1])
    assert "commercial alarm" in (rig.cad.store.incident(a)["remarks"] or "")      # the first page's words stay


def test_a_card_waiting_says_its_call_closed_and_is_no_longer_new(tmp_path):
    rig, a = scene(tmp_path)
    rig.at(480)
    p = rig.page("p2", up("12 Modelton Street"), fresh=True)["id"]
    rig.at(900)
    rig.cad.store.accept(a, "JD") if rig.cad.store.incident(a)["status"] == "queued" else None
    rig.cad.store.close(a, rig.cad.lists.disposition_codes[0] if isinstance(rig.cad.lists.disposition_codes, tuple) else rig.cad.lists.disposition_codes()[0], "JD")
    offer = state_inc(rig, p)["merge_offer"]
    assert offer["closed"] and offer["answered"] and p in rig.cad.sources.offer_closed()
    assert phone_title(rig, p).told_only
    rig.cad.sources.merge_page(p, a, "JD")
    assert rig.cad.store.incident(p)["status"] == "dismissed"
    assert rig.cad.store.incident(a)["status"] == "closed"


def test_a_second_page_at_the_same_address_without_the_phrase_asks_in_the_call(tmp_path):
    rig, a = scene(tmp_path)
    rig.at(480)
    p = rig.page("p2", "Port Chester, 47 Sampleford Avenue, water condition. Time out 1439.", fresh=True)["id"]
    assert state_inc(rig, p)["nested_in"]["into"] == a
    q = rig.page("p3", "Port Chester, 49 Sampleford Avenue, water condition.", fresh=True)["id"]
    assert not state_inc(rig, q).get("nested_in")


def test_news_that_makes_it_worse_still_sounds(tmp_path):
    rig, a = scene(tmp_path)
    rig.at(480)
    rig.page("p2", "Port Chester, update on your last alarm, the occupant is not breathing.", fresh=True)
    assert [i["id"] for i in calls(rig)] == [a] and worse(rig, a)["label"] == "Not breathing"


def test_a_call_closed_a_moment_ago_is_not_reopened_and_a_card_asks(tmp_path):
    rig, a = scene(tmp_path)
    rig.at(60)
    if rig.cad.store.incident(a)["status"] == "queued":
        rig.cad.store.accept(a, "JD")
    rig.cad.store.close(a, rig.cad.lists.disposition_codes[0] if isinstance(rig.cad.lists.disposition_codes, tuple)
                        else rig.cad.lists.disposition_codes()[0], "JD")
    rig.at(200)
    rig.page("p2", up())                                        # the monitor takes it for the first page's
    assert rig.cad.store.incident(a)["status"] == "closed"
    card = next(i for i in calls(rig) if i["id"] != a)
    offer = state_inc(rig, card["id"])["merge_offer"]
    assert offer["into"] == a and offer["upgrade"] and offer["closed"] and not offer.get("answered")


ODOR = "Port Chester, upgrade of your last alarm, a full department response, 47 Sampleford Avenue, odor of gas."


@pytest.mark.parametrize("typ", ["STRU/COMM", "HAZARD/GAS-LEAK"])
def test_a_worse_kind_the_upgrade_page_did_not_say_sounds_when_the_county_types_it(tmp_path, typ):
    rig, a = scene(tmp_path)
    rig.at(470)
    rig.page("p2", ODOR, fresh=True)
    first = phone_title(rig, a).raised
    rig.at(490)
    feed_event(rig, "A1", "47 SAMPLEFORD AVE", ("E60",), typ=typ)
    assert phone_title(rig, a).raised > first and phone_title(rig, a).title.startswith("Now: ")


@pytest.mark.parametrize("said,typ", [("structure fire", "STRU/COMM"), ("gas leak", "HAZARD/GAS-LEAK")])
def test_what_the_upgrade_page_said_is_no_second_sound_from_the_county(tmp_path, said, typ):
    rig, a = scene(tmp_path)
    rig.at(470)
    rig.page("p2", ODOR.replace("odor of gas", said), fresh=True)
    first = phone_title(rig, a).raised
    rig.at(490)
    feed_event(rig, "A1", "47 SAMPLEFORD AVE", ("E60",), typ=typ)
    assert phone_title(rig, a).raised == first


def test_a_worse_kind_on_the_upgrade_page_sounds_right_after_the_countys(tmp_path):
    rig, a = scene(tmp_path)
    rig.at(470)
    feed_event(rig, "A1", "47 SAMPLEFORD AVE", ("E60",), typ="STRU/COMM")
    first = phone_title(rig, a).raised
    rig.at(490)
    rig.page("p2", ODOR.replace("odor of gas", "the occupant is not breathing"), fresh=True)
    assert phone_title(rig, a).raised > first


@pytest.mark.parametrize("first", [True, False])
def test_an_upgrade_with_no_call_to_put_it_on_is_pushed_as_an_upgrade(tmp_path, first):
    rig, _ = scene(tmp_path, first=False) if first else (Rig(tmp_path), None)
    if not first:
        rig.cad.auto.set_mode("60control", "test")
    rig.at(480)
    card = rig.page("p2", up("12 Modelton Street"), fresh=True)
    alert = phone_title(rig, card["id"])
    assert alert.title.startswith("Upgrade: ") and "Modelton" in alert.body.title()


def test_a_plain_page_card_is_not_pushed_as_an_upgrade(tmp_path):
    rig, a = scene(tmp_path)
    assert not phone_title(rig, a).title.startswith("Upgrade")


# -- the independent review's findings ---------------------------------------------------------------------------------


SECOND = "Port Chester, upgrade of your last alarm, transmit a second alarm, {where}, structure fire. Time out 1442."


def test_a_second_upgrade_within_minutes_still_sounds_when_it_is_worse(tmp_path):
    rig, a = scene(tmp_path)
    rig.at(90)
    rig.page("p2", up().replace("structure fire", "commercial alarm"))          # one monitor incident
    first = phone_title(rig, a).raised
    rig.at(180)
    rig.page("p3", SECOND.format(where="47 Sampleford Avenue"))
    assert phone_title(rig, a).raised > first
    assert rig.cad.store.incident(a)["type"] == "STRU" and "2nd alarm" in worse(rig, a)["label"]


def test_an_upgrades_own_card_hears_the_next_upgrade(tmp_path):
    rig, _ = scene(tmp_path, first=False)
    rig.at(480)
    card = rig.page("p2", up("12 Modelton Street").replace("structure fire", "commercial alarm"), fresh=True)["id"]
    first = phone_title(rig, card).raised
    rig.at(600)
    assert rig.page("p3", SECOND.format(where="12 Modelton Street"))["id"] == card        # one monitor incident
    assert phone_title(rig, card).raised > first and "2nd alarm" in worse(rig, card)["label"]


def test_separate_puts_the_type_back_after_worse_news(tmp_path):
    rig, a = scene(tmp_path)
    was = rig.cad.store.incident(a)
    rig.at(480)
    rig.page("p2", "Port Chester, update on your last alarm, the occupant is not breathing.", fresh=True)
    assert rig.cad.store.incident(a)["type"] == "ALS"
    card = rig.cad.store.q("SELECT card_id FROM page_merges WHERE into_id = ?", (a,))[0]["card_id"]
    rig.cad.sources.unmerge_page(card, "JD")
    now = rig.cad.store.incident(a)
    assert (now["type"], now["subtype"], now["emergency"]) == (was["type"], was["subtype"], was["emergency"])
    assert not worse(rig, a)


def test_an_alert_lost_to_a_failed_write_sounds_on_the_next_reading(tmp_path, monkeypatch):
    from sizeup.cad import worse as worse_mod
    rig, a = scene(tmp_path)
    real = worse_mod.record

    def fail(*args, **kw):
        raise RuntimeError("the write was refused")

    monkeypatch.setattr(worse_mod, "record", fail)
    rig.at(480)
    rig.page("p2", up().replace("structure fire", "commercial alarm"), fresh=True)
    assert not worse(rig, a)
    monkeypatch.setattr(worse_mod, "record", real)
    rig.cad.from_monitor(rig.monitor.incidents[-1])
    assert worse(rig, a)["label"].startswith("Upgrade")
