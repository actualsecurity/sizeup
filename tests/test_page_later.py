"""#1665: in 60 Control dispatching a page at the place of an open county call is that call's (laterpage.page_call), and
moves to the county's own event for it should one show (own_event). Synthetic only: made-up streets, names and times."""

from __future__ import annotations

import json

import pytest

from sizeup.cad import sources as src
from sizeup.cad import worse as worse_mod
from sizeup.cad.laterpage import Join, Open, Page, own_event, page_call
from sizeup.cad.laterpage import says as src_says
from sizeup.api.v1.responding import ResponderService
from sizeup.cad.store import APP, PERSON
from sizeup.fence import FencedWrite
from tests.samecall import Call, County
from tests.samecall import Page as Said
from tests.test_incident_sources import Rig
from tests.test_page_duplicates import gaz  # noqa: F401 - the made-up street map
from tests.test_follow import call as board_call
from tests.test_rig_follow import PC, PD, All, FollowHub, keyed, place, tied
from tests.test_rig_location import post, status_of, uid
from tests.test_page_upgrade import FIRST, MAP, calls, phone_title, state_inc, worse
from tests.test_street_only import feed_event


@pytest.fixture(autouse=True)
def streets():
    old, unindexed = src.STREETS, src._UNINDEXED
    src.set_streets(MAP)
    yield
    src.STREETS, src._UNINDEXED = old, unindexed


FIRE = frozenset({"building"})


def call(i, address="44 SAMPLEFORD AVE", disp=0.0, county=True, units=("E60",), crosses="", names=(), family=FIRE):
    return Open(i, (address,), disp, county, frozenset(units), crosses, names, family)


def page(said="44 Sampleford Avenue", at=1800.0, text="", units=(), family=FIRE):
    return Page(said, at, text, frozenset(units), (), family)


@pytest.mark.parametrize("p,others,want", [
    (page(), [], Join(1, "same")),
    (page(at=6 * 3600.0), [], Join(1, "same")),                          # however long it has run
    (page("4 Sampleford Avenue"), [], Join(1, "same")),                  # a digit short
    (page("444 Sampleford Avenue"), [], Join(1, "same")),                # a digit over
    (page("Sampleford Avenue"), [], Join(1, "same")),                    # no number, the only call there
    (page("Sampleford Avenue"), [call(2, "9 SAMPLEFORD AVE", units=())], None),
    (page("48 Sampleford Avenue"), [], Join(1, "near")),                 # nothing else of ours open
    (page("48 Sampleford Avenue"), [call(2, "12 MODELTON ST", units=("L31",))], None),
    (page("48 Sampleford Avenue", units=("E60",)), [call(2, "12 MODELTON ST", units=("L31",))], Join(1, "near")),
    (page("312 Sampleford Avenue"), [], None),                           # really elsewhere
    (page("12 Modelton Street"), [], None),
    (page(text="we have a second call at 44 Sampleford Avenue"), [], None),
    (page(text="44 Sampleford Avenue has been canceled"), [], None),
])
def test_page_call(p, others, want):
    assert page_call(p, [call(1), *others]) == want


def test_page_call_leaves_the_rest_alone():
    assert page_call(page(), [call(1)], theirs=True) is None
    assert page_call(page(), [call(1, county=False)]) is None              # a call only we know: asked
    named = call(1, "9 MODELTON ST : @SPECIMEN COURT", names=("SPECIMEN COURT",))
    assert page_call(page("Specimen Court", text="at Specimen Court, building B"), [named]) == Join(1, "same")
    cross = call(1, crosses="Modelton St and Specimen Pl")
    assert page_call(page("7 Modelton Street"), [cross]) == Join(1, "near")
    two = [call(1), call(2, disp=1700.0)]
    assert page_call(page(), two) == Join(2, "same")                       # the one dispatched around the page
    assert page_call(page(at=9000.0), two) is None


def test_own_event():
    old = call(1)
    assert own_event(page(), old, call(2, disp=1850.0))
    assert not own_event(page(), old, call(2, disp=4000.0))                # not around the page
    assert not own_event(page(), old, call(2, "12 MODELTON ST", disp=1850.0))
    assert not own_event(page(), call(1, disp=1790.0), call(2, disp=2200.0))   # the joined call fits it better


# -- the whole path ------------------------------------------------------------------------------------------------------


class Whole(Rig):
    """A feed's report goes the whole way, as at the station: the dispatch mode's part too."""

    def sink(self, kind, d):
        self.sent.append((kind, d))
        self.cad.source_event(d) if kind == "source_event" else self.cad.sources.apply(kind, d)


def scene(tmp_path, mode="60control"):
    rig = Whole(tmp_path)
    rig.cad.auto.set_mode(mode, "test")
    a = feed_event(rig, "A1", "47 SAMPLEFORD AVE", ("E60",), typ="ALARM/COMM")
    rig.at(30)
    rig.page("p1", FIRST)
    return rig, a


LATER = "Port Chester Fire Department, {units}{where}, {what}. Time out 1500."


def later(where="47 Sampleford Avenue", what="water condition", units="Ladder 31, "):
    return LATER.format(where=where, what=what, units=units)


def rigs(rig, iid):
    return {r["name"] for r in rig.cad.store.q(
        "SELECT u.name FROM assignments a JOIN units u ON u.id = a.unit_id WHERE a.incident_id = ? AND a.cleared_at "
        "IS NULL", (iid,))}


def lines(rig, iid):
    return [e["text"] for e in rig.cad.store.q("SELECT text FROM events WHERE incident_id = ? ORDER BY id", (iid,))]


@pytest.mark.parametrize("where", ["47 Sampleford Avenue", "4 Sampleford Avenue", "Sampleford Avenue"])
def test_a_later_page_at_the_place_joins_and_sounds(tmp_path, where):
    rig, a = scene(tmp_path)
    rig.at(1800)
    rig.poll()
    before = phone_title(rig, a).raised
    got = rig.page("p2", later(where, what="commercial alarm" if where.startswith("4 ") else "water condition"), fresh=True)
    assert got["id"] == a and [i["id"] for i in calls(rig)] == [a]
    alert = phone_title(rig, a)
    assert alert.raised > before and alert.title.startswith("Update: Alarm" if where.startswith("4 ") else f"Update: Service ({CALL})") and alert.body == "47 Sampleford Ave" + (" · page says 4 Sampleford Avenue" if where.startswith("4 ") else "")
    assert "L31" in rigs(rig, a)
    assert worse(rig, a)["label"] == ("Update. Page says 4 Sampleford Avenue" if where.startswith("4 ") else f"Update: Service ({CALL})")
    assert any(x.startswith("Updated ") for x in lines(rig, a))


def test_a_worse_later_page_raises_the_type_and_says_upgrade(tmp_path):
    rig, a = scene(tmp_path)
    rig.at(1800)
    rig.poll()
    rig.page("p2", later(what="structure fire"), fresh=True)
    assert rig.cad.store.incident(a)["type"] == "STRU" and phone_title(rig, a).title.startswith("Upgrade: ")


def test_pcfd_dispatching_asks_as_before(tmp_path):
    rig, a = scene(tmp_path, mode="pcfd")
    rig.at(1800)
    rig.poll()
    rig.page("p2", later(), fresh=True)
    assert len(calls(rig)) == 2


