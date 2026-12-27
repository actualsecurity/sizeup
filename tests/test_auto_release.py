"""Our units released, and the call closed, by themselves (sizeup/cad/autorelease.py, #1385): from the radio, the county's
updates and 60 Control's words. Invented data only: a scripted feed, made-up places, talkgroups and words."""

from __future__ import annotations

import pytest

from sizeup.cad.automode import AutoDispatch
from sizeup.cad.store import CadError
from tests.test_dispatch_modes_review import _two_feeds
from tests.test_early_accept import OURS, accept_first, county, on_call, release, restart
from tests.test_full_department import R, two_towns
from tests.test_incident_sources import T0
from tests.test_mutual_aid_page import ASK, ENGINES, LOST, our_page
from tests.test_opchannel import ROWS, TG31, TG32

pytestmark = pytest.mark.hand_dispatch_gate
MA = "RETURN ALL MA COMPANIES"
SENT_BACK = "All mutual aid companies respond to Sample Road. Go back in service."
WHO = {"operator": "Lt. Test"}


@pytest.fixture
def rig(tmp_path):
    r = R(tmp_path)
    r.cad.source_rows = lambda: ROWS
    return r


def wait(rig, s: float, step: float = 10.0) -> None:
    """The sources' ticker runs on, and the feed's polls."""
    end = rig.clock.t + s
    while rig.clock.t < end:
        rig.clock.t = min(end, rig.clock.t + step)
        rig.poll()
        rig.tick()


def says(rig, tid, dt, text, tg=307, rig_="", control=False):
    """One transmission; its text comes after it, as speech-to-text's does."""
    rig.radio(tid, T0 + dt, "", tg=tg, source="Fire/EMS 15" if tg == 307 else f"TG {tg}", rig=rig_, unit=rig_)
    rig.cad.store.db.execute("UPDATE radio_traffic SET text = ?, dispatcher = ? WHERE id = ?", (text, int(control), tid))
    rig.cad._on_text(tid)
    rig.tick()


def control(rig, tid, dt, text, tg=307):
    says(rig, tid, dt, text, tg, control=True)


def status(rig, iid):
    return rig.cad.store.incident(iid)["status"]


def steps(rig, iid, kind=None, unit=None):
    return [s for s in rig.cad.full(iid)["auto"]["steps"] if (kind is None or s["kind"] == kind)
            and (unit is None or s["unit"] == unit)]


def undo(rig, iid, s):
    return rig.cad.auto_undo(iid, {"step": s["id"], **WHO})


def by_hand(rig, name, st="AV"):
    rig.cad.unit_status(rig.uid(name), {"status": st, **WHO})


def ma_call(rig, units=OURS, kind="MA/FIRE", **kw) -> int:
    iid = accept_first(rig)
    county(rig, units=(*units, "E9901"), kind=kind, **kw)
    assert rig.iid() == iid
    return iid


def own_call(rig, units=("R40", "E60")) -> int:
    rig.county(units=units, kind="ALARM/COMM")
    return rig.iid()


# -- the call as it went --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("restarts", [False, True])
def test_the_whole_call_by_itself(rig, restarts):
    """Accepted before the county's report, R40 added by hand a second after it, sent back on the call's channel, heard
    returning, off the county's list, closed."""
    again = (lambda: restart(rig)) if restarts else (lambda: None)
    iid = ma_call(rig)
    rig.at(71)
    rig.cad.attach(iid, {"unit_ids": [rig.uid("R40")], "status": "RS", **WHO})
    rig.cad.opchan.assign(iid, TG31, "manual", T0, operator="Lt. Test")
    again()
    rig.at(200)
    rig.change_(unit_times={"2393": {"on_location": T0 + 190}})
    again()
    control(rig, "4031-1-call_1-t0", 600, SENT_BACK, tg=TG31)
    assert on_call(rig, iid) == ["2393"] and rig.status("R40") == "AV"      # not there yet: off; on location: asked
    assert release(rig, iid)["units"] == ["2393"]
    control(rig, "4031-2-call_2-t0", 610, SENT_BACK, tg=TG31)                # said twice
    again()
    says(rig, "4031-3-call_3-t0", 660, "2393, Rescue 40 returning.", tg=TG31, rig_="2393")
    assert on_call(rig, iid) == [] and rig.status("2393") == "AV" and release(rig, iid) is None
    rig.at(690)
    rig.change_(units=("E9901",), comments=((T0 + 680, MA),))
    again()
    wait(rig, 60)
    assert status(rig, iid) == "active"                                     # not "pending (no units)" meanwhile
    rig.cad.settle_unstaffed()
    assert status(rig, iid) == "active"
    again()
    wait(rig, 240)                                                          # sure at the next poll, and two minutes
    inc = rig.cad.full(iid)
    assert inc["status"] == "closed" and inc["disposition"] == "COMPLETE"
    assert [s["source"] for s in steps(rig, iid, "close")] == ["units"]
    freed = {s["unit"]: s["source"] for s in steps(rig, iid, "status") if s["status"] == "AV"}
    assert freed == {"R40": "radio", "2393": "radio"}
    undo(rig, iid, steps(rig, iid, "close")[0])
    assert status(rig, iid) == "pending"
    wait(rig, 900)
    assert status(rig, iid) == "pending"                                    # a person's from then on


# -- released ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("arrived", ["onscene", "staging"])
def test_a_comment_releases_only_the_rigs_that_have_not_arrived(rig, arrived):
    iid = ma_call(rig)
    rig.at(100)
    if arrived == "onscene":
        rig.change_(unit_times={"2393": {"on_location": T0 + 95}})
    else:
        by_hand(rig, "2393", rig.cad.auto._code("staging"))
    rig.at(300)
    rig.change_(comments=((T0 + 290, MA),))
    assert on_call(rig, iid) == ["2393"] and release(rig, iid)["units"] == ["2393"]
    s = steps(rig, iid, "status", "R40")[-1]
    assert s["source"] == "county" and "mutual aid returned" in s["text"]
    undo(rig, iid, s)
    assert "R40" in on_call(rig, iid) and rig.status("R40") == "DP"
    rig.at(330)
    rig.change_(units=(*OURS, "E9901", "E9902"))                            # the same comment again: never
    assert "R40" in on_call(rig, iid)
    rig.at(400)
    rig.change_(comments=((T0 + 290, MA), (T0 + 390, "MA CO'S RETURNED")))   # said again after the undo: newer
    assert on_call(rig, iid) == ["2393"]


