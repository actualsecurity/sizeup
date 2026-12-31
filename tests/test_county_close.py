"""The county's close (sizeup/cad/automode.py "close"): in 60 Control mode it closes our call and releases everything on
it, whoever put it there; in PCFD mode it does neither. Invented data only: a scripted feed, made-up places."""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from sizeup.cad.sources import PAGING
from sizeup.cad.store import TZ
from tests.test_alarms import tx as alarm_tx
from tests.test_auto_release import WHO, by_hand, own_call, status, steps, undo, wait
from tests.test_early_accept import on_call, restart
from tests.test_full_department import PAGE, PC, R, full, parse, run, two_towns
from tests.test_incident_sources import T0

pytestmark = pytest.mark.hand_dispatch_gate
GONE = {"gone": True}


@pytest.fixture
def rig(tmp_path):
    return R(tmp_path)


def county_close(rig, at=600, eid="A1", **kw):
    rig.at(at)
    rig.change_(eid, closed=True, times={"in_service": T0 + at - 10}, **kw)


def county_opens(rig, at, eid="A1", **kw):
    rig.at(at)
    rig.feed.events[eid].times.pop("in_service", None)
    rig.change_(eid, closed=False, **kw)


def mixed(rig) -> int:
    """R40 and E60 the county's, E62 a person's, E64 placed by its own radio, E61 a person's and en route."""
    iid = own_call(rig)
    rig.at(100)
    rig.put_on(iid, "E62")
    rig.put_on(iid, "E61", "RS")
    rig.radio("307-r1-call_r1-t0", T0 + 120, "Engine 64 responding", rig="E64", unit="E64")
    assert on_call(rig, iid) == ["E60", "E61", "E62", "E64", "R40"]
    return iid


def assignments(rig, iid):
    return {a["name"]: a for a in rig.cad.full(iid)["assignments"]}


def asks(rig, iid):
    return [s["text"] for s in steps(rig, iid, "close?")]


# -- everything comes off, whoever put it there ---------------------------------------------------------------------------


def test_every_unit_on_it_is_released_and_one_undo_puts_all_back(rig):
    iid = mixed(rig)
    before = {n: rig.status(n) for n in on_call(rig, iid)}
    county_close(rig)
    assert status(rig, iid) == "closed" and rig.cad.store.incident(iid)["disposition"] == "COMPLETE"
    assert on_call(rig, iid) == [] and not asks(rig, iid) and rig.cad.full(iid)["auto"]["close_pending"] is None
    assert {n: rig.status(n) for n in before} == {"E60": "AQ", "E61": "AV", "E62": "AQ", "E64": "AV", "R40": "AQ"}   # (#1655)
    line = next(t for t in (e["text"] for e in rig.cad.full(iid)["events"]) if t.startswith("Closed: "))
    assert "in service" in line and all(n in line for n in before)
    # the county's end time, no made-up on scene or return
    for a in assignments(rig, iid).values():
        assert a["cleared_at"] == T0 + 590 and a["onscene_at"] is None
    undo(rig, iid, steps(rig, iid, "close")[0])
    assert status(rig, iid) == "active" and on_call(rig, iid) == sorted(before)
    assert {n: rig.status(n) for n in before} == before


def test_a_person_moved_after_the_countys_time_still_comes_off(rig):
    iid = own_call(rig)
    rig.at(595)
    by_hand(rig, "R40", "OL")
    county_close(rig)
    assert status(rig, iid) == "closed" and on_call(rig, iid) == [] and rig.status("R40") == "AV"


def test_full_department_assumed_and_placeholder_come_off_and_go_back(rig):
    full(rig)
    rig.at(100)
    county_close(rig)
    iid = rig.iid()
    assert status(rig, iid) == "closed" and rig.on_call() == []
    undo(rig, iid, rig.step("close"))
    assert rig.rigs() == sorted(PC)


def test_a_question_waiting_from_before_goes_away(rig):
    iid = own_call(rig)
    rig.cad.auto._step(iid, "close?", "county", "County in service: close?", T0 + 50, ref="ask:units:1", own_event=True)
    county_close(rig)
    assert status(rig, iid) == "closed" and rig.cad.full(iid)["auto"]["close_pending"] is None


def test_a_placeholder_also_on_another_call_keeps_that_one(rig):
    rig.county(units=("DPT239",))
    rig.at(50)
    rig.county(units=("DPT239",), eid="B1", location="88 Invented Avenue")
    a, b = rig.iid(), rig.iid("B1")
    assert a != b and "DPT239" in on_call(rig, a) and "DPT239" in on_call(rig, b)
    county_close(rig)
    assert status(rig, a) == "closed" and "DPT239" in on_call(rig, b) and rig.status("DPT239") != "AV"


# -- only a real close --------------------------------------------------------------------------------------------------------


def test_dropped_off_the_list_asks_and_releases_nothing(rig):
    iid = own_call(rig)
    rig.at(600)
    rig.change_(closed=True, extra=GONE)
    assert status(rig, iid) == "active" and on_call(rig, iid) == ["E60", "R40"]
    assert [t for t in asks(rig, iid) if "no longer lists it" in t] and len(asks(rig, iid)) == 1
    rig.at(700)
    rig.change_(comments=((T0 + 690, "still here"),))
    assert len(asks(rig, iid)) == 1 and status(rig, iid) == "active"
    county_opens(rig, 800, extra={})
    county_close(rig, 900, extra={})
    assert status(rig, iid) == "closed"


def test_gone_then_listed_closed_is_a_real_close(rig):
    iid = own_call(rig)
    rig.at(600)
    rig.change_(closed=True, extra=GONE)
    county_close(rig, 900, extra={})
    assert status(rig, iid) == "closed" and on_call(rig, iid) == []


def test_a_failed_read_or_an_empty_one_closes_nothing(rig):
    iid = own_call(rig)
    rig.feed.outage(raise_=True)
    wait(rig, 1500)
    rig.feed.recover()
    rig.feed.events.clear()
    wait(rig, 1500)
    assert status(rig, iid) == "active" and on_call(rig, iid) == ["E60", "R40"]


def test_first_seen_over_is_asked_and_a_missed_end_closes(rig):
    iid = own_call(rig)
    rig.at(100)
    rig.put_on(iid, "E62")
    restart(rig)                                            # the hub down; the county ended it meanwhile
    county_close(rig, 3 * 3600)
    assert status(rig, iid) == "closed" and on_call(rig, iid) == []


def test_another_report_first_seen_over_is_only_asked(rig):
    iid = own_call(rig)
    auto = rig.cad.auto
    assert auto._seen_open(iid, "county", {"event_id": "A1", "times": {"dispatched": T0}})
    assert not auto._seen_open(iid, "county", {"event_id": "Z9", "closed": True,
                                               "times": {"dispatched": T0, "in_service": T0 + 50}})


# -- reopened -----------------------------------------------------------------------------------------------------------------