@pytest.mark.parametrize("twice", [False, True])
def test_the_countys_own_event_takes_the_page_and_its_rigs(tmp_path, twice):
    rig, a = scene(tmp_path)
    rig.at(1800)
    rig.poll()
    had = rigs(rig, a)
    rig.page("p2", later(), fresh=True)
    if twice:
        rig.cad.from_monitor(rig.monitor.incidents[-1])
    assert "L31" in rigs(rig, a)
    rig.at(1900)
    rig.poll()
    b = feed_event(rig, "B1", "47 SAMPLEFORD AVE", (), typ="SERVICE/WATER", dt=1860)
    assert b != a and sorted(i["id"] for i in calls(rig)) == [a, b]
    assert "L31" in rigs(rig, b) and rigs(rig, a) == had and not worse(rig, a)
    alert = phone_title(rig, b)
    assert not alert.told_only and not alert.merged_into
    assert any("has its own event" in x for x in lines(rig, a))
    rig.cad.from_monitor(rig.monitor.incidents[-1])                     # read again: the new call's
    assert sorted(i["id"] for i in calls(rig)) == [a, b] and "L31" not in rigs(rig, a) and not worse(rig, a)


def test_the_countys_event_first_then_the_page_takes_that_one(tmp_path):
    rig, a = scene(tmp_path)
    rig.at(1800)
    rig.poll()
    b = feed_event(rig, "B1", "47 SAMPLEFORD AVE", (), typ="SERVICE/WATER", dt=1780)
    rig.at(2200)                                                        # past the older same-call window
    rig.poll()
    got = rig.page("p2", later(), fresh=True)
    assert got["id"] == b and "L31" in rigs(rig, b) and "L31" not in rigs(rig, a)


def test_the_split_happens_after_a_restart(tmp_path):
    rig, a = scene(tmp_path)
    rig.at(1800)
    rig.poll()
    rig.page("p2", later(), fresh=True)
    again = Whole(tmp_path)
    again.clock.t = rig.clock.t + 100
    again.feed.events = rig.feed.events
    b = feed_event(again, "B1", "47 SAMPLEFORD AVE", (), typ="SERVICE/WATER", dt=1860)
    assert b != a and "L31" in rigs(again, b) and "L31" not in rigs(again, a)


@pytest.mark.parametrize("typ,said", [("SERVICE/WATER", "water condition"), ("ALARM/COMM", "structure fire")])
def test_a_refused_announcement_after_the_retype_still_sounds_and_separates(tmp_path, monkeypatch, typ, said):
    """The retype is written before the announcement: the next reading must not take it for the county's."""
    from sizeup.cad import worse as worse_mod
    rig = Whole(tmp_path)
    rig.cad.auto.set_mode("60control", "test")
    a = feed_event(rig, "A1", "47 SAMPLEFORD AVE", ("E60",), typ=typ)
    rig.at(30)
    rig.page("p1", FIRST)
    was = rig.cad.store.incident(a)
    real = worse_mod.record

    def fail(*args, **kw):
        raise RuntimeError("the write was refused")

    rig.at(600)
    rig.poll()
    before = phone_title(rig, a).raised
    monkeypatch.setattr(worse_mod, "record", fail)
    rig.page("p2", f"Port Chester, upgrade of your last alarm, a full department response, 47 Sampleford Avenue, {said}.",
             fresh=True)
    monkeypatch.setattr(worse_mod, "record", real)
    rig.at(605)
    rig.poll()
    rig.cad.from_monitor(rig.monitor.incidents[-1])
    assert any(x.startswith("Upgraded ") for x in lines(rig, a)) and phone_title(rig, a).raised >= before
    assert worse(rig, a)["label"].startswith("Upgrade")
    card = rig.cad.store.q("SELECT card_id FROM page_merges WHERE into_id = ?", (a,))[0]["card_id"]
    rig.cad.sources.unmerge_page(card, "JD")
    now = rig.cad.store.incident(a)
    assert (now["type"], now["subtype"], now["emergency"]) == (was["type"], was["subtype"], was["emergency"])


def test_a_feed_that_is_down_joins_nothing(tmp_path):
    rig, a = scene(tmp_path)
    rig.at(1800)                                                        # no report from the feed for 30 minutes
    rig.page("p2", later(), fresh=True)
    assert len(calls(rig)) == 2


def test_the_countys_event_listing_the_rig_itself_gets_it_once(tmp_path):
    rig, a = scene(tmp_path)
    rig.at(1800)
    rig.poll()
    rig.page("p2", later(), fresh=True)
    rig.at(1900)
    b = feed_event(rig, "B1", "47 SAMPLEFORD AVE", ("L31",), typ="SERVICE/WATER", dt=1860)
    assert "L31" in rigs(rig, b) and "L31" not in rigs(rig, a) and "E60" in rigs(rig, a)
    on = rig.cad.store.q("SELECT unit_id FROM assignments WHERE cleared_at IS NULL")
    assert len(on) == len({r["unit_id"] for r in on})


def test_two_streets_the_list_has_are_never_one_place():
    src.set_streets({"port chester": ["Parkview Rd", "Park View Rd"]})
    theirs = call(1, "12 PARKVIEW RD")
    assert page_call(page("12 Park View Road"), [theirs, call(2, "9 MODELTON ST", units=("L31",))]) is None
    assert page_call(page("12 Parkview Road"), [theirs]) == Join(1, "same")


def test_separate_takes_a_joined_later_page_apart_and_it_stays(tmp_path):
    rig, a = scene(tmp_path)
    rig.at(1800)
    rig.poll()
    rig.page("p2", later(), fresh=True)
    card = rig.cad.store.q("SELECT card_id FROM page_joins")[0]["card_id"]
    rig.cad.sources.unmerge_page(card, "JD")
    rig.cad.from_monitor(rig.monitor.incidents[-1])
    assert sorted(i["id"] for i in calls(rig)) == [a, card] and not worse(rig, a)


def test_a_street_with_no_number_joins_only_a_call_begun_in_the_last_hour():
    assert page_call(page("Sampleford Avenue", at=3600.0), [call(1)]) == Join(1, "same")
    assert page_call(page("Sampleford Avenue", at=3700.0), [call(1)]) is None
    assert page_call(page(at=6 * 3600.0), [call(1)]) == Join(1, "same")            # with its number: however long


def test_close_by_only_the_same_family_of_call():
    ems = frozenset({"ems"})
    assert page_call(page("48 Sampleford Avenue"), [call(1, family=ems)]) is None
    assert page_call(page("48 Sampleford Avenue", family=ems), [call(1)]) is None
    assert page_call(page("48 Sampleford Avenue", family=frozenset()), [call(1)]) is None
    assert page_call(page(family=ems), [call(1)]) == Join(1, "same")              # the address itself: any kind


def test_a_page_never_joins_a_notice(tmp_path):
    rig, a = scene(tmp_path)
    with rig.cad.store.tx() as db:
        db.execute("UPDATE incidents SET type = 'NOTIF', subtype = '', emergency = 0 WHERE id = ?", (a,))
    assert rig.cad.sources.open_calls() == []
    rig.at(1800)
    rig.poll()
    rig.page("p2", later(), fresh=True)
    assert len(calls(rig)) == 2


@pytest.mark.parametrize("where,shown", [("48 Sampleford Avenue", "48 Sampleford Avenue"),
                                         ("4 Sampleford Avenue", "4 Sampleford Avenue")])
def test_another_number_is_shown_on_the_call_and_its_alert(tmp_path, where, shown):
    rig, a = scene(tmp_path)
    rig.at(1800)
    rig.poll()
    rig.page("p2", later(where, what="commercial alarm"), fresh=True)
    assert worse(rig, a)["label"] == f"Update. Page says {shown}"
    assert phone_title(rig, a).title == f"Update: Alarm · Commercial. Page says {shown}"
    assert f"Page says {shown}" in lines(rig, a)