def test_a_rig_a_person_sent_again_after_the_words_stays(rig):
    iid = ma_call(rig)
    rig.at(300)
    rig.change_(comments=((T0 + 290, MA),))
    assert on_call(rig, iid) == []
    rig.at(320)
    rig.cad.return_unit(iid, {"unit_id": rig.uid("R40"), "status": "RS", **WHO})
    rig.at(350)
    rig.change_(units=(*OURS, "E9902"))
    wait(rig, 300)
    assert on_call(rig, iid) == ["R40"] and status(rig, iid) == "active"
    says(rig, "307-9-call_9-t0", 700, "Rescue 40 returning", rig_="R40")     # its own later word does
    assert on_call(rig, iid) == []


def test_one_rig_returning_leaves_the_other_and_the_call(rig):
    iid = ma_call(rig)
    says(rig, "307-1-call_1-t0", 200, "Rescue 40 returning", rig_="R40")
    assert on_call(rig, iid) == ["2393"]
    wait(rig, 1500)
    assert on_call(rig, iid) == ["2393"] and status(rig, iid) == "active"


@pytest.mark.parametrize("text", ["Rescue 40 returning to the scene", "Rescue 40 returning to 412 Sample Road",
                                  "Rescue 40 available to respond", "Rescue 40 available if needed",
                                  "Rescue 40, you can go back in service when you're clear"])
def test_words_that_free_nobody(rig, text):
    iid = ma_call(rig)
    says(rig, "307-1-call_1-t0", 200, text, rig_="" if "you" in text else "R40", control="you" in text)
    assert "R40" in on_call(rig, iid)


@pytest.mark.parametrize("text", ["Rescue 40, you can go back in service.", "Rescue 40. You can go back in service.",
                                  "Rescue 40, return to quarters, 1412."])
def test_60_control_clears_one_by_name_also_a_persons(rig, text):
    iid = ma_call(rig)
    by_hand(rig, "R40", "OL")
    control(rig, "307-1-call_1-t0", 200, text)
    assert on_call(rig, iid) == ["2393"] and steps(rig, iid, "status", "R40")[-1]["source"] == "radio"
    undo(rig, iid, steps(rig, iid, "status", "R40")[-1])
    assert "R40" in on_call(rig, iid) and rig.status("R40") == "OL"


@pytest.mark.parametrize("who,freed,asked", [("2393", ["2393", "R40"], []), ("", ["R40"], ["2393"]), ("R40", ["R40"], [])])
def test_2393_rescue_40_returning(rig, who, freed, asked):
    iid = ma_call(rig)
    says(rig, "307-1-call_1-t0", 200, "2393, Rescue 40 returning.", rig_=who)
    assert on_call(rig, iid) == sorted({*OURS} - {*freed})
    assert [h["unit"] for h in rig.cad.hints.active()] == asked


def test_status_words_count_on_the_calls_own_channel_only(rig):
    iid = ma_call(rig)
    says(rig, "4031-1-call_1-t0", 100, "Rescue 40 returning", tg=TG31, rig_="R40")
    assert "R40" in on_call(rig, iid)                                       # not linked to the call
    rig.cad.opchan.assign(iid, TG31, "manual", T0 + 110, operator="Lt. Test")
    says(rig, "4032-1-call_1-t0", 120, "Rescue 40 returning", tg=TG32, rig_="R40")
    assert "R40" in on_call(rig, iid)
    says(rig, "4031-2-call_2-t0", 130, "Engine 60 returning", tg=TG31, rig_="E60")
    assert rig.cad.hints.active() == []                                     # not on that call
    says(rig, "4031-3-call_3-t0", 200, "Rescue 40 returning", tg=TG31, rig_="R40")
    assert on_call(rig, iid) == ["2393"]


def test_60_control_sending_back_another_towns_mutual_aid(rig):
    iid = ma_call(rig)
    elsewhere = "All mutual aid companies responding to Elsewhere Avenue, go back in service."
    control(rig, "307-1-call_1-t0", 200, elsewhere)
    assert on_call(rig, iid) == sorted(OURS) and release(rig, iid) is None
    rig.cad.opchan.assign(iid, TG31, "manual", T0 + 110, operator="Lt. Test")
    control(rig, "4031-1-call_1-t0", 220, elsewhere, tg=TG31)               # on its own channel: asked
    assert on_call(rig, iid) == sorted(OURS)
    wait(rig, 900)
    assert on_call(rig, iid) == sorted(OURS) and status(rig, iid) == "active"


def test_no_street_on_our_own_channel_is_asked(rig):
    iid = ma_call(rig)
    control(rig, "307-1-call_1-t0", 200, "All mutual aid companies, go back in service.")
    assert on_call(rig, iid) == sorted(OURS) and release(rig, iid)["units"] == ["R40", "2393"]


# -- the county's list ------------------------------------------------------------------------------------------------


def test_off_the_list_twice_is_released_once_is_not(rig):
    iid = ma_call(rig)
    by_hand(rig, "R40", "RS")                                               # a person's: a later release still counts
    rig.at(300)
    rig.change_(units=("2393", "E9901"))
    assert "R40" in on_call(rig, iid)
    rig.at(310)
    rig.poll()
    assert "R40" in on_call(rig, iid)
    rig.at(331)
    rig.change_(units=("2393", "E9901", "E9902"))                           # the next report: still off
    assert on_call(rig, iid) == ["2393"]
    s = steps(rig, iid, "status", "R40")[-1]
    assert (s["source"], s["text"]) == ("county", "R40 available: no longer listed")
    assert s["at"] == T0 + 300
    undo(rig, iid, s)
    rig.at(400)
    rig.change_(units=("2393", "E9901"))
    rig.at(500)
    rig.change_(units=("2393", "E9901", "E9902"))
    assert "R40" in on_call(rig, iid)                                       # the undone release never comes back


def test_an_unchanged_list_is_confirmed_by_a_later_good_poll(rig):
    iid = ma_call(rig)
    rig.at(300)
    rig.change_(units=("2393", "E9901"))
    rig.feed.outage(raise_=True)                                            # nothing for some minutes: nobody off
    for dt in range(330, 700, 30):
        rig.at(dt)
        rig.poll()
    assert "R40" in on_call(rig, iid)
    rig.feed.recover()
    rig.at(730)
    rig.poll()
    assert on_call(rig, iid) == ["2393"]