def test_reopened_by_a_person_only_a_newer_close_closes_again(rig):
    iid = own_call(rig)
    county_close(rig)
    rig.at(700)
    rig.cad.reopen(iid, WHO)
    rig.put_on(iid, "E62")
    rig.at(720)
    rig.change_(comments=((T0 + 710, "more"),))
    wait(rig, 300)
    assert status(rig, iid) == "active" and on_call(rig, iid) == ["E62"]
    county_opens(rig, 1100)
    county_close(rig, 1300)
    assert status(rig, iid) == "closed" and on_call(rig, iid) == []


def test_reopened_by_a_person_a_later_in_service_time_closes(rig):
    iid = own_call(rig)
    county_close(rig)
    rig.at(700)
    rig.cad.reopen(iid, WHO)
    county_close(rig, 900)
    assert status(rig, iid) == "closed"


def test_the_county_showing_it_open_again_reopens_it_once(rig):
    iid = own_call(rig)
    county_close(rig)
    county_opens(rig, 700)
    assert status(rig, iid) == "active" and on_call(rig, iid) == ["E60", "R40"]
    county_close(rig, 900)
    assert status(rig, iid) == "closed" and on_call(rig, iid) == []
    county_opens(rig, 1000)
    assert status(rig, iid) == "closed"


def test_the_county_showing_it_open_again_never_undoes_a_persons_close(rig):
    iid = own_call(rig)
    rig.cad.close(iid, {"disposition": "COMPLETE", **WHO})
    county_close(rig)
    county_opens(rig, 700)
    assert status(rig, iid) == "closed"


# -- two towns --------------------------------------------------------------------------------------------------------------


def test_two_towns_only_every_run_over_closes(rig):
    iid = two_towns(rig, ("R40",), ("E60",))
    rig.put_on(iid, "E62")
    county_close(rig, 600, "C1")
    assert status(rig, iid) == "active" and on_call(rig, iid) == ["E60", "E62"]
    county_close(rig, 900, "C2")
    assert status(rig, iid) == "closed" and on_call(rig, iid) == []


def test_two_towns_a_run_that_dropped_off_releases_nothing_and_never_closes_alone(rig):
    iid = two_towns(rig, ("R40",), ("E60",))
    rig.at(600)
    rig.change_("C1", closed=True, extra=GONE)
    assert on_call(rig, iid) == ["E60", "R40"]
    county_close(rig, 900, "C2")
    assert status(rig, iid) == "active" and "R40" in on_call(rig, iid)
    assert any("no longer lists it" in t for t in asks(rig, iid))


# -- PCFD dispatching -----------------------------------------------------------------------------------------------------


def test_pcfd_mode_never_closes_releases_or_asks(rig):
    iid = mixed(rig)
    rig.mode("pcfd")
    county_close(rig)
    wait(rig, 1500)
    assert status(rig, iid) == "active" and on_call(rig, iid) == ["E60", "E61", "E62", "E64", "R40"] and not asks(rig, iid)


def test_closed_in_pcfd_mode_is_not_closed_later_by_the_old_close(rig):
    iid = mixed(rig)
    rig.mode("pcfd")
    county_close(rig)
    rig.at(700)
    rig.mode("60control")
    rig.change_(comments=((T0 + 690, "more"),))
    restart(rig)
    wait(rig, 1500)
    assert status(rig, iid) == "active" and len(on_call(rig, iid)) == 5 and not asks(rig, iid)
    county_opens(rig, 3000)
    county_close(rig, 3200)                                 # a new close, under 60 Control
    assert status(rig, iid) == "closed" and on_call(rig, iid) == []


def test_a_call_begun_under_60_control_closed_under_it_after_a_spell_of_pcfd(rig):
    iid = mixed(rig)
    rig.mode("pcfd")
    rig.at(200)
    rig.mode("60control")
    county_close(rig)
    assert status(rig, iid) == "closed"


def test_a_call_begun_in_pcfd_mode_stays_a_persons(rig):
    rig.mode("pcfd")
    rig.county(units=("R40",))
    iid = rig.iid()
    rig.cad.accept(iid, {"type": "STRU", **WHO})
    rig.put_on(iid, "E62")
    rig.at(100)
    rig.mode("60control")
    county_close(rig)
    wait(rig, 1500)
    assert status(rig, iid) == "active" and "E62" in on_call(rig, iid) and not asks(rig, iid)


def test_a_mode_that_cant_be_read_does_nothing(rig):
    iid = mixed(rig)
    rig.cad.store.db.execute("INSERT OR REPLACE INTO settings_overrides (section, key, value, updated_at, operator) VALUES "
                             "('dispatch_mode', 'mode', 'not json', 0, '')")
    county_close(rig)
    assert status(rig, iid) == "active" and {"E61", "E62", "E64"} <= set(on_call(rig, iid)) and not asks(rig, iid)


# -- questions pending at the update --------------------------------------------------------------------------------------


@pytest.mark.parametrize("why", ["closed", "open", "gone", "pcfd"])
def test_a_question_pending_at_the_update(rig, why):
    iid = own_call(rig)
    rig.put_on(iid, "E62")
    if why != "open":
        rig.feed.change("A1", closed=True, extra=GONE if why == "gone" else {},
                        times={} if why == "gone" else {"in_service": T0 + 500})
        data = json.dumps(rig.feed.events["A1"].as_dict())  # processed by the hub as it was before this rule
        rig.cad.store.db.execute("UPDATE source_reports SET data = ? WHERE source != ? AND ref = 'A1'", (data, PAGING))
        rig.cad.store.db.execute("UPDATE auto_incidents SET seen = ? WHERE incident_id = ?", (data, iid))
        rig.cad.store.db.execute("ALTER TABLE auto_incidents DROP COLUMN ended")         # the hub before the update
    rig.cad.auto._step(iid, "close?", "county", "County in service: close? (still on it: E62)", T0 + 500, ref=str(T0 + 500),
                       own_event=True)
    if why == "pcfd":
        rig.mode("pcfd")
    restart(rig)
    for _ in range(8):
        rig.at(rig.clock.t - T0 + 10)
        rig.tick()
    closed = why == "closed"
    assert status(rig, iid) == ("closed" if closed else "active")
    if why == "pcfd":
        rig.mode("60control")
        wait(rig, 200)
        assert status(rig, iid) == "active"


# -- an emergency on it ----------------------------------------------------------------------------------------------------


def test_an_active_emergency_stays_up_for_a_person(rig):
    iid = own_call(rig)
    rig.at(100)
    a = rig.cad.alarms.on_traffic(alarm_tx("em-1", source="Fire/EMS 15", talkgroup=307, rig="R40", unit="R40",
                                           radio_id="2391001", emergency=True, at=rig.clock.t))
    assert a["incident_id"] == iid
    county_close(rig)
    assert status(rig, iid) == "closed"
    assert [x["id"] for x in rig.cad.state()["alarms"]["open"]] == [a["id"]]            # the banner
    rig.cad.alarms.acknowledge(a["id"], WHO)
    assert [x["id"] for x in rig.cad.alarms.unresolved()] == [a["id"]]                  # the app, until All clear
    rig.cad.alarms.all_clear(a["id"], WHO)
    assert rig.cad.alarms.unresolved() == []