# -- a page an older rule joins that brings news sounds too --------------------------------------------------------------


def test_a_split_takes_the_rig_that_said_it_is_responding_to_the_pages_address(tmp_path):
    rig, a = scene(tmp_path)
    rig.cad.store.assign(a, [rig.uid("E59")], "Paging · auto")           # on it, not by the county's list
    rig.at(1800)
    rig.poll()
    rig.page("p2", later("48 Sampleford Avenue", what="commercial alarm"), fresh=True)
    e59 = rig.uid("E59")
    rig.at(1830)
    with rig.cad.store.tx() as db:
        db.execute("INSERT INTO radio_traffic (id, start, end, channel, rig, text, updated_at) VALUES (?,?,?,?,?,?,?)",
                   ("t1", rig.cad.clock(), rig.cad.clock() + 3, "Fire/EMS 15", "E59",
                    "Engine 59 responding to 48 Sampleford", rig.cad.clock()))
    rig.cad.store.set_unit_status(e59, rig.cad.lists.status_for("enroute"), "Radio · auto", by="radio")
    was = rig.cad.store.one("SELECT * FROM assignments WHERE unit_id = ? AND cleared_at IS NULL", (e59,))
    rig.at(1900)
    b = feed_event(rig, "B1", "48 SAMPLEFORD AVE", (), typ="ALARM/COMM", dt=1860)
    now = rig.cad.store.one("SELECT * FROM assignments WHERE unit_id = ? AND cleared_at IS NULL", (e59,))
    assert (now["incident_id"], now["enroute_at"]) == (b, was["enroute_at"]) and was["incident_id"] == a != b


def test_the_first_page_and_its_plain_repeat_stay_silent(tmp_path):
    rig, a = scene(tmp_path)
    before = phone_title(rig, a)
    rig.at(90)
    rig.page("p2", FIRST)
    assert phone_title(rig, a).raised == before.raised == 0 and not worse(rig, a)


def test_a_second_page_within_minutes_that_adds_a_rig_sounds(tmp_path):
    rig, a = scene(tmp_path)
    rig.at(90)
    rig.page("p2", later(what="commercial alarm"))                          # the monitor takes it for the same page
    assert "L31" in rigs(rig, a) and worse(rig, a)["label"] == "Update"
    assert phone_title(rig, a).raised > 0
    rig.cad.from_monitor(rig.monitor.incidents[-1])                         # read again: once
    assert sum(x.startswith("Updated ") for x in lines(rig, a)) == 1


def test_a_split_takes_a_rig_that_is_responding_with_its_times(tmp_path):
    rig, a = scene(tmp_path)
    rig.at(1800)
    rig.poll()
    rig.page("p2", later(), fresh=True)
    l31 = rig.uid("L31")
    rig.at(1830)
    rig.cad.store.set_unit_status(l31, rig.cad.lists.status_for("enroute"), "Radio · auto", by="radio")
    was = rig.cad.store.one("SELECT * FROM assignments WHERE unit_id = ? AND cleared_at IS NULL", (l31,))
    rig.at(1900)
    b = feed_event(rig, "B1", "47 SAMPLEFORD AVE", (), typ="SERVICE/WATER", dt=1860)
    now = rig.cad.store.one("SELECT * FROM assignments WHERE unit_id = ? AND cleared_at IS NULL", (l31,))
    assert now["incident_id"] == b and was["incident_id"] == a
    assert (now["dispatched_at"], now["enroute_at"]) == (was["dispatched_at"], was["enroute_at"]) and was["enroute_at"]
    assert rig.cad.store.unit(l31)["status"] == rig.cad.lists.status_for("enroute")


# -- what an independent review found -------------------------------------------------------------------------------------

EMS = frozenset({"ems"})


def test_a_named_place_never_outweighs_another_street():
    ems = call(1, "12 PATTERNWOOD AVE : @SPECIMEN COURT", names=("SPECIMEN COURT",), family=EMS)
    assert page_call(page("12 Modelton Street", text="structure fire, stage at Specimen Court"), [ems]) is None
    assert page_call(page("12 Patternwood Avenue", text="at Specimen Court", family=EMS), [ems]) == Join(1, "same")


def test_says_compares_the_street_too():
    cross = call(1, crosses="Modelton St and Specimen Pl")
    assert src_says(page("44 Modelton Street"), cross) == "44 Modelton Street"
    assert src_says(page("44 Sampleford Avenue"), cross) == ""
    assert src_says(page("Sampleford Avenue"), cross) == ""


@pytest.mark.parametrize("said,at", [("12 Sampleford Avenue", "2"), ("100 Sampleford Avenue", "10"),
                                     ("147 Sampleford Avenue", "47")])
def test_another_number_needs_the_same_family(said, at):
    other = call(1, f"{at} SAMPLEFORD AVE", family=EMS)
    assert page_call(page(said), [other]) is None
    assert page_call(page(said, family=frozenset(), units=()), [call(1, f"{at} SAMPLEFORD AVE")]) is None
    assert page_call(page(said, family=frozenset(), units=("E60",)), [call(1, f"{at} SAMPLEFORD AVE")]) is not None
    assert page_call(page(f"{at} Sampleford Avenue"), [other]) == Join(1, "same")     # the address itself: any kind


def test_no_type_heard(tmp_path):
    assert page_call(page(family=frozenset()), [call(1)]) == Join(1, "same")
    assert page_call(page("48 Sampleford Avenue", family=frozenset(), units=("E60",)), [call(1)]) is None


def test_a_notice_that_turns_into_a_call_is_joined(tmp_path):
    rig, a = scene(tmp_path)
    for typ in ("NOTIF", "ALARM"):
        with rig.cad.store.tx() as db:
            db.execute("UPDATE incidents SET type = ?, subtype = '', emergency = ? WHERE id = ?",
                       (typ, int(typ != "NOTIF"), a))
        assert [c.id for c in rig.cad.sources.open_calls()] == ([] if typ == "NOTIF" else [a])


def split_scene(tmp_path):
    """A page brought L31 onto A; the county then shows its own event (b)."""
    rig, a = scene(tmp_path)
    rig.at(1800)
    rig.poll()
    rig.page("p2", later(), fresh=True)
    assert "L31" in rigs(rig, a)
    rig.at(1830)
    return rig, a, rig.uid("L31")


def its_own(rig):
    rig.at(1900)
    return feed_event(rig, "B1", "47 SAMPLEFORD AVE", (), typ="SERVICE/WATER", dt=1860)


def test_split_leaves_a_rig_a_person_put_back(tmp_path):
    rig, a, l31 = split_scene(tmp_path)
    rig.cad.store.set_unit_status(l31, rig.cad.lists.status_for("free"), "JD", by=PERSON)
    rig.cad.store.assign(a, [l31], "JD", by=PERSON)
    b = its_own(rig)
    assert "L31" in rigs(rig, a) and "L31" not in rigs(rig, b)


def test_split_leaves_a_rig_a_person_set_on_location(tmp_path):
    rig, a, l31 = split_scene(tmp_path)
    rig.cad.store.set_unit_status(l31, rig.cad.lists.status_for("onscene"), "JD", by=PERSON)
    b = its_own(rig)
    assert "L31" in rigs(rig, a) and "L31" not in rigs(rig, b)


def test_split_leaves_a_rig_the_county_lists_on_the_old_event(tmp_path):
    rig, a, _ = split_scene(tmp_path)
    feed_event(rig, "A1", "47 SAMPLEFORD AVE", ("E60", "L31"), typ="ALARM/COMM")
    b = its_own(rig)
    assert "L31" in rigs(rig, a) and "L31" not in rigs(rig, b)