def test_a_feed_that_briefly_lists_no_units_takes_nobody_off(rig):
    iid = ma_call(rig)
    for dt in (300, 330, 360, 480, 600):
        rig.at(dt)
        rig.change_(units=()) if dt == 300 else rig.poll()
    assert on_call(rig, iid) == sorted(OURS)
    rig.at(630)
    rig.change_(units=("E9901",))
    rig.at(640)
    rig.change_(units=(*OURS, "E9901"))                                     # back within the half minute
    wait(rig, 300)
    rig.poll()
    assert on_call(rig, iid) == sorted(OURS)


def test_what_a_person_did_after_it_went_off_the_list_stays(rig):
    iid = ma_call(rig)
    rig.at(300)
    rig.change_(units=("2393", "E9901"))
    rig.at(310)
    by_hand(rig, "R40", "OL")
    for dt in (340, 470, 600):
        rig.at(dt)
        rig.poll()
    assert "R40" in on_call(rig, iid)


def test_a_unit_another_live_feed_lists_stays(rig):
    mirror = _two_feeds(rig)
    iid = own_call(rig)
    rig.at(10)
    mirror.put("M1", type="ALARM/COMM", location="412 Sample Road", units=("R40", "E60"), times={"dispatched": T0})
    rig.poll()
    rig.at(100)
    rig.change_(units=("E60",))
    rig.at(240)
    rig.poll()
    assert on_call(rig, iid) == ["E60", "R40"]


def test_listed_again_after_an_automatic_release_it_goes_back_on(rig):
    iid = ma_call(rig)
    rig.at(300)
    rig.change_(units=("2393", "E9901"))
    rig.at(330)
    rig.change_(units=("2393", "E9901", "E9902"))
    assert on_call(rig, iid) == ["2393"]
    rig.at(400)
    rig.change_(units=(*OURS, "E9901"))
    assert on_call(rig, iid) == sorted(OURS)


def test_the_countys_in_service_frees_a_persons_unit_only_when_newer(rig):
    iid = own_call(rig)
    rig.at(100)
    by_hand(rig, "R40", "OL")
    rig.at(200)
    rig.change_(unit_times={"R40": {"in_service": T0 + 90}})                # older than the person's
    assert on_call(rig, iid) == ["E60", "R40"]
    rig.at(300)
    rig.change_(unit_times={"R40": {"in_service": T0 + 290}})
    assert on_call(rig, iid) == ["E60"]
    rig.at(320)
    rig.change_(unit_times={"R40": {"in_service": T0 + 290}, "E60": {"responding": T0 + 310}})
    assert on_call(rig, iid) == ["E60"]


# -- closed -----------------------------------------------------------------------------------------------------------


def test_mutual_aid_cleared_by_hand_closes_after_two_minutes(rig):
    iid = ma_call(rig)
    rig.at(300)
    by_hand(rig, "R40")
    by_hand(rig, "2393")
    gone(rig, 310)
    wait(rig, 110)
    assert status(rig, iid) == "active"
    wait(rig, 20)
    assert status(rig, iid) == "closed"


def test_a_unit_put_back_on_within_two_minutes_stops_the_close(rig):
    iid = ma_call(rig, units=("R40",))
    rig.at(300)
    by_hand(rig, "R40")
    wait(rig, 100)
    rig.cad.return_unit(iid, {"unit_id": rig.uid("R40"), "status": "RS", **WHO})
    wait(rig, 600)
    assert status(rig, iid) == "active"


def test_our_own_call_closes_at_the_countys_in_service_with_a_persons_units(rig):
    iid = own_call(rig)
    rig.at(100)
    by_hand(rig, "R40", "OL")
    rig.at(500)
    rig.change_(times={"in_service": T0 + 490})
    assert status(rig, iid) == "closed" and steps(rig, iid, "close")[0]["source"] == "county"
    undo(rig, iid, steps(rig, iid, "close")[0])
    assert status(rig, iid) == "active" and on_call(rig, iid) == ["E60", "R40"] and rig.status("R40") == "OL"


def freed_by_radio(rig, units=("R40", "E60")):
    for i, n in enumerate(units):
        says(rig, f"307-f{i}-call_f{i}-t0", 300 + i, {"R40": "Rescue 40", "E60": "Engine 60"}[n] + " returning", rig_=n)


def test_our_own_call_ten_minutes_after_the_radio_freed_the_last(rig):
    iid = own_call(rig)
    freed_by_radio(rig)
    assert on_call(rig, iid) == []
    rig.at(310)
    rig.change_(unit_times={n: {"in_service": T0 + 305} for n in ("R40", "E60")})      # the county has them back too
    wait(rig, 390)
    rig.cad.settle_unstaffed()
    says(rig, "307-t-call_t-t0", 710, "60 Control, status at 412 Sample Road", control=False)   # the call is spoken of
    assert "307-t-call_t-t0" in rig.links(iid)
    wait(rig, 590)
    assert status(rig, iid) in ("pending", "active")
    wait(rig, 30)
    assert status(rig, iid) == "closed"


def test_our_own_call_last_cleared_by_hand_is_asked(rig):
    iid = own_call(rig)
    freed_by_radio(rig, ("R40",))
    rig.at(320)
    by_hand(rig, "E60")
    wait(rig, 1200)
    assert status(rig, iid) in ("pending", "active")
    ask = rig.cad.full(iid)["auto"]["close_pending"]
    assert ask["text"].startswith("All units back") and ask["source"] == "units"
    assert len(steps(rig, iid, "close?")) == 1
    rig.cad.return_unit(iid, {"unit_id": rig.uid("E60"), "status": "RS", **WHO})
    assert rig.cad.full(iid)["auto"]["close_pending"] is None               # a unit on it: no question


def test_an_outside_unit_on_our_own_call_keeps_it_open(rig):
    rig.cad.outside._county = ({"E9901": "Sampleville FD"}, {})
    iid = own_call(rig, units=("R40", "E60", "E9901"))
    freed_by_radio(rig)
    wait(rig, 1500)
    assert status(rig, iid) in ("pending", "active") and steps(rig, iid, "close?") == []


@pytest.mark.parametrize("why", ["reopened", "possibly", "pcfd", "none of ours", "undone dispatch", "paged again",
                                 "notice", "a unit it lists isn't here"])