def test_a_close_applied_before_the_update_is_never_applied_again(rig):
    iid = mixed(rig)
    rig.mode("pcfd")
    county_close(rig)
    rig.cad.store.db.execute("ALTER TABLE auto_incidents DROP COLUMN ended")
    restart(rig)
    rig.mode("60control")
    rig.change_(comments=((T0 + 690, "more"),))
    wait(rig, 200)
    assert status(rig, iid) == "active" and len(on_call(rig, iid)) == 5


# -- held open: a notice up until its time ----------------------------------------------------------------------------------


def notice(rig, until=None, units=("E60",), **kw) -> int:
    rig.county(units=units, kind="NOTIF", **kw)
    iid = rig.iid()
    if until is not None:
        rig.cad.update(iid, {"until_at": T0 + until, **WHO})
    assert status(rig, iid) in ("pending", "active")
    return iid


def held_lines(rig, iid):
    return [e["text"] for e in rig.cad.full(iid)["events"] if "kept open" in e["text"]]


def test_a_notice_with_its_until_ahead_stays_up_and_the_until_closes_it(rig):
    iid = notice(rig, until=4 * 3600)
    rig.put_on(iid, "E62")                                  # sent: the Until still closes it afterwards
    county_close(rig, 60)
    assert status(rig, iid) in ("pending", "active") and on_call(rig, iid) == [] and not asks(rig, iid)
    assert rig.status("E62") == "AQ" and len(held_lines(rig, iid)) == 1     # never went (#1655) and "kept open until " in held_lines(rig, iid)[0]
    rig.at(90)
    rig.change_(comments=((T0 + 80, "still out"),))
    rig.put_on(iid, "E64")                                  # put on since: the same close never takes it off
    rig.change_(comments=((T0 + 80, "still out"), (T0 + 85, "more")))
    assert on_call(rig, iid) == ["E64"] and len(held_lines(rig, iid)) == 1
    by_hand(rig, "E64")
    rig.at(4 * 3600 + 60)
    rig.cad.expire_until()
    assert status(rig, iid) == "closed"


@pytest.mark.parametrize("until", [None, 300])
def test_a_notice_with_no_until_or_a_past_one_is_closed(rig, until):
    iid = notice(rig, until=until)
    county_close(rig, 600)
    assert status(rig, iid) == "closed" and on_call(rig, iid) == [] and not held_lines(rig, iid)


def test_a_regular_call_with_an_until_is_closed(rig):
    iid = own_call(rig)
    rig.cad.update(iid, {"until_at": T0 + 4 * 3600, **WHO})
    county_close(rig)
    assert status(rig, iid) == "closed"


def test_an_until_taken_off_lets_the_countys_close_through(rig):
    iid = notice(rig, until=4 * 3600)
    county_close(rig, 60)
    rig.cad.update(iid, {"until_at": None, **WHO})
    rig.at(90)
    rig.change_(comments=((T0 + 80, "done"),))
    assert status(rig, iid) == "closed"


def test_a_notice_that_drops_off_the_list_is_not_asked_while_held(rig):
    iid = notice(rig, until=4 * 3600)
    rig.at(60)
    rig.change_(closed=True, extra=GONE)
    assert not asks(rig, iid) and "no longer lists it: kept open until" in held_lines(rig, iid)[0]


def test_a_notice_in_pcfd_mode_is_left_alone(rig):
    iid = notice(rig, until=4 * 3600)
    rig.put_on(iid, "E62")
    rig.mode("pcfd")
    county_close(rig, 60)
    assert status(rig, iid) in ("pending", "active") and "E62" in on_call(rig, iid) and not held_lines(rig, iid)


# -- a call begun under PCFD dispatching is never the county's to close ----------------------------------------------------


def left_alone(rig, iid, units, at=900):
    county_close(rig, at)
    wait(rig, 3600)
    assert status(rig, iid) in ("pending", "active") and set(units) <= set(on_call(rig, iid)) and not asks(rig, iid)


def test_a_page_card_queued_in_pcfd_mode_is_never_closed_by_the_county(rig):
    rig.mode("pcfd")
    card = rig.paged()
    rig.at(100)
    rig.mode("60control")
    rig.county(units=("R40",))
    iid = rig.iid()
    assert iid == (card if isinstance(card, int) else iid)
    rig.cad.accept(iid, {"type": "STRU", **WHO}) if status(rig, iid) == "queued" else None
    rig.put_on(iid, "E62")
    left_alone(rig, iid, ["E62"])


def test_an_event_dispatched_in_pcfd_mode_and_first_seen_after_the_switch(rig):
    rig.mode("pcfd")
    rig.at(100)
    rig.mode("60control")
    rig.county(units=("R40",), times={"dispatched": T0 + 50})
    iid = rig.iid()
    rig.cad.accept(iid, {"type": "STRU", **WHO}) if status(rig, iid) == "queued" else None
    rig.put_on(iid, "E62")
    left_alone(rig, iid, ["E62"])


def test_the_first_report_lost_before_the_mode_step_is_still_pcfds(rig):
    rig.mode("pcfd")
    real = rig.cad.auto.on_feed
    rig.cad.auto.on_feed = lambda iid: None
    rig.county(units=("R40",))
    rig.cad.auto.on_feed = real
    restart(rig)
    rig.at(100)
    rig.mode("60control")
    rig.change_(comments=((T0 + 90, "more"),))
    iid = rig.iid()
    rig.cad.accept(iid, {"type": "STRU", **WHO}) if status(rig, iid) == "queued" else None
    rig.put_on(iid, "E62")
    left_alone(rig, iid, ["E62"])


def test_a_pcfd_card_merged_into_a_60_control_call_makes_it_a_persons(rig):
    iid = own_call(rig)
    rig.at(100)
    rig.mode("pcfd")
    rig.paged(pid="p9", text="Port Chester Fire Department, respond to a fire alarm, 7 Made Up Lane.")
    [card] = [i["id"] for i in rig.incidents() if i["id"] != iid]
    rig.cad.sources.merge_page(card, iid, "Lt. Test")
    rig.at(200)
    rig.mode("60control")
    left_alone(rig, iid, ["E60", "R40"])


def test_a_call_begun_in_pcfd_mode_tracked_before_the_update_is_untracked(rig):
    iid = own_call(rig)
    db = rig.cad.store.db
    db.execute("INSERT INTO settings_audit (at, operator, section, key, old, new) VALUES (?, '', 'dispatch', 'dispatch_mode', "
               "?, ?)", (T0 - 100, json.dumps("60 Control dispatching"), json.dumps("PCFD dispatching")))
    db.execute("INSERT INTO settings_audit (at, operator, section, key, old, new) VALUES (?, '', 'dispatch', 'dispatch_mode', "
               "?, ?)", (T0 + 50, json.dumps("PCFD dispatching"), json.dumps("60 Control dispatching")))
    db.execute("DROP TABLE IF EXISTS auto_pcfd")
    restart(rig)
    left_alone(rig, iid, ["E60", "R40"])