def test_no_split_once_pcfd_dispatches(tmp_path):
    rig, a, _ = split_scene(tmp_path)
    rig.cad.auto.set_mode("pcfd", "test")
    b = its_own(rig)
    assert "L31" in rigs(rig, a) and "L31" not in rigs(rig, b)
    assert rig.cad.store.one("SELECT split_into FROM page_joins")["split_into"] is None


def test_a_split_that_cannot_be_written_moves_nothing_and_is_tried_again(tmp_path):
    rig, a, _ = split_scene(tmp_path)
    real = rig.cad.store._event

    def refused(db, iid, kind, text, *x, **k):
        if "reassigned to another event" in text:
            raise FencedWrite("not ours")
        return real(db, iid, kind, text, *x, **k)

    rig.cad.store._event = refused
    b = its_own(rig)
    assert "L31" in rigs(rig, a) and "L31" not in rigs(rig, b)
    assert rig.cad.store.one("SELECT split_into FROM page_joins")["split_into"] is None
    rig.cad.store._event = real
    rig.at(1960)
    feed_event(rig, "B1", "47 SAMPLEFORD AVE", ("E60",), typ="SERVICE/WATER", dt=1860)
    assert "L31" in rigs(rig, b) and "L31" not in rigs(rig, a)


FULL = ("Port Chester Fire Department, a full department response, 47 Sampleford Avenue, commercial alarm. "
        "Time out 1435.")


@pytest.mark.parametrize("text", [FULL, later(what="commercial alarm")])
def test_a_page_adding_to_the_first_alert_sounds_at_any_age(tmp_path, text):
    rig, a = scene(tmp_path)                                          # the county: E60 alone
    rig.at(270)
    rig.poll()
    rig.page("p2", text, fresh=True)
    assert worse(rig, a)["label"].startswith("Up") and phone_title(rig, a).raised > 0


def test_a_page_naming_only_who_the_first_alert_named_is_silent(tmp_path):
    rig, a = scene(tmp_path)
    rig.at(270)
    rig.poll()
    rig.page("p2", later(what="commercial alarm", units="Engine 60, "), fresh=True)
    assert not worse(rig, a) and phone_title(rig, a).raised == 0


@pytest.mark.parametrize("what,kind", [("activated fire alarm", "Alarm"), ("smoke condition", "Investigation")])
def test_the_alert_says_what_the_page_said_it_is(tmp_path, what, kind):
    rig = Whole(tmp_path)
    rig.cad.auto.set_mode("60control", "test")
    a = feed_event(rig, "A1", "47 SAMPLEFORD AVE", ("E60",), typ="ALS")
    rig.at(1800)
    rig.poll()
    got = rig.page("p2", later(what=what), fresh=True)
    assert got["id"] == a
    title = phone_title(rig, a).title
    assert title.startswith(f"Update: {kind}") and title.endswith(" (ALS)")        # (never only the old type)


def test_a_type_corrected_later_is_the_one_that_counts(tmp_path):
    rig, a = scene(tmp_path)
    near = Page("48 Sampleford Avenue", rig.cad.clock(), family=FIRE)
    for typ, want in (("ALS", None), ("ALARM", Join(a, "near"))):
        with rig.cad.store.tx() as db:
            db.execute("UPDATE incidents SET type = ?, subtype = '' WHERE id = ?", (typ, a))
        assert page_call(near, rig.cad.sources.open_calls()) == want


def test_an_update_alone_makes_no_emergency(tmp_path):
    rig, a = scene(tmp_path)
    with rig.cad.store.tx() as db:
        db.execute("UPDATE incidents SET type = 'SERVICE', subtype = '', emergency = 0 WHERE id = ?", (a,))
    rig.at(270)
    rig.poll()
    rig.page("p2", later(), fresh=True)
    assert worse(rig, a)["label"].startswith("Update") and not rig.cad.store.incident(a)["emergency"]


# -- the split and the app: a tap or the radio answers the page, the console's hand holds (review, third round) ------------


def split_by_hand(hub, tmp_page_at=None, units=("E60",)):
    """A page at tmp_page_at brought `units` onto call a; the county now shows its own event b: the split, without the
    feed's part."""
    a = hub.cad.create({"type": "STRU", "address": "209 Example Ave", "operator": "x"})["id"]
    at = tmp_page_at or hub.clock.t
    hub.clock.t += 5
    hub.cad.store.assign(a, [hub.cad.store.one("SELECT id FROM units WHERE name = ?", (u,))["id"] for u in units],
                         "Paging · auto", by="page")

    def split():
        b = hub.cad.create({"type": "STRU", "address": "211 Example Ave", "operator": "x"})["id"]
        row = {"card_id": a, "into_id": a, "at": at, "page": json.dumps({"said": "211 Example Ave", "units": list(units)}),
               "rigs": json.dumps([hub.cad.store.one("SELECT id FROM units WHERE name = ?", (u,))["id"] for u in units])}
        hub.cad.auto.set_mode("60control", "test")
        hub.cad.sources.own_events = lambda iid: [row]

        def split_join(card, into, to, move=None):
            with hub.cad.store.tx() as db:
                move(db)

        hub.cad.sources.split_join = split_join
        hub.cad._split_joined(b)
        return b

    return a, split


def open_row(hub, unit="E60"):
    return hub.cad.store.one("SELECT a.* FROM assignments a JOIN units u ON u.id = a.unit_id WHERE u.name = ? AND "
                             "a.cleared_at IS NULL", (unit,))


@pytest.mark.parametrize("op,by", [("Ava Sample · app answer", APP), ("Ava Sample · app", APP), ("Radio · auto", "radio")])
def test_a_status_from_the_app_or_the_radio_goes_with_the_page(tmp_path, op, by):
    hub = All(tmp_path)
    a, split = split_by_hand(hub)
    status = hub.cad.store.lists.status_for("enroute")
    hub.cad.store.set_unit_status(open_row(hub)["unit_id"], status, op, by=by)
    was = open_row(hub)
    hub.clock.t += 30
    b = split()
    now = open_row(hub)
    assert was["incident_id"] == a and now["incident_id"] == b
    assert (now["dispatched_at"], now["enroute_at"]) == (was["dispatched_at"], was["enroute_at"])
    assert status_of(hub.cad, "E60") == status


def test_a_status_by_the_consoles_hand_holds_the_rig(tmp_path):
    hub = All(tmp_path)
    a, split = split_by_hand(hub)
    hub.cad.store.set_unit_status(open_row(hub)["unit_id"], hub.cad.store.lists.status_for("enroute"), "JD", by=PERSON)
    split()
    assert open_row(hub)["incident_id"] == a


def responding(hub, inc, who, **more):
    hub.seq += 1
    hub.r.set_response(who, PC, inc, {"status": "responding", "to": "scene", "seq": hub.seq, "age_s": 0,
                                      "rig": str(open_row(hub)["unit_id"]), **more})


def answered(hub, inc, who):
    return next((i for i in hub.r.responders(inc, who, PC)["items"] if i["person"]["id"] == who), None)


def test_an_answer_of_somebody_not_in_the_rig_goes_with_the_page_too(tmp_path):
    hub = All(tmp_path)
    hub.cad.responders = hub.service
    a, split = split_by_hand(hub)
    hub.clock.t += 10
    responding(hub, a, hub.cy)
    was = answered(hub, a, hub.cy)
    b = split()
    assert open_row(hub)["incident_id"] == b
    assert answered(hub, a, hub.cy) is None and answered(hub, b, hub.cy) == was        # at once, not at the next look
    hub.turn()
    hub.turn()
    assert open_row(hub)["incident_id"] == b and answered(hub, a, hub.cy) is None
    assert not hub.cad.store.q("SELECT 1 FROM assignments WHERE incident_id = ? AND cleared_at IS NULL", (a,))