def test_never_closed_by_the_timer(rig, why):
    iid = ma_call(rig, units=() if why == "none of ours" else ("R40",))
    rig.at(300)
    if why == "undone dispatch":
        undo(rig, iid, steps(rig, iid, "assign", "R40")[0])
    elif why != "none of ours":
        by_hand(rig, "R40")
    if why == "reopened":
        rig.cad.close(iid, {"disposition": "COMPLETE", **WHO})
        rig.cad.reopen(iid, WHO)
    if why == "possibly":
        other = rig.cad.create({"type": "STRU", "address": "88 Invented Avenue", **WHO})["id"]
        rig.cad.auto.possibly(iid, other)
    if why == "pcfd":
        rig.mode("pcfd")
    if why == "paged again":
        rig.at(330)
        rig.paged("p2")
        assert rig.cad.store.one("SELECT COUNT(*) AS n FROM incidents WHERE status = 'queued'")["n"] == 1
    if why == "notice":
        rig.cad.update(iid, {"type": "NOTIF", "subtype": "", **WHO})
    if why == "a unit it lists isn't here":
        by_hand(rig, "E60", "OS")
        rig.change_(units=("R40", "E60", "E9901"))
    wait(rig, 1500)
    assert status(rig, iid) in ("pending", "active")
    assert bool(steps(rig, iid, "close?")) is (why in ("a unit it lists isn't here", "paged again"))


def test_nothing_closes_right_after_a_start_or_a_takeover(rig):
    """The hub was down past the 2 minutes; meanwhile the county sent R40 again."""
    iid = ma_call(rig, units=("R40",))
    rig.at(300)
    rig.change_(units=("E9901",))
    rig.at(331)
    rig.change_(units=("E9901", "E9902"))
    assert on_call(rig, iid) == []
    rig.at(1000)
    restart(rig)
    rig.tick()
    assert status(rig, iid) == "active"
    rig.at(1010)
    rig.change_(units=("R40", "E9901"))
    wait(rig, 300)
    assert on_call(rig, iid) == ["R40"] and status(rig, iid) == "active"


def test_two_hubs_on_a_handover_close_it_once(rig):
    iid = ma_call(rig)
    rig.at(300)
    by_hand(rig, "R40")
    by_hand(rig, "2393")
    gone(rig, 260)
    old, new = rig.cad.auto, AutoDispatch(rig.cad, clock=rig.clock, log=lambda m: None)
    for dt in range(310, 520, 10):
        rig.at(dt)
        old.sweep()
        new.sweep()
    assert status(rig, iid) == "closed" and len(steps(rig, iid, "close")) == 1
    assert [e["kind"] for e in rig.cad.full(iid)["events"]].count("closed") == 1


def test_sent_again_after_the_timer_closed_it(rig):
    iid = ma_call(rig)
    rig.at(300)
    rig.change_(comments=((T0 + 290, MA),))
    gone(rig, 310)
    wait(rig, 150)
    assert status(rig, iid) == "closed"
    rig.at(600)
    rig.change_(units=("E9901", "E9903"))                                   # the county's event runs on: nothing
    assert status(rig, iid) == "closed"
    rig.at(700)
    rig.change_(units=("R40", "E9901"))
    assert status(rig, iid) == "active" and on_call(rig, iid) == ["R40"]
    rig.at(900)
    rig.change_(times={"in_service": T0 + 890})
    assert status(rig, iid) == "closed"


# -- calls joined, runs, faults -----------------------------------------------------------------------------------------


def test_the_mutual_aid_run_of_a_split_call_never_closes_our_own(rig):
    iid = two_towns(rig, ("E60",), ("L30",))
    rig.at(100)
    rig.change_("C2", type="MA/FIRE")
    rig.at(200)
    rig.change_("C2", comments=((T0 + 190, MA),))
    assert "E60" in on_call(rig, iid) and "L30" not in on_call(rig, iid)
    wait(rig, 1500)
    assert status(rig, iid) == "active" and "E60" in on_call(rig, iid)


def test_a_merged_call_goes_on_by_the_same_rules(rig):
    rig.county(units=("R40", "E9901"), kind="MA/FIRE")
    old = rig.iid()
    rig.at(60)
    rig.county(eid="B1", location="88 Invented Avenue", units=("2393", "E9901"), kind="MA/FIRE")
    kept = rig.iid("B1")
    rig.at(100)
    rig.change_("B1", units=(*OURS, "E9901"), aliases=("A1",))
    assert status(rig, old) == "closed" and on_call(rig, kept) == sorted(OURS)
    rig.at(200)
    rig.change_("B1", units=("2393", "E9901"))
    rig.at(240)
    rig.change_("B1", units=("2393", "E9901", "E9902"))
    assert on_call(rig, kept) == ["2393"]
    rig.at(300)
    rig.change_("B1", comments=((T0 + 290, MA),))
    assert on_call(rig, kept) == []
    gone(rig, 310, eid="B1")
    wait(rig, 150)
    assert status(rig, kept) == "closed"
    undo(rig, kept, steps(rig, kept, "close")[0])
    undo(rig, kept, steps(rig, kept, "status", "R40")[-1])
    assert on_call(rig, kept) == ["R40"]


@pytest.mark.parametrize("name", ["on_feed", "sweep", "newer", "judge", "returned", "after_person", "sent_again"])
def test_a_fault_here_stops_no_report_page_or_person(rig, monkeypatch, name):
    iid = ma_call(rig)

    def boom(*a, **kw):
        raise RuntimeError("x")
    monkeypatch.setattr(rig.cad.auto.rel, name, boom)
    rig.at(300)
    rig.change_(comments=((T0 + 290, MA),), units=("2393", "E9901"))
    rig.paged("p2")
    says(rig, "307-1-call_1-t0", 310, "Rescue 40 returning", rig_="R40")
    by_hand(rig, "2393", "OL")
    rig.poll()
    rig.tick()
    assert rig.status("2393") == "OL"
    by_hand(rig, "2393")
    by_hand(rig, "R40")
    rig.cad.close(iid, {"disposition": "COMPLETE", **WHO})
    assert status(rig, iid) == "closed"


def test_an_undo_after_a_person_moved_the_unit_is_refused(rig):
    iid = ma_call(rig)
    rig.at(300)
    rig.change_(comments=((T0 + 290, MA),))
    s = steps(rig, iid, "status", "R40")[-1]
    rig.at(310)
    rig.cad.return_unit(iid, {"unit_id": rig.uid("R40"), "status": "RS", **WHO})
    with pytest.raises(CadError):
        undo(rig, iid, s)