def test_a_mode_set_with_no_record_of_when_it_began_is_taken_as_pcfd_before_it(rig):
    rig.cad.store.db.execute("INSERT OR REPLACE INTO settings_overrides (section, key, value, updated_at, operator) VALUES "
                             "('dispatch_mode', 'mode', ?, ?, '')", (json.dumps("60control"), T0 + 100))
    rig.at(150)
    rig.county(units=("R40",), times={"dispatched": T0 + 50})
    iid = rig.iid()
    rig.cad.accept(iid, {"type": "STRU", **WHO}) if status(rig, iid) == "queued" else None
    rig.put_on(iid, "E62")
    left_alone(rig, iid, ["E62"])


# -- the county shows it open again ------------------------------------------------------------------------------------


def test_open_again_puts_back_everything_the_close_released(rig):
    iid = mixed(rig)
    before = {n: rig.status(n) for n in on_call(rig, iid)}
    marks = rig.cad.store.q("SELECT field FROM manual_edits WHERE incident_id = ? ORDER BY field", (iid,))
    county_close(rig)
    assert on_call(rig, iid) == []
    county_opens(rig, 630, units=("R40",))
    assert status(rig, iid) == "active" and on_call(rig, iid) == sorted(before)
    assert {n: rig.status(n) for n in before} == before
    assert rig.cad.store.q("SELECT field FROM manual_edits WHERE incident_id = ? ORDER BY field", (iid,)) == marks
    rig.at(660)                                             # the same close again, the same time: it counts
    rig.change_(closed=True, times={"in_service": T0 + 590})
    assert status(rig, iid) == "closed" and on_call(rig, iid) == []


def test_open_again_puts_the_assumed_full_department_back_as_assumed(rig):
    full(rig)
    rig.at(100)
    county_close(rig)
    iid = rig.iid()
    county_opens(rig, 630)
    assert status(rig, iid) == "active" and rig.rigs() == sorted(PC)
    assert rig.cad.store.one("SELECT COUNT(*) AS n FROM full_rigs WHERE firm_at IS NOT NULL OR off != ''")["n"] == 0
    county_close(rig, 900)
    assert status(rig, iid) == "closed" and rig.on_call() == []


def test_a_drop_off_never_lets_the_until_close_a_notice_a_unit_was_sent_to(rig):
    iid = notice(rig, until=4 * 3600)
    rig.put_on(iid, "E62")
    by_hand(rig, "E62")
    by_hand(rig, "E60")
    rig.at(60)
    rig.change_(closed=True, extra=GONE)
    assert "no longer lists it: kept open until" in held_lines(rig, iid)[0]
    rig.at(4 * 3600 + 60)
    rig.cad.expire_until()
    assert status(rig, iid) in ("pending", "active")


def test_an_emergency_button_just_after_the_close_shows_which_call(rig):
    iid = own_call(rig)
    county_close(rig)
    rig.at(700)
    a = rig.cad.alarms.on_traffic(alarm_tx("307-9-t0", source="Fire/EMS 15", talkgroup=307, rig="E60", unit="E60 P1",
                                           radio_id="2391001", emergency=True, at=T0 + 700))
    assert a["incident_id"] == iid and status(rig, iid) == "closed"
    rig.at(1500)
    b = rig.cad.alarms.on_traffic(alarm_tx("307-9-t1", source="Fire/EMS 15", talkgroup=307, rig="R40", unit="R40 P1",
                                           radio_id="2391002", emergency=True, at=T0 + 1500))
    assert b["incident_id"] is None


def test_a_close_stored_but_never_applied_is_applied_once_after_a_restart(rig):
    iid = mixed(rig)
    real = rig.cad.auto.on_feed
    rig.cad.auto.on_feed = lambda iid: None
    county_close(rig)
    rig.cad.auto.on_feed = real
    assert status(rig, iid) == "active"
    restart(rig)
    wait(rig, 1500)
    assert status(rig, iid) == "closed" and on_call(rig, iid) == []
    undo(rig, iid, steps(rig, iid, "close")[0])
    wait(rig, 1500)
    assert status(rig, iid) == "active" and len(on_call(rig, iid)) == 5


@pytest.mark.parametrize("why", ["pcfd", "person"])
def test_a_stored_close_that_the_rules_refuse_is_never_applied(rig, why):
    iid = mixed(rig)
    if why == "person":
        county_close(rig, 300)
        undo(rig, iid, steps(rig, iid, "close")[0])
    else:
        rig.mode("pcfd")
    real = rig.cad.auto.on_feed
    rig.cad.auto.on_feed = lambda iid: None
    rig.at(600)
    rig.change_(closed=True, times={"in_service": T0 + 290}, comments=((T0 + 590, "x"),))
    rig.cad.auto.on_feed = real
    rig.at(700)
    rig.mode("60control")
    restart(rig)
    wait(rig, 1500)
    assert status(rig, iid) == "active" and len(on_call(rig, iid)) == 5


def test_an_older_close_replayed_after_the_county_reopened_it_closes_nothing(rig):
    iid = own_call(rig)
    county_close(rig, 600)
    county_opens(rig, 630)
    assert status(rig, iid) == "active"
    closed = next(json.loads(json.dumps(d)) for k, d in rig.sent if k == "source_event" and d["event"]["closed"])
    rig.cad.source_event(closed)
    wait(rig, 300)
    assert status(rig, iid) == "active" and on_call(rig, iid) == ["E60", "R40"]


# -- a queued county card from PCFD dispatching stays until a person takes it ------------------------------------------


def queued_card(rig, came="pcfd", eid="A1", units=(), **kw) -> int:
    """A county event left queued (no unit of ours and no page: nothing accepts it), come in under `came`."""
    rig.mode(came)
    rig.county(eid=eid, units=units, **kw)
    iid = rig.iid(eid)
    assert status(rig, iid) == "queued"
    return iid


def closed_text(rig, iid):
    return rig.cad.state() and next(i for i in rig.cad.state()["incidents"] if i["id"] == iid).get("county_closed")


def nags(rig, iid):
    from sizeup.cad import reminders
    cfg = reminders.config({"queued_on": True})
    return [c for c in reminders.candidates(cfg, rig.cad.state()["incidents"], [], rig.cad.lists) if c["iid"] == iid]