def test_on_the_way_to_the_station_at_a_split_the_place_is_still_asked_for_and_arriving_counts(tmp_path):
    hub = All(tmp_path)
    hub.cad.responders = hub.service
    a, split = split_by_hand(hub)
    hub.yes(hub.cy, PC)
    hub.clock.t += 10
    responding(hub, a, hub.cy, to="station")
    hub.near_call(north=2000.0)
    b = split()
    mine = hub.f.my_rig(hub.cy, PC)
    assert mine["share"] and mine["phase"] == "on_way" and answered(hub, b, hub.cy)["to"] == "station"
    hub.clock.t += 60
    hub.near_call(north=5.0)
    hub.clock.t += 60
    hub.near_call(north=5.0)
    assert hub.f.my_rig(hub.cy, PC)["phase"] == "at_firehouse"
    hub.f.say(hub.cy, PC, False)
    assert answered(hub, b, hub.cy)["crew"] and answered(hub, a, hub.cy) is None


def test_the_new_calls_alert_comes_before_the_answers_move(tmp_path):
    hub = All(tmp_path)
    hub.cad.responders = hub.service
    a, split = split_by_hand(hub)
    told, on_page = [], hub.cad.auto.on_page
    hub.cad.auto.on_page = lambda *x, **k: (told.append("alert"), on_page(*x, **k))[1]
    hub.service.rigs_moved = lambda *x: told.append("answers")
    split()
    assert told == ["alert", "answers"]


def test_an_answer_that_named_the_old_call_before_the_page_keeps_the_rig_there(tmp_path):
    hub = All(tmp_path)
    hub.cad.responders = hub.service
    a, split = split_by_hand(hub, tmp_page_at=hub.clock.t + 3600)          # the tap is the older of the two
    hub.clock.t += 10
    responding(hub, a, hub.cy)
    split()
    hub.turn()
    assert open_row(hub)["incident_id"] == a and answered(hub, a, hub.cy)


def test_a_phone_in_the_rig_follows_the_split(tmp_path):
    hub = FollowHub(tmp_path)
    hub.cad.responders = ResponderService(hub.r, hub.cad, lambda: hub.mdb.may_write(), hub.log.append)
    hub.cad.follow = hub.f                                  # (as wire.py has it)
    inc = board_call(hub.cad, "E60")                              # as test_rig_follow's inside(), the page before her tap
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    a, at = inc["id"], hub.clock.t + 1
    hub.clock.t += 5
    hub.yes()
    hub.with_rig(inc)
    hub.at(3000.0)
    b = hub.cad.create({"type": "STRU", "address": "211 Example Ave", "operator": "x"})["id"]
    row = {"card_id": a, "into_id": a, "at": at, "page": json.dumps({"said": "211 Example Ave", "units": []}),
           "rigs": json.dumps([open_row(hub)["unit_id"]])}
    hub.cad.auto.set_mode("60control", "test")
    hub.cad.sources.own_events = lambda iid: [row]

    def split_join(card, into, to, move=None):
        with hub.cad.store.tx() as db:
            move(db)

    hub.cad.sources.split_join = split_join
    hub.clock.t += 60
    hub.cad._split_joined(b)
    hub.at(3100)
    hub.f.follow_rigs()
    assert open_row(hub)["incident_id"] == b and hub.mine()["phase"] == "in_rig"
    assert hub.listed({"id": a}) is None and hub.listed({"id": b})["rig"]["name"] == "E60"
    assert hub.listed({"id": b})["by_hub"]                              # in the rig: following, as ever


def test_a_guessed_times_mark_moves_with_the_rig(tmp_path):
    hub = All(tmp_path)
    a, split = split_by_hand(hub)
    with hub.cad.store.tx() as db:                                   # (#1672's tables, where they are)
        for table in ("auto_talking", "auto_onscene"):
            db.execute(f"CREATE TABLE IF NOT EXISTS {table} (assignment_id INTEGER PRIMARY KEY, incident_id INTEGER "
                       "NOT NULL, unit_id INTEGER NOT NULL, step_id INTEGER, traffic_id TEXT NOT NULL, prev TEXT NOT "
                       "NULL DEFAULT '', prev_at REAL, marked INTEGER NOT NULL DEFAULT 0)")
            db.execute(f"INSERT INTO {table} (assignment_id, incident_id, unit_id, step_id, traffic_id, marked) "
                       "VALUES (?, ?, ?, 1, 't1', 1)", (open_row(hub)["id"], a, open_row(hub)["unit_id"]))
    b = split()
    for table in ("auto_talking", "auto_onscene"):
        r = hub.cad.store.one(f"SELECT * FROM {table} WHERE incident_id = ?", (b,))
        assert (r["assignment_id"], r["incident_id"], r["marked"]) == (open_row(hub)["id"], b, 1)


@pytest.mark.parametrize("fails", [False, True])
def test_the_app_is_told_once_of_a_split_and_its_failure_undoes_nothing(tmp_path, fails):
    hub = All(tmp_path)
    hub.cad.responders = hub.service
    a, split = split_by_hand(hub)
    unit, told = open_row(hub)["unit_id"], []

    def rigs_moved(*x):
        told.append(x)
        if fails:
            raise OSError("disk")

    hub.service.rigs_moved = rigs_moved
    b = split()
    assert told == [(a, b, [unit])] and open_row(hub)["incident_id"] == b


# -- the old call keeps its own row (review of the split's half) ----------------------------------------------------------


@pytest.mark.parametrize("table", ["full_rigs", "app_units", "app_firmed", "app_left", "hand_rigs", "auto_talking"])
def test_the_old_calls_row_keeps_its_marks(tmp_path, table):
    hub = All(tmp_path)
    a, split = split_by_hand(hub)
    was = open_row(hub)["id"]
    with hub.cad.store.tx() as db:
        db.execute("CREATE TABLE IF NOT EXISTS auto_talking (assignment_id INTEGER PRIMARY KEY, incident_id INTEGER "
                   "NOT NULL, unit_id INTEGER NOT NULL, step_id INTEGER, traffic_id TEXT NOT NULL, prev TEXT NOT NULL "
                   "DEFAULT '', prev_at REAL, marked INTEGER NOT NULL DEFAULT 0)")
        extra = {"full_rigs": {"added_at": 1.0, "firm_at": 2.0}, "app_units": {"person": "3", "seq": 1, "added_at": 1.0},
                 "app_firmed": {"prev": "AV"}, "app_left": {}, "hand_rigs": {},
                 "auto_talking": {"incident_id": a, "unit_id": 1, "step_id": 1, "traffic_id": "t"}}[table]
        row = {"assignment_id": was, **extra}
        db.execute(f"DELETE FROM {table} WHERE assignment_id = ?", (was,))
        db.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    split()
    ids = {r["assignment_id"] for r in hub.cad.store.q(f"SELECT assignment_id FROM {table}")}
    assert {was, open_row(hub)["id"]} <= ids and open_row(hub)["id"] != was


@pytest.mark.parametrize("then,held", [("not_coming", False), ("responding", True)])
def test_only_the_last_answer_before_the_page_holds_the_rig(tmp_path, then, held):
    hub = All(tmp_path)
    hub.cad.responders = hub.service
    a, split = split_by_hand(hub, tmp_page_at=hub.clock.t + 3600)          # both answers older than the page
    hub.clock.t += 10
    responding(hub, a, hub.cy)
    hub.seq += 1
    said = {"status": then, "seq": hub.seq, "age_s": 0}
    if then == "responding":
        said.update(to="scene", rig=str(open_row(hub)["unit_id"]))
    hub.r.set_response(hub.cy, PC, a, said)
    b = split()
    assert open_row(hub)["incident_id"] == (a if held else b)