# -- review of 778b8229: a timed close only when every rig is accounted for ---------------------------------------------


def gone(rig, dt, units=("E9901",), eid="A1"):
    """The county takes our units off the list, and still has them off half a minute later."""
    rig.at(dt)
    rig.change_(eid, units=units)
    rig.at(dt + 31)
    rig.change_(eid, units=(*units, "E9902"))


def asked(rig, iid):
    return rig.cad.full(iid)["auto"]["close_pending"]


def test_the_assumed_rigs_of_a_full_department_are_never_closed_under(rig):
    rig.county()                                                            # the placeholder alone
    rig.at(34)
    rig.paged()
    iid = rig.iid()
    assert len(rig.rigs()) == 8
    says(rig, "307-1-call_1-t0", 60, "Rescue 40 responding", rig_="R40")
    says(rig, "307-2-call_2-t0", 600, "Rescue 40 returning", rig_="R40")
    assert "R40" not in on_call(rig, iid)
    left = on_call(rig, iid)
    wait(rig, 560)
    assert asked(rig, iid) is None
    wait(rig, 3000)
    assert status(rig, iid) == "active" and on_call(rig, iid) == left and len(left) >= 7
    assert asked(rig, iid) is not None and len(steps(rig, iid, "close?")) == 1


@pytest.mark.parametrize("own", [True, False])
@pytest.mark.parametrize("text", ["Rescue 40 returning for more hose", "Rescue 40 in service at the hydrant",
                                  "Rescue 40 in service on the second floor", "Rescue 40 in service with a line",
                                  "Rescue 40 in service shortly", "Rescue 40 in service in a minute",
                                  "Rescue 40 will be in service", "Rescue 40 returning with the saw",
                                  "Rescue 40 returning to the scene", "Rescue 40 returning to the truck",
                                  "Rescue 40 in service, at the hydrant", "Rescue 40 returning. For more hose."])
def test_working_words_free_nobody(rig, own, text):
    iid = own_call(rig, units=("R40",)) if own else ma_call(rig, units=("R40",))
    says(rig, "307-1-call_1-t0", 200, text, rig_="R40")
    wait(rig, 1500)
    assert on_call(rig, iid) == ["R40"] and status(rig, iid) == "active"


@pytest.mark.parametrize("own", [True, False])
def test_a_unit_the_open_county_report_still_lists_is_asked_not_closed(rig, own):
    iid = own_call(rig, units=("R40", "E60")) if own else ma_call(rig, units=("R40", "E60"))
    freed_by_radio(rig)
    wait(rig, 1500)
    assert on_call(rig, iid) == [] and status(rig, iid) in ("pending", "active") and asked(rig, iid)
    rig.at(2000)
    rig.change_(unit_times={"R40": {"in_service": T0 + 1990}})              # one of the two: still asked
    wait(rig, 700)
    assert status(rig, iid) in ("pending", "active")
    rig.change_(unit_times={n: {"in_service": T0 + 1990} for n in ("R40", "E60")})
    wait(rig, 700)
    assert status(rig, iid) == "closed" and len(steps(rig, iid, "close?")) == 1


def closed_by_timer(rig, units=("R40",)):
    """Released by the county's list, closed by the timer."""
    iid = ma_call(rig, units=units)
    gone(rig, 300)
    assert on_call(rig, iid) == []
    wait(rig, 200)
    assert status(rig, iid) == "closed"
    return iid


def test_a_flapping_list_after_a_timed_close_does_not_reopen(rig):
    iid = ma_call(rig, units=("R40", "2393"))
    rig.at(300)
    by_hand(rig, "R40")
    by_hand(rig, "2393")
    gone(rig, 400)
    wait(rig, 180)
    assert status(rig, iid) == "closed"
    for k in range(6):                                                      # never off it for five minutes
        rig.at(650 + 200 * k)
        rig.change_(units=("R40", "2393", "E9901"))
        rig.at(655 + 200 * k)
        rig.change_(units=("E9901",))
        wait(rig, 180)
        assert status(rig, iid) == "closed"
    assert steps(rig, iid, "close-past") == [] and len(steps(rig, iid, "close")) == 1
    assert again(rig, iid) == ["County lists 2393 again", "County lists R40 again"]


def test_one_report_without_the_unit_is_no_sending_again(rig):
    iid = ma_call(rig, units=("R40",))
    rig.at(300)
    rig.change_(comments=((T0 + 290, MA),))
    assert on_call(rig, iid) == []
    rig.at(320)
    rig.change_(units=("E9901",))
    rig.at(325)
    rig.change_(units=("R40", "E9901"))
    assert on_call(rig, iid) == []


def test_reopened_once_then_asked(rig):
    iid = closed_by_timer(rig)
    rig.at(700)
    rig.change_(units=("R40", "E9901"))
    assert status(rig, iid) == "active" and on_call(rig, iid) == ["R40"]
    assert len(steps(rig, iid, "close-past")) == 1
    gone(rig, 800)
    assert on_call(rig, iid) == []
    wait(rig, 100)
    assert asked(rig, iid) is None                                          # the two minutes again, from now
    wait(rig, 1500)
    assert status(rig, iid) in ("pending", "active") and asked(rig, iid)
    rig.at(3000)
    rig.change_(units=("R40", "E9901"))
    assert on_call(rig, iid) == ["R40"] and len(steps(rig, iid, "close-past")) == 1


@pytest.mark.parametrize("why", ["on another call", "out of service", "a person's", "a person closed it"])
def test_reopened_only_for_a_unit_that_goes_on_and_never_a_persons_close(rig, why):
    iid = closed_by_timer(rig) if why != "a person closed it" else ma_call(rig, units=("R40",))
    if why == "on another call":
        rig.county(eid="B1", location="88 Invented Avenue", units=("R40",), kind="ALARM/COMM")
        assert rig.on("R40", "B1")
    if why == "out of service":
        by_hand(rig, "R40", "OS")
    if why == "a person's":
        rig.cad.auto.mark_units(iid, ["R40"], "Lt. Test")
    if why == "a person closed it":
        gone(rig, 300)
        rig.cad.close(iid, {"disposition": "COMPLETE", **WHO})
        rig.at(600)
    rig.at(700)
    rig.change_(units=("R40", "E9901"))
    wait(rig, 100)
    assert status(rig, iid) == "closed" and steps(rig, iid, "close-past") == []