@pytest.mark.parametrize("came, at_close", [("pcfd", "pcfd"), ("pcfd", "60control"), ("60control", "pcfd")])
def test_a_card_from_pcfd_dispatching_stays_when_the_county_closes_it(rig, came, at_close):
    iid = queued_card(rig, came)
    rig.at(100)
    rig.mode(at_close)
    assert nags(rig, iid)
    county_close(rig)
    restart(rig)
    rig.mode("60control")
    wait(rig, 1500)
    assert status(rig, iid) == "queued" and closed_text(rig, iid) == T0 + 590 and not nags(rig, iid)
    assert [t for t in (e["text"] for e in rig.cad.full(iid)["events"]) if t.startswith("County closed ")]
    county_opens(rig, 2000)                                 # the same event again: the same card, open
    assert status(rig, iid) == "queued" and closed_text(rig, iid) is None and rig.iid() == iid and nags(rig, iid)
    county_close(rig, 2100)                                 # closed again, under 60 Control now: it still stays
    assert status(rig, iid) == "queued" and closed_text(rig, iid) == T0 + 2090


def test_a_card_from_60_control_closed_under_it_goes_as_before(rig):
    iid = queued_card(rig, "60control")
    county_close(rig)
    assert status(rig, iid) == "dismissed"


def test_a_drop_off_never_takes_a_pcfd_card_off(rig):
    iid = queued_card(rig)
    rig.at(600)
    rig.change_(closed=True, extra=GONE)
    wait(rig, 3600)
    assert status(rig, iid) == "queued" and closed_text(rig, iid) is None


def test_a_persons_dismiss_still_takes_it_off(rig):
    iid = queued_card(rig)
    county_close(rig)
    rig.cad.dismiss(iid, dict(WHO))
    assert status(rig, iid) == "dismissed"


@pytest.mark.parametrize("came, at_close", [("pcfd", "pcfd"), ("60control", "pcfd")])
def test_accepting_it_later_sends_no_rigs_and_pushes_nothing_new(rig, came, at_close):
    from sizeup.push import sources as push
    iid = queued_card(rig, came, units=("E60", "R40"), kind="NOBODYS")   # ours listed, a type nobody maps
    rig.at(100)
    rig.mode(at_close)
    county_close(rig)
    rig.mode("60control")
    rig.at(700)
    sent: list = []
    rig.cad.sources.on_new_feed = lambda *a: sent.append(a)
    assert not push.dispatches(rig.cad, rig.clock.t, 0)          # nothing more is said of the card
    rig.cad.accept(iid, {"type": "STRU", **WHO})
    wait(rig, 1500)
    assert status(rig, iid) == "pending" and on_call(rig, iid) == [] and not sent and not asks(rig, iid)
    [a] = push.dispatches(rig.cad, rig.clock.t, 0)               # an alert a phone already has may be updated, silently
    assert a.told_only and not a.escalation and not a.raised


def test_a_new_county_event_at_the_address_is_its_own_call(rig):
    iid = queued_card(rig)
    county_close(rig)
    rig.mode("60control")
    rig.at(900)
    rig.county(eid="B1", units=("E60",), kind="ALARM/COMM")
    other = rig.iid("B1")
    assert other != iid and status(rig, other) in ("pending", "active") and on_call(rig, other) == ["E60"]
    assert not [t for t in (e["text"] for e in rig.cad.full(other)["events"]) if "possibly the same" in t.lower()]
    assert rig.cad.store.one("SELECT COUNT(*) AS n FROM auto_possibly WHERE incident_id = ?", (other,))["n"] == 0


def test_a_later_page_at_the_address_is_its_own_card(rig):
    iid = queued_card(rig)
    county_close(rig)
    rig.at(900)
    rig.paged(pid="p7")
    others = [i for i in rig.incidents() if i["id"] != iid]
    assert len(others) == 1 and others[0]["status"] != "dismissed"
    assert not rig.cad.store.one("SELECT 1 AS x FROM source_reports WHERE source = 'paging' AND incident_id = ?", (iid,))


def test_the_same_events_page_heard_late_joins_the_card(rig):
    iid = queued_card(rig)
    county_close(rig)
    rig.at(900)
    rig.monitor = rig.monitor
    rig.cad.from_monitor(rig.monitor.on_page("p8", ["Port Chester FD"], parse(PAGE), at=T0 + 20))
    assert [i["id"] for i in rig.incidents() if i["status"] != "dismissed"] == [iid] and status(rig, iid) == "queued"


def test_the_update_leaves_open_cards_as_they_are(rig):
    iid = queued_card(rig)
    rig.cad.store.db.execute("DROP TABLE kept_cards")
    from sizeup.cad.sources import Sources
    Sources(rig.cad, clock=rig.clock, log=lambda m: None)
    county_close(rig)
    assert status(rig, iid) == "queued" and closed_text(rig, iid) == T0 + 590


def test_the_same_event_under_another_id_is_still_the_same_card(rig):
    iid = queued_card(rig)
    county_close(rig)
    rig.at(700)
    rig.county(eid="B1", units=(), kind="NOBODYS", aliases=("A1",))
    assert rig.iid("B1") == iid and status(rig, iid) == "queued" and closed_text(rig, iid) is None
    assert len(rig.incidents()) == 1


# -- open again: only units that did nothing since, and only soon after the close ---------------------------------------------


@pytest.mark.parametrize("did", ["another-call", "in-quarters"])
def test_open_again_leaves_a_unit_that_did_something_else_since(rig, did):
    iid = own_call(rig)
    county_close(rig)
    rig.at(700)
    if did == "another-call":
        rig.county(units=("R40",), eid="B1", location="88 Invented Avenue")
        county_close(rig, 900, eid="B1")
        assert status(rig, rig.iid("B1")) == "closed"
    else:
        rig.person("R40", "OS")
        rig.person("R40", "AV")
    county_opens(rig, 1000)
    assert status(rig, iid) == "active" and on_call(rig, iid) == ["E60"]
    assert rig.status("R40") == ("AQ" if did == "another-call" else "AV")      # never went (#1655); a person's stays


@pytest.mark.parametrize("after,back", [(29 * 60, ["E60", "R40"]), (31 * 60, [])])
def test_open_again_puts_units_back_only_within_30_minutes_of_the_close(rig, after, back):
    iid = own_call(rig)
    county_close(rig)
    county_opens(rig, 600 + after)
    assert status(rig, iid) in ("pending", "active") and on_call(rig, iid) == back


# -- an emergency button: only a rig that was on the call near the close ----------------------------------------------------


def button(rig, at, unit="E60", tid="307-9-t0"):
    rig.at(at)
    return rig.cad.alarms.on_traffic(alarm_tx(tid, source="Fire/EMS 15", talkgroup=307, rig=unit, unit=f"{unit} P1",
                                              radio_id="2391001", emergency=True, at=T0 + at))


def test_a_button_does_not_show_a_call_the_rig_left_hours_before_the_close(rig):
    iid = own_call(rig)
    rig.at(100)
    by_hand(rig, "E60")
    county_close(rig, 3 * 3600)
    assert status(rig, iid) == "closed" and button(rig, 3 * 3600 + 100)["incident_id"] is None


def test_a_button_does_not_show_a_call_a_full_department_rig_was_only_assumed_on(rig):
    full(rig)
    county_close(rig)
    assert status(rig, rig.iid()) == "closed" and button(rig, 700, "E62")["incident_id"] is None


# -- the update: a call begun under PCFD that is closed at that moment ------------------------------------------------------