def test_a_tied_rig_takes_its_answer_through_a_split(tmp_path):
    hub = tied(tmp_path)
    inc = hub.cad.create({"type": "STRU", "address": "209 Example Ave", "operator": "x"})["id"]
    at = hub.clock.t + 1
    hub.clock.t += 5
    hub.cad.store.assign(inc, [hub.cad.store.one("SELECT id FROM units WHERE name = 'E60'")["id"]], "Paging · auto",
                         by="page")
    hub.with_rig({"id": inc}, who=hub.dee, phone=PD)
    place(hub)
    hub.f.follow_rigs()
    b = hub.cad.create({"type": "STRU", "address": "211 Example Ave", "operator": "x"})["id"]
    row = {"card_id": inc, "into_id": inc, "at": at, "page": json.dumps({"said": "211 Example Ave", "units": []}),
           "rigs": json.dumps([open_row(hub)["unit_id"]])}
    hub.cad.auto.set_mode("60control", "test")
    hub.cad.sources.own_events = lambda iid: [row]

    def split_join(card, into, to, move=None):
        with hub.cad.store.tx() as db:
            move(db)

    hub.cad.sources.split_join = split_join
    hub.clock.t += 60
    hub.cad._split_joined(b)
    hub.f.follow_rigs()
    assert open_row(hub)["incident_id"] == b
    assert answered(hub, b, hub.dee)["rig"]["name"] == "E60" and answered(hub, inc, hub.dee) is None


def test_a_tap_waiting_for_the_radio_is_dead_after_the_split(tmp_path):
    hub = All(tmp_path)
    hub.cad.responders, hub.cad.follow = hub.service, hub.f                # (as wire.py has them)
    a, split = split_by_hand(hub)
    post(hub.cad, action="set", key="on", value=True)
    hub.yes(hub.cy, PC)
    hub.heard = False                                                      # the rig's radio says nothing yet
    hub.clock.t += 10
    hub.with_rig({"id": a})
    hub.near_call()
    b = split()
    hub.clock.t += 20
    keyed(hub)                                                             # now it keys up
    hub.near_call()
    hub.clock.t += 10
    hub.turn()
    assert open_row(hub)["incident_id"] == b
    on_a = hub.cad.store.q("SELECT * FROM assignments WHERE incident_id = ? AND (cleared_at IS NULL OR enroute_at IS "
                           "NOT NULL OR onscene_at IS NOT NULL)", (a,))
    assert not on_a and open_row(hub)["enroute_at"] is None
    # nothing of the tap: the phone isn't taken for the rig's, and the old call has no word of the answer
    assert not hub.f.responders._rows("SELECT * FROM responder_follow")
    assert not [e for e in hub.cad.store.q("SELECT text FROM events WHERE incident_id = ?", (a,)) if "answered" in e["text"]]


def test_an_open_radio_question_stays_behind_at_a_split(tmp_path):
    """"Responding?" asked of a rig on the old call (#1672): the split closes that, and on the county's own event the
    radio judges the rig afresh."""
    hub = All(tmp_path)
    a, split = split_by_hand(hub)
    was = open_row(hub)
    with hub.cad.store.tx() as db:
        db.execute("INSERT INTO auto_talking (assignment_id, incident_id, unit_id, traffic_id) VALUES (?, ?, ?, 't')",
                   (was["id"], a, was["unit_id"]))
    split()
    assert not hub.cad.store.q("SELECT * FROM auto_talking WHERE assignment_id = ?", (open_row(hub)["id"],))


# -- what the page says is what sounds -----------------------------------------------------------------------------------

CALL = "Alarm · Commercial"


def heard(tmp_path, what, at, where="47 Sampleford Avenue", units="Ladder 31, "):
    """A page on the open commercial alarm: at 60 s the older rules may join it, at 1800 s only its place does."""
    rig, a = scene(tmp_path)
    rig.at(at)
    rig.poll()
    before = phone_title(rig, a).raised
    assert rig.page("p2", later(where, what=what, units=units), fresh=True)["id"] == a
    alert = phone_title(rig, a)
    return rig, a, alert, alert.raised > before


@pytest.mark.parametrize("at", [60, 1800])
@pytest.mark.parametrize("what, title, typ", [
    ("structure fire", "Upgrade: Structure fire", "STRU"),
    ("working fire", "Upgrade: Working fire", "STRU"),
    ("person not breathing", "Upgrade: Not breathing", "ALS"),
    ("gas leak", "Upgrade: Gas leak", "HAZARD"),
])
def test_a_worse_page_sounds_what_it_says_once(tmp_path, what, title, typ, at):
    rig, a, alert, sounded = heard(tmp_path, what, at)
    assert sounded and alert.title == title and worse(rig, a)["label"] == title
    assert rig.cad.store.incident(a)["type"] == typ
    assert len(rig.cad.store.q("SELECT DISTINCT at FROM incident_worse WHERE incident_id = ? AND told = 1", (a,))) == 1


@pytest.mark.parametrize("at", [60, 1800])
@pytest.mark.parametrize("what, says", [
    ("brush fire", "Brush fire"),
    ("an elevator emergency", "Elevator"),
    ("a person trapped in an elevator", "Person trapped, elevator"),   # (#1665: said, not "Upgrade")
    ("water condition", "Service"),
    ("medical emergency", "EMS assist"),
])
def test_another_kind_of_page_sounds_both_and_the_type_stays(tmp_path, what, says, at):
    rig, a, alert, sounded = heard(tmp_path, what, at)
    assert sounded and alert.title == f"Update: {says} ({CALL})" == worse(rig, a)["label"]
    assert rig.cad.store.incident(a)["type"] == "ALARM"


@pytest.mark.parametrize("what", ["commercial alarm", "a fire alarm", "blorp situation"])
def test_the_same_or_an_unread_kind_with_more_rigs_sounds_as_the_call(tmp_path, what):
    rig, a, alert, sounded = heard(tmp_path, what, 1800)
    assert sounded and alert.title == f"Update: {CALL}"


@pytest.mark.parametrize("at", [60, 1800])
def test_the_page_said_again_is_no_second_alert(tmp_path, at):
    rig, a, alert, _ = heard(tmp_path, "brush fire", at)
    rig.at(at + 20)
    rig.page("p3", later(what="brush fire"))                  # (the monitor hears it as the same page going on)
    assert phone_title(rig, a).raised == alert.raised


@pytest.mark.parametrize("at", [60, 1800])
@pytest.mark.parametrize("text, title", [
    ("upgrade of your last alarm, brush fire", f"Upgrade: Brush fire ({CALL})"),
    ("upgrade your last alarm, person trapped in an elevator", f"Upgrade: Person trapped, elevator ({CALL})"),
    ("full department response to your last alarm", "Upgrade: full department response"),
    ("upgrade your last alarm to a structure fire", "Upgrade, structure fire"),
])
def test_the_last_alarm_upgraded_says_what_the_page_says(tmp_path, text, title, at):
    rig, a = scene(tmp_path)
    rig.at(at)
    rig.poll()
    got = rig.page("p2", f"Port Chester Fire Department, {text}. Time out 1500.", fresh=True)
    assert got["id"] == a and phone_title(rig, a).title == title


# -- a page that would join silently -------------------------------------------------------------------------------------

PLAZA = "12 SAMPLE RD PORT_CHESTER : @SAMPLE PLAZA"