@pytest.mark.parametrize("units", [("DPT239",), ("DPT266", "DPT239"), ()])
def test_a_report_with_no_apparatus_says_nothing_about_who_is_off(rig, units):
    iid = ma_call(rig)
    for dt in (300, 340, 400, 600):
        rig.at(dt)
        rig.change_(units=units, comments=((T0 + dt, "units working"),))
    wait(rig, 400)
    assert {*OURS} <= {*on_call(rig, iid)} and status(rig, iid) == "active"


@pytest.mark.parametrize("text,said", [
    ("All mutual aid companies are in service.", False), ("Mutual aid companies in service", False),
    ("MA CO'S IN SERVICE", False), ("All mutual aid companies going in service", True),
    ("All mutual aid companies are back in service.", True), ("All mutual aid companies go in service", True),
    ("All mutual aid companies, you can go back in service.", True), ("MA CO'S RETURNED", True), (MA, True)])
def test_in_service_alone_is_no_return(text, said):
    from sizeup.cad.mareturn import said_returned
    assert bool(said_returned(text)) is said


def test_a_call_worked_by_hand_is_asked_after_the_switch(rig):
    iid = ma_call(rig, units=("R40",))
    rig.mode("pcfd")
    rig.at(300)
    by_hand(rig, "R40")
    rig.change_(units=("E9901",))
    rig.at(2000)
    rig.mode("60control")
    rig.tick()
    assert status(rig, iid) in ("pending", "active")
    wait(rig, 1500)
    assert status(rig, iid) in ("pending", "active") and asked(rig, iid)


def test_a_placeholder_left_on_is_asked_after_the_quiet_time(rig):
    rig.county(units=("DPT239", "R40"), kind="ALARM/COMM")
    iid = rig.iid()
    says(rig, "307-1-call_1-t0", 300, "Rescue 40 returning", rig_="R40")
    assert on_call(rig, iid) == ["DPT239"]
    wait(rig, 550)
    assert asked(rig, iid) is None
    wait(rig, 100)
    assert status(rig, iid) == "active" and asked(rig, iid) and on_call(rig, iid) == ["DPT239"]


def test_a_page_after_the_last_unit_was_off_is_asked_after_the_quiet_time(rig):
    iid = ma_call(rig, units=("R40",))
    gone(rig, 200)
    rig.at(280)
    rig.paged("p2")
    wait(rig, 100)
    assert asked(rig, iid) is None and status(rig, iid) != "closed"
    wait(rig, 300)
    assert asked(rig, iid) and status(rig, iid) != "closed"


def test_an_upgrade_asks_for_what_was_empty_before_it(rig):
    iid = ma_call(rig, units=("R40",))
    rig.at(300)
    by_hand(rig, "R40")
    rig.change_(units=("E9901",))
    for t in ("auto_release_start", "auto_listed", "auto_returned"):        # as the version before left it
        if rig.cad.store.one("SELECT 1 AS x FROM sqlite_master WHERE name = ?", (t,)):
            rig.cad.store.db.execute(f"DROP TABLE {t}")
    rig.at(4000)
    restart(rig)
    wait(rig, 1500)
    assert status(rig, iid) in ("pending", "active") and asked(rig, iid)
    rig.county(eid="B1", location="88 Invented Avenue", units=("2393", "E9901"), kind="MA/FIRE")
    new = rig.iid("B1")
    gone(rig, 5700, eid="B1")
    restart(rig)
    wait(rig, 300)
    assert status(rig, new) == "closed" and status(rig, iid) != "closed"


def test_one_sweep_reads_the_board_once(rig, monkeypatch):
    for k in range(6):
        rig.county(eid=f"X{k}", location=f"{k + 1}00 Invented{'abcdef'[k] * 3} Avenue", units=("R40",), kind="ALARM/COMM")
        if rig.on("R40", f"X{k}") is None or rig.on("R40", f"X{k}")["cleared_at"]:
            rig.cad.attach(rig.iid(f"X{k}"), {"unit_ids": [rig.uid("R40")], "status": "RS", **WHO})
        by_hand(rig, "R40")
    wait(rig, 60)
    n, real = [], AutoDispatch._ours
    monkeypatch.setattr(AutoDispatch, "_ours", lambda self, *a, **kw: n.append(1) or real(self, *a, **kw))
    rig.cad.auto.rel.sweep()
    assert len(n) <= 1


# -- sent again after the radio freed it, or only still listed ----------------------------------------------------------


def still(rig, iid):
    return [t for t in (e["text"] for e in rig.cad.full(iid)["events"]) if "still lists" in t]


def again(rig, iid):
    return sorted(t for t in (e["text"] for e in rig.cad.full(iid)["events"]) if t.startswith("County lists") and "again" in t)


def times_on(rig, iid, name):
    return rig.cad.store.one("SELECT COUNT(*) AS n FROM assignments WHERE incident_id = ? AND unit_id = ?", (iid, rig.uid(name)))["n"]


def flap(rig, dt, units, back, off=40):
    """Off the list for so long, confirmed after half a minute, then on it again."""
    rig.at(dt)
    rig.change_(units=units)
    rig.at(dt + min(31, off - 1))
    rig.change_(units=(*units, "E9902"))
    rig.at(dt + off)
    rig.change_(units=back)


@pytest.mark.parametrize("who", ["radio", "a person"])
@pytest.mark.parametrize("restarts", [False, True])
def test_a_flapping_list_puts_no_rig_back_that_is_home(rig, who, restarts):
    iid = ma_call(rig, units=("R40",))
    if who == "radio":
        freed_by_radio(rig, ("R40",))
    else:
        rig.at(200)
        by_hand(rig, "R40")
    for k in range(20):
        flap(rig, 300 + 100 * k, ("E9901",), ("R40", "E9901"))
        if restarts:
            restart(rig)
        assert on_call(rig, iid) == []
    assert times_on(rig, iid, "R40") == 1 and again(rig, iid) == ["County lists R40 again"]
    wait(rig, 200)
    assert status(rig, iid) in ("pending", "active") and asked(rig, iid)    # the county lists it: asked, as ever