def pcfd_before(rig, at=T0 + 50):
    """The record says PCFD dispatched until `at`: a call made before then began under it."""
    for t, old, new in ((T0 - 100, "60 Control dispatching", "PCFD dispatching"),
                        (at, "PCFD dispatching", "60 Control dispatching")):
        rig.cad.store.db.execute("INSERT INTO settings_audit (at, operator, section, key, old, new) VALUES (?, '', 'dispatch', "
                                 "'dispatch_mode', ?, ?)", (t, json.dumps(old), json.dumps(new)))


def test_a_pcfd_call_closed_at_the_update_and_reopened_is_not_closed_again(rig):
    iid = own_call(rig)
    county_close(rig)
    assert status(rig, iid) == "closed"                       # the hub before this rule
    pcfd_before(rig)
    rig.cad.store.db.execute("DROP TABLE IF EXISTS auto_pcfd")
    restart(rig)
    county_opens(rig, 630)
    assert status(rig, iid) == "active"
    county_close(rig, 900)
    assert status(rig, iid) == "active" and on_call(rig, iid) == ["E60", "R40"]


# -- a stored close and a spell of PCFD dispatching since -------------------------------------------------------------------


def stored_close(rig):
    real = rig.cad.auto.on_feed
    rig.cad.auto.on_feed = lambda iid: None
    county_close(rig)
    rig.cad.auto.on_feed = real


def test_a_stored_close_is_done_with_after_a_spell_of_pcfd(rig):
    iid = own_call(rig)
    stored_close(rig)
    rig.at(700)
    rig.mode("pcfd")
    rig.put_on(iid, "E62")
    rig.at(800)
    rig.mode("60control")
    restart(rig)
    wait(rig, 1500)
    assert status(rig, iid) == "active" and on_call(rig, iid) == ["E60", "E62", "R40"]


def test_one_call_that_fails_does_not_stop_the_other_stored_closes(rig):
    first = own_call(rig)
    rig.county(units=("E62",), eid="B1", location="88 Invented Avenue")
    second_ = rig.iid("B1")
    real = rig.cad.auto.on_feed
    rig.cad.auto.on_feed = lambda iid: None
    county_close(rig)
    county_close(rig, 601, eid="B1")
    rig.cad.auto.on_feed = real
    restart(rig)
    on = rig.cad.auto._on_feed

    def failing(iid):
        if iid == first:
            raise RuntimeError("made up")
        return on(iid)

    rig.cad.auto._on_feed = failing
    wait(rig, 100)
    assert status(rig, second_) == "closed" and status(rig, first) == "active"


# -- begun under PCFD: never closed or released, everything else as before ------------------------------------------------


def test_a_call_begun_in_pcfd_and_first_seen_after_the_switch_still_gets_units_and_statuses(rig):
    rig.mode("pcfd")
    rig.at(100)
    rig.mode("60control")
    rig.county(units=("R40",), times={"dispatched": T0 + 50})
    iid = rig.iid()
    assert status(rig, iid) == "active" and on_call(rig, iid) == ["R40"]       # accepted and dispatched as before
    rig.at(200)
    rig.change_(units=("R40", "E62"), unit_times={"E62": {"dispatched": T0 + 190, "responding": T0 + 200}})
    assert on_call(rig, iid) == ["E62", "R40"] and rig.status("E62") == "RS"
    rig.at(300)
    rig.change_(unit_times={"E62": {"dispatched": T0 + 190, "responding": T0 + 200, "in_service": T0 + 290}})
    assert on_call(rig, iid) == ["E62", "R40"]                                 # no release by the county
    left_alone(rig, iid, ["E62", "R40"])


def merged_pcfd_card(rig) -> tuple[int, int]:
    iid = own_call(rig)
    rig.at(100)
    rig.mode("pcfd")
    rig.paged(pid="p9", text="Port Chester Fire Department, respond to a fire alarm, 7 Made Up Lane.")
    [card] = [i["id"] for i in rig.incidents() if i["id"] != iid]
    rig.cad.sources.merge_page(card, iid, "Lt. Test")
    rig.at(200)
    rig.mode("60control")
    return iid, card


def test_after_a_merged_pcfd_card_the_county_still_adds_units_and_statuses(rig):
    iid, _ = merged_pcfd_card(rig)
    rig.at(300)
    rig.change_(units=("R40", "E60", "E62"), unit_times={"E62": {"dispatched": T0 + 290, "responding": T0 + 300}})
    assert "E62" in on_call(rig, iid) and rig.status("E62") == "RS"
    left_alone(rig, iid, ["E60", "E62", "R40"])


def test_unmerging_the_pcfd_card_gives_the_county_its_close_back(rig):
    iid, card = merged_pcfd_card(rig)
    rig.cad.store.reopen(card, "Lt. Test")
    rig.at(300)
    county_close(rig, 600)
    assert status(rig, iid) == "closed" and on_call(rig, iid) == []


@pytest.mark.parametrize("spell", [False, True])
def test_a_close_that_came_while_a_pcfd_card_was_merged_in_applies_after_the_unmerge(rig, spell):
    iid, card = merged_pcfd_card(rig)
    county_close(rig, 600)
    wait(rig, 300)
    assert status(rig, iid) == "active" and on_call(rig, iid) == ["E60", "R40"] and not asks(rig, iid)
    if spell:
        rig.mode("pcfd")
        rig.at(rig.clock.t - T0 + 30)
        rig.mode("60control")
    rig.cad.store.reopen(card, "Lt. Test")
    restart(rig)
    wait(rig, 300)
    if spell:
        assert status(rig, iid) == "active" and on_call(rig, iid) == ["E60", "R40"]
    else:
        assert status(rig, iid) == "closed" and on_call(rig, iid) == []
        undo(rig, iid, steps(rig, iid, "close")[0])
        wait(rig, 300)
        assert status(rig, iid) == "active"                  # once


def other_card(rig, at=300) -> int:
    rig.at(at)
    rig.county(units=(), eid="B1", location="88 Invented Avenue", kind="NOBODYS")
    return rig.iid("B1")


def folds(rig, at=900):
    """The county's B1 says A1 was the same event."""
    rig.at(at)
    rig.change_("B1", aliases=("A1",))


@pytest.mark.parametrize("closed", [False, True])
def test_a_kept_card_is_not_folded_into_a_dismissed_one(rig, closed):
    iid = queued_card(rig)
    if closed:
        county_close(rig, 100)
    other = other_card(rig)
    rig.cad.dismiss(other, WHO)
    assert status(rig, other) == "dismissed"
    folds(rig)
    assert status(rig, iid) == "queued"


def test_a_card_a_kept_one_folds_into_is_kept_too(rig):
    iid = queued_card(rig)
    rig.at(100)
    rig.mode("60control")
    other = other_card(rig)
    folds(rig)
    assert status(rig, iid) == "dismissed" and status(rig, other) == "queued"
    county_close(rig, 1200, eid="B1")
    assert status(rig, other) == "queued"