@pytest.mark.parametrize("where, said, ago", [("@SAMPLE PLAZA PORT_CHESTER", "at the Sample Plaza", 0),
                                              (PLAZA, "at the Sample Plaza", 0),
                                              ("12 SAMPLE RD PORT_CHESTER", "12 Sample Road", 8 * 60),
                                              ("12 SAMPLE RD PORT_CHESTER", "12 Sample Road", 0)])
@pytest.mark.parametrize("what, units, title", [
    ("a fire alarm", "Engine 62", None),                                            # nothing the first alert didn't say
    ("a fire alarm", "Engine 63", f"Update: {CALL}"),                               # a rig that isn't on the call
    ("a structure fire", "Engine 62", "Structure fire"),                            # worse
    ("a brush fire", "Engine 63", f"Update: Brush fire ({CALL})"),                  # ... and of another kind
    ("an elevator emergency", "Engine 63", f"Update: Elevator ({CALL})"),
    ("a person trapped", "Engine 62", f"Update: Person trapped ({CALL})"),           # somebody trapped always sounds
    ("a person trapped in an elevator", "Engine 62", f"Update: Person trapped, elevator ({CALL})"),
    ("a person trapped behind a door", "Engine 63", f"Update: Person trapped ({CALL})"),
    ("a fire alarm, nobody trapped", "Engine 62", None),
])
def test_a_page_soon_after_the_call_sounds_for_news(tmp_path, gaz, where, said, ago, what, units, title):  # noqa: F811
    rig = Call(gaz, "60control")
    rig.at(0)
    on = rig.report("A1", County(where, "ALARM/COMM", ("E62", "E64"), ago=ago))
    rig.at(40)
    got = rig.report("B1", Said(f"Port Chester Fire Department, {units}, respond to {what}, {said}."))
    assert got() == on()
    alert = phone_title(rig, on())
    assert bool(alert.raised) == (title is not None)
    assert title is None or alert.title.split(": ", 1)[-1] == title.split(": ", 1)[-1]   # ("Now:" or "Upgrade:")


# -- somebody trapped ----------------------------------------------------------------------------------------------------

TRAPPED, LIFT = f"Update: Person trapped ({CALL})", f"Update: Person trapped, elevator ({CALL})"


@pytest.mark.parametrize("at, units", [(60, "Engine 60, "), (60, "Ladder 31, "), (1800, "Engine 60, ")])
@pytest.mark.parametrize("what, title", [
    ("a person trapped", TRAPPED),
    ("a person trapped in an elevator", LIFT),
    ("a person trapped behind a door", TRAPPED),
    ("people stuck in the elevator", LIFT),
    ("stuck in an elevator", LIFT),
    ("a child stuck behind a door", TRAPPED),
    ("report of an entrapment", TRAPPED),
])
def test_somebody_trapped_is_said_with_the_call_and_sounds_once(tmp_path, what, title, at, units):
    rig, a, alert, sounded = heard(tmp_path, what, at, units=units)
    assert sounded and alert.title == title == worse(rig, a)["label"]
    assert rig.cad.store.incident(a)["type"] == "ALARM"
    rig.at(at + 20)
    rig.page("p2", later(what=f"{what}, {what}", units=units))           # a second reading
    rig.at(at + 40)
    rig.page("p3", later(what=what, units=units))                        # said again
    assert phone_title(rig, a).raised == alert.raised
    assert len([x for x in lines(rig, a) if x.startswith("Updated ")]) == 1


@pytest.mark.parametrize("at", [60, 1800])
@pytest.mark.parametrize("what", ["nobody trapped", "no one stuck", "no one is stuck in the elevator", "no entrapment",
                                  "a cat stuck in an elevator", "the elevator is stuck"])
def test_words_that_deny_it_or_mean_no_person_are_not_said(tmp_path, what, at):
    rig, a, alert, _ = heard(tmp_path, what, at)
    assert "trapped" not in alert.title.lower()


@pytest.mark.parametrize("at", [60, 1800])
@pytest.mark.parametrize("what, title", [
    ("person not breathing, a person trapped behind a door", "Upgrade: Not breathing, person trapped"),
    ("a person trapped in a vehicle", "Upgrade: People trapped"),        # (worse.py's own, as before)
])
def test_trapped_beside_something_worse(tmp_path, what, title, at):
    rig, a, alert, sounded = heard(tmp_path, what, at)
    assert sounded and alert.title == title == worse(rig, a)["label"]


@pytest.mark.parametrize("text, title", [
    ("upgrade your last alarm, person trapped", f"Upgrade: Person trapped ({CALL})"),
    ("full department response to your last alarm, a person trapped",
     f"Upgrade: full department response, person trapped ({CALL})"),
])
def test_trapped_said_by_an_upgrade_soon_after_another(tmp_path, text, title):
    rig, a = scene(tmp_path)
    rig.at(1800)
    rig.poll()
    rig.page("p2", "Port Chester Fire Department, upgrade of your last alarm. Time out 1500.", fresh=True)
    before = phone_title(rig, a).raised
    rig.at(1900)
    rig.page("p3", f"Port Chester Fire Department, {text}. Time out 1500.", fresh=True)
    assert phone_title(rig, a).raised > before and phone_title(rig, a).title == title


def test_pcfd_dispatching_says_nothing_more(tmp_path):
    rig, a = scene(tmp_path, "pcfd")
    rig.at(1800)
    rig.poll()
    rig.page("p2", later(what="a person trapped in an elevator"), fresh=True)
    assert "trapped" not in phone_title(rig, a).title.lower() and worse(rig, a) is None


# -- review of fc26a9d5 --------------------------------------------------------------------------------------------------


def test_own_event_takes_only_the_pages_own_kind_of_call():
    old, ems = call(1), frozenset({"ems"})
    assert not own_event(page(), old, call(2, disp=1850.0, family=ems))
    assert not own_event(page(), old, call(2, disp=1850.0, family=frozenset()))
    assert not own_event(page(family=frozenset()), old, call(2, disp=1850.0))
    assert not own_event(page(units=("E60",), family=frozenset()), old, call(2, disp=1850.0, family=frozenset()))


def then_the_county(rig, a, typ, at=1900, units=()):
    rig.at(at)
    rig.poll()
    b = feed_event(rig, "B1", "47 SAMPLEFORD AVE", units, typ=typ, dt=at - 40)
    assert b != a
    return b


def not_split(rig, a, b, had):
    assert rigs(rig, a) == had and "L31" not in rigs(rig, b)
    assert rig.cad.store.one("SELECT split_into FROM page_joins")["split_into"] is None
    assert not any("has its own event" in x for x in lines(rig, a))


@pytest.mark.parametrize("what", ["water condition", "heavy smoke showing, upgrade to a structure fire"])
@pytest.mark.parametrize("typ", ["ALS", "NOTIF/WATER", "SOMETHING ODD"])
def test_no_split_into_another_kind_of_event_or_a_notice(tmp_path, typ, what):
    rig = Whole(tmp_path)
    rig.cad.auto.set_mode("60control", "test")
    a = feed_event(rig, "A1", "47 SAMPLEFORD AVE", ("E60",), typ="STRU" if "fire" in what else "ALARM/COMM")
    rig.at(400)
    rig.poll()
    assert rig.page("p2", later(what=what), fresh=True)["id"] == a
    had, was = rigs(rig, a), (rig.cad.store.incident(a)["type"], worse(rig, a))
    b = then_the_county(rig, a, typ, at=480)
    not_split(rig, a, b, had)
    assert (rig.cad.store.incident(a)["type"], worse(rig, a)) == was