def test_the_question_comes_while_two_rigs_flap_in_turn(rig):
    """One of them was always just confirmed off: that puts off a close, never the question."""
    iid = ma_call(rig, units=("R40", "E60"))
    freed_by_radio(rig)
    for t in range(310, 1300, 10):                                          # each off for 110 s, on for 10, in turn
        rig.at(t)
        on = [n for n, first in (("R40", 0), ("E60", 60)) if (t - 310 - first) % 120 >= 110 or t < 310 + first]
        rig.change_(units=(*on, "E9901", "E9902" if t % 20 else "E9903"))
        rig.tick()
    assert on_call(rig, iid) == [] and status(rig, iid) in ("pending", "active") and asked(rig, iid)


@pytest.mark.parametrize("who", ["radio", "a person"])
def test_sent_again_once_after_five_minutes_off_the_list(rig, who):
    iid = ma_call(rig)
    if who == "radio":
        freed_by_radio(rig, ("R40",))
    else:
        rig.at(200)
        by_hand(rig, "R40")
    every = (*OURS, "E9901")
    flap(rig, 400, ("2393", "E9901"), every, off=290)
    assert on_call(rig, iid) == ["2393"]
    flap(rig, 800, ("2393", "E9901"), every, off=310)
    assert "R40" in on_call(rig, iid) and rig.status("R40") == "DP"
    says(rig, "307-8-call_8-t0", 1200, "Rescue 40 returning", rig_="R40")
    flap(rig, 1300, ("2393", "E9901"), every, off=400)
    assert on_call(rig, iid) == ["2393"] and times_on(rig, iid, "R40") == 2 and again(rig, iid) == ["County lists R40 again"]


@pytest.mark.parametrize("who", ["radio", "a person"])
@pytest.mark.parametrize("off", [5, 60])
def test_a_newer_dispatch_time_sends_it_again_at_once(rig, who, off):
    iid = ma_call(rig)
    if who == "radio":
        freed_by_radio(rig, ("R40",))
    else:
        rig.at(200)
        by_hand(rig, "R40")
    rig.at(400)
    rig.change_(units=("2393", "E9901"))
    rig.at(400 + off)
    rig.change_(units=(*OURS, "E9901"), unit_times={"R40": {"dispatched": T0 + 10}})        # the first one's
    assert on_call(rig, iid) == ["2393"]
    rig.at(500)
    rig.change_(units=("2393", "E9901"), unit_times={})
    rig.at(500 + off)
    rig.change_(units=(*OURS, "E9901"), unit_times={"R40": {"dispatched": T0 + 495}})
    assert "R40" in on_call(rig, iid)


def test_a_rig_only_the_list_freed_goes_back_on_twice(rig):
    iid = ma_call(rig)
    for k in range(6):
        flap(rig, 300 + 100 * k, ("2393", "E9901"), (*OURS, "E9901"))
        assert ("R40" in on_call(rig, iid)) == (k < 2)
        assert again(rig, iid) == ([] if k < 2 else ["County lists R40 again"])
    assert times_on(rig, iid, "R40") == 3


def sent(rig, iid):
    return [t for t in (e["text"] for e in rig.cad.full(iid)["events"]) if t.startswith("County dispatched")]


def released(rig, iid, who):
    """R40 off the call at about 300 s, the county still listing it (but for "list")."""
    if who == "radio":
        freed_by_radio(rig, ("R40",))
    elif who == "list":
        gone(rig, 300, units=("2393", "E9901"))
    elif who == "words":
        control(rig, "307-w-call_w-t0", 300, SENT_BACK)
    else:
        rig.at(300)
        by_hand(rig, "R40")
    assert "R40" not in on_call(rig, iid)


@pytest.mark.parametrize("who", ["radio", "list", "words", "a person"])
@pytest.mark.parametrize("dropped", [True, False])
def test_a_newer_dispatch_time_always_sends_it_whatever_the_count(rig, who, dropped):
    iid = ma_call(rig)
    every = (*OURS, "E9901")
    released(rig, iid, who)
    for k in range(5):                                                      # five times: no cap on a real dispatch
        t = 400 + 100 * k
        if dropped:
            rig.at(t)
            rig.change_(units=("2393", "E9901"))
        rig.at(t + 10)
        rig.change_(units=every, unit_times={"R40": {"dispatched": T0 + t + 5}})
        assert "R40" in on_call(rig, iid), k
        says(rig, f"307-n{k}-call_n{k}-t0", t + 40, "Rescue 40 returning", rig_="R40")
        assert "R40" not in on_call(rig, iid)
        rig.at(t + 60)
        rig.change_(units=(*every, f"E990{k + 2}"))                         # the same time again: no news
        assert "R40" not in on_call(rig, iid)
    assert sent(rig, iid) == []


@pytest.mark.parametrize("why", ["undone", "touched"])
def test_a_newer_dispatch_of_a_persons_rig_is_said_each_time(rig, why):
    iid = ma_call(rig)
    every = (*OURS, "E9901")
    if why == "undone":
        undo(rig, iid, steps(rig, iid, "assign", "R40")[0])
    else:
        freed_by_radio(rig, ("R40",))
        flap(rig, 310, ("2393", "E9901"), every)                            # the older line is there already
        assert again(rig, iid) == ["County lists R40 again"]
        rig.cad.auto.mark_units(iid, ["R40"], "Lt. Test")
    for k in range(2):
        rig.at(500 + 100 * k)
        rig.change_(units=every, unit_times={"R40": {"dispatched": T0 + 495 + 100 * k}})
        rig.change_(units=(*every, "E9902"))
        assert "R40" not in on_call(rig, iid) and len(sent(rig, iid)) == k + 1


def test_a_newer_dispatch_reopens_a_call_the_timer_closed_once_and_is_said_after(rig):
    iid = ma_call(rig, units=("R40",))
    freed_by_radio(rig, ("R40",))
    gone(rig, 400)
    wait(rig, 150)
    assert status(rig, iid) == "closed"
    rig.at(600)
    rig.change_(units=("R40", "E9901"), unit_times={"R40": {"dispatched": T0 + 595}})
    assert status(rig, iid) == "active" and on_call(rig, iid) == ["R40"]
    says(rig, "307-8-call_8-t0", 700, "Rescue 40 returning", rig_="R40")
    rig.cad.close(iid, {"disposition": "COMPLETE", **WHO})                  # a person's now
    rig.at(800)
    rig.change_(units=("R40", "E9901"), unit_times={"R40": {"dispatched": T0 + 795}})
    wait(rig, 60)
    assert status(rig, iid) == "closed" and on_call(rig, iid) == [] and len(sent(rig, iid)) == 1