def test_a_60_control_card_folds_as_before(rig):
    iid = queued_card(rig, came="60control")
    other = other_card(rig)
    rig.cad.dismiss(other, WHO)
    folds(rig)
    assert status(rig, iid) == "dismissed"


def test_a_card_a_60_control_kept_card_folds_into_is_kept_too(rig):
    iid = queued_card(rig, came="60control")
    rig.at(50)                                               # (made before the switch, not at the same instant)
    rig.mode("pcfd")
    county_close(rig, 100)                                   # closed while PCFD dispatches: kept
    rig.at(200)
    rig.mode("60control")
    other = other_card(rig)
    folds(rig)
    assert status(rig, iid) == "dismissed" and status(rig, other) == "queued"
    county_close(rig, 1200, eid="B1")
    assert status(rig, other) == "queued"


def test_a_call_dispatched_by_pcfd_but_made_after_the_switch_is_marked_at_the_update(rig):
    rig.at(100)
    rig.county(units=("R40",), times={"dispatched": T0 + 40})
    iid = rig.iid()
    rig.cad.accept(iid, {"type": "STRU", **WHO}) if status(rig, iid) == "queued" else None
    rig.at(600)
    rig.change_(closed=True, times={"dispatched": T0 + 40, "in_service": T0 + 590})
    assert status(rig, iid) == "closed"                       # the hub before this rule
    pcfd_before(rig)
    rig.cad.store.db.execute("DROP TABLE IF EXISTS auto_pcfd")
    restart(rig)
    county_opens(rig, 630)
    assert status(rig, iid) == "active"
    county_close(rig, 900)
    assert status(rig, iid) == "active"


def asked_before_the_update(rig, iid, units="R40"):
    rig.cad.auto._step(iid, "close?", "county", f"County in service: close? (still on it: {units})", T0 + 200,
                       ref=str(T0 + 200), own_event=True)


def test_a_question_from_before_on_a_pcfd_call_never_closes_it(rig):
    iid = pcfd_call(rig)
    asked_before_the_update(rig, iid)
    rig.at(200)
    for name in ("R40", "E60"):
        by_hand(rig, name)
    wait(rig, 600)
    assert status(rig, iid) in ("pending", "active") and not steps(rig, iid, "close")


def test_a_question_from_before_on_a_pcfd_call_the_county_shows_over_stays_a_question(rig):
    iid = pcfd_call(rig)
    rig.at(600)
    rig.change_(closed=True, times={"dispatched": T0 + 50, "in_service": T0 + 590})
    asked_before_the_update(rig, iid)
    restart(rig)
    wait(rig, 600)
    assert status(rig, iid) in ("pending", "active") and set(on_call(rig, iid)) == {"R40", "E60"}


def test_a_pcfd_call_dropped_from_the_list_without_a_word_is_not_asked_about(rig):
    iid = pcfd_call(rig)
    rig.at(200)
    del rig.feed.events["A1"]
    wait(rig, 1800)
    assert not asks(rig, iid) and status(rig, iid) in ("pending", "active")


def test_a_pcfd_call_first_seen_late_is_not_asked_about_when_it_closes(rig):
    rig.mode("pcfd")
    rig.at(100)
    rig.mode("60control")
    rig.at(3000)
    rig.county(units=("R40",), times={"dispatched": T0 + 50})
    iid = rig.iid()
    rig.cad.accept(iid, {"type": "STRU", **WHO}) if status(rig, iid) == "queued" else None
    rig.at(3300)
    rig.change_(closed=True, times={"dispatched": T0 + 50, "in_service": T0 + 3290})
    assert rig.cad.auto.tracked(iid) and not asks(rig, iid) and status(rig, iid) in ("pending", "active")


def test_a_run_over_alone_releases_nothing_on_a_call_with_a_pcfd_card_merged_in(rig):
    iid = two_towns(rig, ("R40", "DPT239"), ("E60",))
    rig.at(100)
    rig.mode("pcfd")
    rig.paged(pid="p9", text="Port Chester Fire Department, respond to a fire alarm, 7 Made Up Lane.")
    [card] = [i["id"] for i in rig.incidents() if i["id"] != iid]
    rig.cad.sources.merge_page(card, iid, "Lt. Test")
    rig.at(200)
    rig.mode("60control")
    before = on_call(rig, iid)
    county_close(rig, 600, "C1")
    assert on_call(rig, iid) == before and "DPT239" in before


def pcfd_call(rig, units=("R40", "E60"), kind="ALARM/COMM") -> int:
    """Begun under PCFD (the county's dispatched time), first seen under 60 Control: tracked."""
    rig.mode("pcfd")
    rig.at(100)
    rig.mode("60control")
    rig.county(units=units, kind=kind, times={"dispatched": T0 + 50})
    iid = rig.iid()
    if status(rig, iid) == "queued":
        rig.cad.accept(iid, {"type": "STRU", **WHO})
    assert rig.cad.auto.tracked(iid) and set(units) - {"E9901"} <= set(on_call(rig, iid))     # (E9901: another town's)
    return iid


def never_closed(rig, iid):
    wait(rig, 3600)
    assert status(rig, iid) in ("pending", "active") and not asks(rig, iid) and not steps(rig, iid, "close")


def test_no_timer_closes_or_asks_about_a_pcfd_call(rig):
    iid = pcfd_call(rig)
    rig.at(200)
    for name in ("R40", "E60"):
        by_hand(rig, name)
    never_closed(rig, iid)


def test_a_pcfd_call_dropped_off_the_list_is_not_asked_about(rig):
    iid = pcfd_call(rig)
    rig.at(200)
    rig.change_(closed=True, extra=GONE)
    never_closed(rig, iid)


def test_a_unit_the_county_takes_off_a_pcfd_call_stays_on(rig):
    iid = pcfd_call(rig, units=("R40", "E60", "DPT239"))
    before = on_call(rig, iid)
    rig.at(200)
    rig.change_(units=("R40",))
    wait(rig, 600)
    assert on_call(rig, iid) == before


def test_county_words_of_mutual_aid_returned_release_nothing_on_a_pcfd_call(rig):
    iid = pcfd_call(rig, units=("R40", "E9901"), kind="MA/FIRE")
    rig.at(200)
    rig.change_(comments=((T0 + 195, "RETURN ALL MA COMPANIES"),))
    wait(rig, 100)
    assert "R40" in on_call(rig, iid) and not steps(rig, iid, "release?")


# -- a notice kept up, with the county's close (sizeup/cad/notices.py) -----------------------------------------------------

END = 4 * 3600


def said(rig, words) -> int:
    """A county notification with our units listed and these words as its comment."""
    rig.county(units=("R40", "E60"), kind="NOTIF", comments=((rig.clock.t, words),))
    return rig.iid()


def said_notice(rig, words="ALARM OFFLINE UNTIL {}", at=END):
    """A county notice with a unit sent on it, its end in the county's comment."""
    until = (T0 + at) // 60 * 60
    iid = said(rig, words.format(datetime.fromtimestamp(until, TZ).strftime("%H%M")))
    if status(rig, iid) == "queued":
        rig.cad.store.accept(iid, "Lt. Test")
    return iid, until