@pytest.mark.parametrize("what, readings", [
    ("structure fire, one person trapped", 1), ("person stuck in the elevator", 1), ("gas leak", 1),
    ("one person trapped", 1), ("person not breathing", 1),
    ("structure fire, one person trapped", 2), ("person stuck in the elevator", 2), ("one person trapped", 2),
])                                                   # (a second reading announces only somebody trapped)
def test_a_page_that_said_something_worse_is_never_split_off(tmp_path, what, readings):
    rig, a = scene(tmp_path)
    rig.at(1800)
    rig.poll()
    rig.page("p2", later(what=what if readings == 1 else "commercial alarm"), fresh=True)
    if readings == 2:
        rig.page("p2", later(what=what))
    had, was = rigs(rig, a), (rig.cad.store.incident(a)["type"], worse(rig, a), phone_title(rig, a).title)
    assert was[1]
    b = then_the_county(rig, a, "ALARM/COMM")
    not_split(rig, a, b, had)
    assert (rig.cad.store.incident(a)["type"], worse(rig, a), phone_title(rig, a).title) == was
    alert = phone_title(rig, b)
    assert not alert.told_only and not alert.merged_into and alert.title == CALL


def test_a_rig_the_county_lists_on_the_second_event_goes_by_the_countys_own_rule(tmp_path):
    rig, a = scene(tmp_path)
    rig.at(1800)
    rig.poll()
    rig.page("p2", later(what="one person trapped"), fresh=True)
    b = then_the_county(rig, a, "ALARM/COMM", units=("L31",))
    # (not the split's move: the county's own rule for a rig already on another of its calls)
    assert any(x.startswith("L31 on ") and x.endswith(": not moved") for x in lines(rig, b))
    assert "L31" in rigs(rig, a) and worse(rig, a)


@pytest.mark.parametrize("at", [60, 1800])
@pytest.mark.parametrize("what", [
    "no one was trapped", "nobody was trapped", "nobody appears to be trapped", "no persons trapped",
    "no patients were trapped", "no residents trapped", "no children were trapped", "no passengers trapped",
    "extrication not required", "the passenger has been extricated", "smoke trapped in the attic",
    "no injuries or entrapment",
])
def test_more_words_for_nobody(tmp_path, what, at):
    rig, a, alert, _ = heard(tmp_path, what, at)
    assert "person trapped" not in alert.title.lower()


@pytest.mark.parametrize("what", [
    "unknown if anyone is trapped", "possibly trapped", "one person trapped, no other injuries",
    "nobody trapped on one, one trapped on two", "heavy smoke, trapped occupant", "the driver has not been extricated",
    "the driver is being extricated",
])
def test_in_doubt_somebody_is_trapped(what):
    assert worse_mod.somebody_trapped(f"Port Chester Fire Department, Ladder 31, 47 Sampleford Avenue, {what}.")


@pytest.mark.parametrize("what, title", [("a person trapped", "Person trapped"),
                                         ("a person trapped in an elevator", "Person trapped, elevator")])
def test_the_page_toned_again_later_keeps_the_words(tmp_path, what, title):
    rig, a, alert, _ = heard(tmp_path, what, 1800)
    rig.at(3000)
    rig.poll()
    rig.page("p3", later(what=what), fresh=True)
    assert phone_title(rig, a).title == f"Update: {title} ({CALL})"


@pytest.mark.parametrize("at", [60, 1800])
@pytest.mark.parametrize("number", ["147", "40", "45"])
@pytest.mark.parametrize("what", ["structure fire", "commercial alarm, one person trapped",
                                  "commercial alarm, person not breathing"])   # (its kind: joins at another number)
def test_a_worse_page_at_another_number_shows_both_addresses(tmp_path, what, number, at):
    rig, a = scene(tmp_path)
    rig.at(at)
    rig.poll()
    assert rig.page("p2", later(f"{number} Sampleford Avenue", what=what, units="Engine 60, "), fresh=True)["id"] == a
    alert = phone_title(rig, a)
    assert "47 Sampleford Ave" in alert.body and f"{number} Sampleford" in alert.body
    assert f"Page says {number} Sampleford" in alert.title


@pytest.mark.parametrize("what", [
    "negative, children trapped", "no injuries and one trapped", "heavy smoke trapped occupant",
    "overcome by fumes trapped in the basement", "not known, residents trapped", "no patients, one trapped",
    "one has been extricated, one still trapped", "no, trapped in the basement", "nobody, trapped occupant",
    "extrication not required on one side, one pinned", "negative, trapped",
])
def test_anything_but_the_whole_phrases_counts(what):
    assert worse_mod.somebody_trapped(f"Port Chester Fire Department, Ladder 31, 47 Sampleford Avenue, {what}.")


@pytest.mark.parametrize("what", [
    "nobody trapped", "no one stuck", "no entrapment", "no occupant is trapped", "no drivers were entrapped",
    "no injuries or entrapment", "extrication is not needed", "driver has been extricated",
    "occupants have been extricated", "smoke trapped in the void", "a cat trapped in a wall",
])
def test_the_whole_phrases_that_deny_it(what):
    assert not worse_mod.somebody_trapped(f"Port Chester Fire Department, Ladder 31, 47 Sampleford Avenue, {what}.")


FULL_PAGE = ("Port Chester Fire Department, a full department response, 47 Sampleford Avenue, commercial alarm. "
             "Time out 1500.")


@pytest.mark.parametrize("at", [270, 1800])
def test_a_full_department_page_is_never_split_off(tmp_path, at):
    rig, a = scene(tmp_path)
    rig.at(at)
    rig.poll()
    assert rig.page("p2", FULL_PAGE, fresh=True)["id"] == a
    had = rigs(rig, a)
    b = then_the_county(rig, a, "ALARM/COMM", at=at + 100)
    assert rigs(rig, a) == had and not rigs(rig, b) - had
    assert rig.cad.store.one("SELECT split_into FROM page_joins")["split_into"] is None


@pytest.mark.parametrize("what", ["structure fire", "commercial alarm, one person trapped"])
def test_undoing_what_the_page_said_lets_the_countys_event_take_it(tmp_path, what):
    rig, a = scene(tmp_path)
    rig.at(1800)
    rig.poll()
    rig.page("p2", later(what=what), fresh=True)
    for s in [s for s in state_inc(rig, a)["auto"]["steps"] if s["kind"] == "worse"]:
        rig.cad.auto_undo(a, {"step": s["id"], "operator": "JD"})
    rig.cad.from_monitor(rig.monitor.incidents[-1])                     # read again: the mark stays gone
    then_the_county(rig, a, "ALARM/COMM")
    assert rig.cad.store.one("SELECT split_into FROM page_joins")["split_into"] is not None


def test_only_the_pages_own_announcement_keeps_it_here(tmp_path, monkeypatch):
    """The county's "worse", written while the page is being put on the call, is not the page's."""
    rig, a = scene(tmp_path)
    real = rig.cad._page_worse

    def meanwhile(iid, inc, f, card=None):
        real(iid, inc, f, card=card)
        with rig.cad.store.tx() as db:
            db.execute("INSERT OR REPLACE INTO incident_worse (incident_id, step, at, label, told) VALUES "
                       "(?, 'gas', ?, 'Gas leak', 1)", (iid, rig.clock.t))

    monkeypatch.setattr(rig.cad, "_page_worse", meanwhile)
    rig.at(1800)
    rig.poll()
    rig.page("p2", later(what="commercial alarm"), fresh=True)
    then_the_county(rig, a, "ALARM/COMM")
    assert rig.cad.store.one("SELECT split_into FROM page_joins")["split_into"] is not None