def test_a_dispatch_from_before_the_switch_to_60_control_is_no_news(rig):
    iid = ma_call(rig)
    freed_by_radio(rig, ("R40",))
    rig.mode("pcfd")
    rig.at(400)
    rig.change_(unit_times={"R40": {"dispatched": T0 + 395}})
    rig.at(500)
    rig.mode("60control")
    rig.at(510)
    rig.change_(units=(*OURS, "E9901", "E9902"))
    assert "R40" not in on_call(rig, iid) and sent(rig, iid) == []


@pytest.mark.parametrize("quiet", [True, False])
@pytest.mark.parametrize("restarts", [True, False])
def test_a_rig_only_the_list_freed_is_never_left_off_while_the_county_lists_it(rig, quiet, restarts):
    iid = ma_call(rig)
    every = (*OURS, "E9901")
    for k in range(3):
        flap(rig, 300 + 100 * k, ("2393", "E9901"), every)
    assert "R40" not in on_call(rig, iid)                                   # at 540: twice back on, now held off
    if restarts:
        restart(rig)
    if quiet:
        wait(rig, 260)                                                      # unchanged reports: the polls alone say it
    else:
        rig.at(650)
        rig.change_(units=(*every, "E9903"))
        assert "R40" not in on_call(rig, iid)
        rig.at(665)
        rig.change_(units=(*every, "E9904"))
    assert "R40" in on_call(rig, iid) and rig.status("R40") == "DP"
    for k in range(5):                                                      # and the list frees it no more
        flap(rig, 900 + 100 * k, ("2393", "E9901"), every)
        assert "R40" in on_call(rig, iid)
    assert times_on(rig, iid, "R40") == 4
    says(rig, "307-8-call_8-t0", 1500, "Rescue 40 returning", rig_="R40")    # its own word does
    wait(rig, 400)
    assert "R40" not in on_call(rig, iid)


def test_a_dispatch_a_person_undid_never_comes_back(rig):
    iid = ma_call(rig)
    undo(rig, iid, steps(rig, iid, "assign", "R40")[0])
    assert on_call(rig, iid) == ["2393"]
    flap(rig, 300, ("2393", "E9901"), (*OURS, "E9901"), off=500)
    assert on_call(rig, iid) == ["2393"]


@pytest.mark.parametrize("closed", [False, True])
def test_a_rig_the_radio_freed_goes_back_on_when_the_county_sends_it_again(rig, closed):
    iid = ma_call(rig, units=("R40",) if closed else ("R40", "2393"))
    freed_by_radio(rig, ("R40",))
    others = ("E9901",) if closed else ("2393", "E9901")
    gone(rig, 400, units=others)
    wait(rig, 300)
    assert "R40" not in on_call(rig, iid) and status(rig, iid) == ("closed" if closed else "active")
    rig.at(800)
    rig.change_(units=("R40", *others))
    assert "R40" in on_call(rig, iid) and status(rig, iid) == "active" and rig.status("R40") == "DP"


def test_a_rig_off_the_list_for_a_moment_or_a_persons_does_not(rig):
    iid = ma_call(rig)
    freed_by_radio(rig, ("R40",))
    rig.at(400)
    rig.change_(units=("2393", "E9901"))
    rig.at(405)
    rig.change_(units=(*OURS, "E9901"))
    assert on_call(rig, iid) == ["2393"]
    by_hand(rig, "2393")
    gone(rig, 500)
    rig.at(700)
    rig.change_(units=("2393", "E9901"))
    assert on_call(rig, iid) == []


def test_one_line_when_the_county_still_lists_a_rig_the_radio_freed(rig):
    iid = ma_call(rig)
    freed_by_radio(rig, ("R40",))
    wait(rig, 90)
    assert still(rig, iid) == []                                            # the county is a moment behind: no news
    wait(rig, 1200)
    restart(rig)
    rig.change_(units=(*OURS, "E9901", "E9902"))
    wait(rig, 600)
    assert still(rig, iid) == ["County still lists R40"] and on_call(rig, iid) == ["2393"]


def test_no_such_line_once_the_county_has_it_back(rig):
    iid = ma_call(rig)
    freed_by_radio(rig, ("R40",))
    rig.at(310)
    rig.change_(unit_times={"R40": {"in_service": T0 + 305}})
    wait(rig, 1200)
    assert still(rig, iid) == []


# -- with the engines a mutual aid page asks for (fulldept._engines) ----------------------------------------------------


def aid_page(rig, *readings) -> int:
    """The county lists the department alone on another town's fire; the page's readings, as speech-to-text gave them."""
    rig.county(units=("DPT239",), location="3000 Sample Avenue", kind="MA/FIRE")
    rig.at(34)
    for text in readings:
        our_page(rig, text)
    return rig.iid()


@pytest.mark.parametrize("restarts", [False, True])
def test_one_engine_asked_for_goes_and_all_come_off_when_mutual_aid_is_returned(rig, restarts):
    iid = aid_page(rig, ASK.format("one engine"))
    assert sorted(rig.rigs()) == ENGINES
    says(rig, "307-1-call_1-t0", 90, "Engine 60 responding", rig_="E60")
    says(rig, "307-2-call_2-t0", 900, "Engine 60 returning", rig_="E60")
    assert sorted(rig.rigs()) == [e for e in ENGINES if e != "E60"]
    wait(rig, 60)
    assert status(rig, iid) == "active"
    rig.change_(comments=((rig.clock.t - 5, MA),))
    assert on_call(rig, iid) == [] and all(rig.status(e) == "AV" for e in ENGINES)
    if restarts:
        restart(rig)
    wait(rig, 100)
    assert status(rig, iid) == "active"
    wait(rig, 60)
    assert status(rig, iid) == "closed" and [x["source"] for x in steps(rig, iid, "close")] == ["units"]


@pytest.mark.parametrize("first", [LOST, ASK.format("one engine")])
def test_no_engine_goes_on_from_a_late_reading_after_mutual_aid_was_returned(rig, first):
    iid = aid_page(rig, first)
    rig.at(50)
    rig.change_(comments=((T0 + 45, MA),))
    assert rig.rigs() == []
    rig.at(60)
    our_page(rig, ASK.format("one engine"))
    rig.tick()
    restart(rig)
    wait(rig, 60)
    assert rig.rigs() == [] and on_call(rig, iid) == []