def past(rig, until):
    rig.at(until - T0 + 60)
    rig.cad.expire_until()


def test_the_countys_close_leaves_a_notice_the_comment_says_is_out_and_its_time_closes_it_over_a_restart(rig):
    iid, until = said_notice(rig)
    rig.put_on(iid, "E62")
    county_close(rig)
    assert status(rig, iid) in ("pending", "active") and on_call(rig, iid) == []
    assert rig.cad.notices.held(iid) and held_lines(rig, iid) and not asks(rig, iid)
    restart(rig)
    past(rig, until)
    assert status(rig, iid) == "closed"


def test_one_with_no_end_given_stays_up_after_the_countys_close(rig):
    iid, _ = said_notice(rig, words="ALARM OFFLINE")
    county_close(rig)
    assert status(rig, iid) in ("pending", "active") and held_lines(rig, iid)[0].endswith("kept open (no end time given)")


@pytest.mark.parametrize("words", ["CALLER WILL ADVISE", "ALARM BACK ONLINE"])
def test_the_countys_close_closes_a_notice_with_nothing_ahead(rig, words):
    iid, _ = said_notice(rig, words=words)
    county_close(rig)
    assert status(rig, iid) == "closed"


def test_the_county_opening_it_again_and_closing_it_again_keeps_the_hold_right(rig):
    iid, until = said_notice(rig)
    county_close(rig)
    county_opens(rig, 900)
    county_close(rig, 1200)
    assert status(rig, iid) in ("pending", "active") and rig.cad.notices.held(iid)
    past(rig, until)
    assert status(rig, iid) == "closed"
    assert len([t for t in (e["text"] for e in rig.cad.full(iid)["events"]) if t.startswith("Event closed")]) == 1


def test_undoing_a_release_on_a_held_one_keeps_it_until_the_unit_is_off(rig):
    iid, until = said_notice(rig)
    rig.put_on(iid, "E62")
    county_close(rig)
    step = next(s for s in steps(rig, iid, "status") + steps(rig, iid, "release") if not s["undone"])
    undo(rig, iid, step)
    assert on_call(rig, iid)
    past(rig, until)
    assert status(rig, iid) == "active"
    for name in on_call(rig, iid):
        by_hand(rig, name)
    rig.cad.expire_until()
    assert status(rig, iid) == "closed"


def test_a_card_merged_into_a_held_one_and_unmerged_leaves_the_hold(rig):
    iid, until = said_notice(rig)
    county_close(rig)
    rig.paged(pid="p9", text="Port Chester Fire Department, respond to a fire alarm, 7 Made Up Lane.")
    [card] = [i["id"] for i in rig.incidents() if i["id"] != iid]
    rig.cad.sources.merge_page(card, iid, "Lt. Test")
    rig.cad.merge(card, {"undo": True, **WHO})
    assert rig.cad.notices.held(iid) and status(rig, iid) in ("pending", "active")
    past(rig, until)
    assert status(rig, iid) == "closed"


def test_begun_under_pcfd_the_countys_time_closes_nothing_and_a_persons_does(rig):
    rig.mode("pcfd")
    until = (T0 + END) // 60 * 60
    iid = said(rig, f"ALARM OFFLINE UNTIL {datetime.fromtimestamp(until, TZ):%H%M}")
    rig.cad.store.accept(iid, "Lt. Test")
    rig.mode("60control")
    county_close(rig)
    assert status(rig, iid) in ("pending", "active")
    past(rig, until)
    assert status(rig, iid) in ("pending", "active") and rig.cad.store.incident(iid)["until_at"] == until
    rig.cad.update(iid, {"until_at": until + 600, **WHO})
    past(rig, until + 600)
    assert status(rig, iid) == "closed"


@pytest.mark.parametrize("came", ["pcfd", "before the switch back"])
def test_a_queued_card_from_pcfd_dispatching_stays_past_its_time_until_a_person_clears_it(rig, came):
    rig.mode("pcfd")
    until = (T0 + END) // 60 * 60
    iid = said(rig, f"ALARM OFFLINE UNTIL {datetime.fromtimestamp(until, TZ):%H%M}")
    assert status(rig, iid) == "queued"
    if came != "pcfd":
        rig.mode("60control")
    county_close(rig)
    card = next(i for i in rig.cad.state()["incidents"] if i["id"] == iid)
    assert card["county_closed"] and card["notice_info"]["title"].startswith("Alarm offline until ")
    past(rig, until)
    card = next(i for i in rig.cad.state()["incidents"] if i["id"] == iid)
    assert card["status"] == "queued" and card["county_closed"] and card["notice_info"]["title"].startswith("Alarm offline, ended")
    assert rig.cad.notices.waits(iid)
    rig.cad.dismiss(iid, {**WHO, "reason": "done"})
    assert status(rig, iid) == "dismissed"


@pytest.mark.parametrize("words", ["ROAD CLOSED UNTIL {}", "FIRE DRILL UNTIL {}", None])
def test_a_reopened_one_with_no_until_is_closed_by_the_countys_next_close(rig, words):
    until = (T0 + END) // 60 * 60
    iid = said(rig, words.format(f"{datetime.fromtimestamp(until, TZ):%H%M}") if words else "CALLER WILL ADVISE")
    if status(rig, iid) == "queued":
        rig.cad.store.accept(iid, "Lt. Test")
    rig.put_on(iid, "E62")
    if words:
        county_close(rig)
        past(rig, until)
        by_hand(rig, "E62")
        rig.cad.expire_until()
    else:
        county_close(rig)
    assert status(rig, iid) == "closed"
    at = until - T0 + 600
    rig.at(at)
    rig.cad.reopen(iid, WHO)
    wait(rig, 60)
    assert status(rig, iid) in ("pending", "active")          # the close from before the reopen: not again
    assert bool(words) == ("notice_info" in next(i for i in rig.cad.state()["incidents"] if i["id"] == iid)) or not words
    county_opens(rig, at + 300)
    county_close(rig, at + 900)
    assert status(rig, iid) == "closed"


def test_the_countys_words_of_an_end_leave_a_persons_time_on_a_pcfd_call(rig):
    rig.mode("pcfd")
    until = (T0 + END) // 60 * 60
    iid = said(rig, "CALLER WILL ADVISE")
    rig.cad.store.accept(iid, "Lt. Test")
    rig.cad.note(iid, {"text": f"ALARM OFFLINE UNTIL {datetime.fromtimestamp(until, TZ):%H%M}", **WHO})
    assert rig.cad.store.incident(iid)["until_at"] == until
    rig.mode("60control")
    rig.at(600)
    rig.change_(comments=((rig.clock.t - 600, "CALLER WILL ADVISE"), (rig.clock.t, "ALARM BACK ONLINE")))
    past(rig, until)
    assert status(rig, iid) == "closed"
