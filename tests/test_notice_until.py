"""A notice that stays up (sizeup/cad/notices.py) over the real report path: a feed's comments set its Until, the county's
close leaves it up, every event at its building says so. Invented places and words."""
from __future__ import annotations

import json
from datetime import datetime

import pytest
from jsonschema import Draft202012Validator

from sizeup.cad.autorelease import TIMED
from sizeup.cad.store import EXPIRED, TZ, CadError
from sizeup.push import sources as push_sources
from tests.openapi_spec import spec
from tests.test_api_v1_reads import get, v1_for
from tests.test_dispatch_modes import AutoRig
from tests.test_incident_sources import T0

ADDR, NEXT_DOOR = "12 Example Ave", "14 Example Ave"
pytestmark = pytest.mark.hand_dispatch_gate


@pytest.fixture
def rig(tmp_path):
    return AutoRig(tmp_path)


def clock(t: float) -> str:
    return datetime.fromtimestamp(t, TZ).strftime("%H%M")


def later(rig, hours: float) -> tuple[float, str]:
    """A whole minute `hours` from now, and how a comment writes it."""
    t = (rig.clock.t + hours * 3600) // 60 * 60
    return t, clock(t)


def put(rig, eid="N1", location=ADDR, comments=(), typ="NOTIF", **kw):
    rig.feed.put(eid, type=typ, location=location, times={"dispatched": rig.clock.t},
                 comments=tuple((rig.clock.t, c) for c in comments), **kw)
    rig.poll()
    return rig.iid(eid)


def say(rig, text, eid="N1"):
    rig.clock.t += 20
    rig.feed.comment(eid, rig.clock.t, text)
    rig.poll()


def county_close(rig, eid="N1", comment=None):
    rig.clock.t += 60
    if comment:
        rig.feed.comment(eid, rig.clock.t, comment)
    rig.feed.change(eid, times={"in_service": rig.clock.t}, closed=True)
    rig.poll()


def tick(rig):
    rig.cad.expire_until()


def inc(rig, iid):
    return next(i for i in rig.cad.state()["incidents"] if i["id"] == iid)


def lines(rig, iid):
    return [e["text"] for e in rig.cad.store.full(iid)["events"]]


def test_the_comment_sets_the_until_and_the_county_close_leaves_it_up(rig):
    until, words = later(rig, 3)
    n = put(rig, comments=(f"~ALARM OFFLINE UNTIL {words}HRS",))
    assert inc(rig, n)["until_at"] == until
    county_close(rig)
    got = inc(rig, n)
    assert got["status"] == "pending" and got["notice"] is True
    assert got["notice_info"] == {"what": "Alarm offline", "title": f"Alarm offline until {words[:2]}:{words[2:]}",
                                  "until_at": until, "open_ended": False}
    assert [t for t in lines(rig, n) if t.startswith("Until ")] == [f"Until {words[:2]}:{words[2:]}: from County feed comment"]
    assert any(f"kept open until {words[:2]}:{words[2:]}" in t for t in lines(rig, n))
    rig.clock.t = until + 1
    tick(rig)
    got = rig.cad.store.incident(n)
    assert (got["status"], got["disposition"]) == ("closed", EXPIRED)


@pytest.mark.parametrize("when", ["second report", "with the close"])
def test_a_comment_that_comes_later(rig, when):
    until, words = later(rig, 3)
    n = put(rig)
    if when == "second report":
        say(rig, f"ALARM OFFLINE UNTIL {words}")
        county_close(rig)
    else:
        county_close(rig, comment=f"ALARM OFFLINE UNTIL {words}")
    got = inc(rig, n)
    assert got["status"] == "pending" and got["until_at"] == until


def test_pcfd_mode_leaves_it_in_the_queue(rig):
    rig.mode("pcfd")
    until, words = later(rig, 3)
    n = put(rig, comments=(f"ALARM OFFLINE UNTIL {words}",))
    county_close(rig)
    assert inc(rig, n)["status"] == "queued" and inc(rig, n)["notice_info"]["until_at"] == until
    rig.clock.t = until + 1
    tick(rig)
    assert rig.cad.store.incident(n)["status"] == "queued"       # past its time: a person's to clear


def test_a_notice_that_says_nothing_of_the_kind_goes_with_the_county_as_before(rig):
    n = put(rig, comments=("CALLER WILL ADVISE",))
    county_close(rig)
    got = rig.cad.store.incident(n)
    assert got["status"] == "dismissed" and got["until_at"] is None
    rig.mode("pcfd")
    m = put(rig, "N2", "30 Example Ave", comments=("CREW THERE UNTIL 6",))
    county_close(rig, "N2")
    assert rig.cad.store.incident(m)["status"] == "queued"       # PCFD dispatching: a person's


def test_a_regular_call_is_never_touched(rig):
    c = put(rig, "C1", typ="ALARM/COMM", comments=("ALARM OFFLINE UNTIL 2300",))
    assert rig.cad.store.incident(c)["until_at"] is None and "notice_info" not in inc(rig, c)


def test_a_persons_until_stands(rig):
    n = put(rig)
    mine = (rig.clock.t + 9 * 3600) // 60 * 60
    rig.cad.update(n, {"until_at": mine, "operator": "Lt. Test"})
    say(rig, f"ALARM OFFLINE UNTIL {later(rig, 3)[1]}")
    assert rig.cad.store.incident(n)["until_at"] == mine
    assert inc(rig, n)["notice_info"]["until_at"] == mine
    say(rig, "BACK ONLINE")
    tick(rig)
    assert rig.cad.store.incident(n)["status"] == "queued"


def test_one_taken_off_by_a_person_stays_off(rig):
    n = put(rig, comments=(f"ALARM OFFLINE UNTIL {later(rig, 3)[1]}",))
    rig.cad.update(n, {"until_at": None, "operator": "Lt. Test"})
    say(rig, f"ALARM OFFLINE UNTIL {later(rig, 5)[1]}")
    assert rig.cad.store.incident(n)["until_at"] is None


def test_a_later_time_updates_it_and_a_replay_or_restart_changes_nothing(rig, tmp_path):
    n = put(rig, comments=(f"ALARM OFFLINE UNTIL {later(rig, 3)[1]}",))
    until, words = later(rig, 5)
    say(rig, f"NOW UNTIL {words}")
    assert rig.cad.store.incident(n)["until_at"] == until
    county_close(rig)
    row = lambda r: r.cad.store.one("SELECT * FROM notice_reads WHERE incident_id = ?", (n,))
    before = (row(rig), lines(rig, n))
    rig.cad.source_event([d for kind, d in rig.sent if kind == "source_event"][-1])     # the last report sent again
    rev = rig.cad.store.rev
    rig.cad.notices.scan(n)
    tick(rig)
    assert rig.cad.store.rev == rev and (row(rig), lines(rig, n)) == before
    again = AutoRig(tmp_path)                                  # a takeover: the same file
    again.clock.t = rig.clock.t
    again.cad.notices.scan(n)
    tick(again)
    assert again.cad.store.incident(n)["until_at"] == until and (row(again), lines(again, n)) == before
    assert inc(again, n)["notice_info"]["until_at"] == until


def test_no_end_time_stays_up_asks_after_12_hours_and_keep_quiets_it(rig):
    n = put(rig, comments=("ALARM TESTING TAKEN OFFLINE",))
    county_close(rig)
    got = inc(rig, n)
    assert got["status"] == "pending" and got["until_at"] is None
    assert got["notice_info"] == {"what": "Alarm offline", "title": "Alarm offline, no end time given",
                                  "until_at": None, "open_ended": True}
    assert "No end time given: from County feed comment" in lines(rig, n)
    rig.clock.t += 12 * 3600
    assert inc(rig, n)["notice_info"]["ask"] == "Still offline?"
    rig.cad.notices.answer(n, {"action": "keep", "operator": "Lt. Test"})
    assert "ask" not in inc(rig, n)["notice_info"]


def test_one_click_closes_it(rig):
    n = put(rig, comments=("ALARM ON TEST",))
    county_close(rig)
    rig.cad.notices.answer(n, {"action": "close", "operator": "Lt. Test"})
    assert rig.cad.store.incident(n)["status"] == "closed"
    with pytest.raises(CadError):
        rig.cad.notices.answer(n, {"action": "keep"})


def test_back_online_on_it_closes_it(rig):
    n = put(rig, comments=("UNABLE TO RESET, OFFLINE",))
    county_close(rig)
    rig.cad.note(n, {"text": "alarm co says back online", "operator": "Lt. Test"})
    tick(rig)
    assert rig.cad.store.incident(n)["status"] == "closed"


def test_back_online_before_the_county_closes_it_goes_as_before(rig):
    n = put(rig, comments=("ALARM OFFLINE",))
    say(rig, "ALARM BACK ONLINE")
    county_close(rig)
    tick(rig)
    assert rig.cad.store.incident(n)["status"] == "dismissed"


def test_back_online_in_a_new_notice_for_the_place_closes_it(rig):
    n = put(rig, comments=("ALARM OFFLINE",))
    county_close(rig)
    other = put(rig, "N9", NEXT_DOOR, comments=("ALARM OFFLINE",))
    county_close(rig, "N9")
    rig.clock.t += 3600
    put(rig, "N2", ADDR, comments=("ALARM BACK IN SERVICE",))
    tick(rig)
    assert rig.cad.store.incident(n)["status"] == "closed"
    assert rig.cad.store.incident(other)["status"] == "pending"


def test_every_event_at_the_building_says_so(rig):
    until, words = later(rig, 3)
    n = put(rig, comments=(f"ALARM OFFLINE UNTIL {words}",))
    county_close(rig)
    rig.clock.t += 600
    call = put(rig, "C1", ADDR + " APT 2", typ="ALARM/COMM")
    away = put(rig, "C2", NEXT_DOOR, typ="ALARM/COMM")
    want = [{"incident_id": n, "title": f"Alarm offline until {words[:2]}:{words[2:]}", "until_at": until, "open_ended": False}]
    assert inc(rig, call)["place_notices"] == want and rig.cad.full(call)["place_notices"] == want
    assert "place_notices" not in inc(rig, away) and "place_notices" not in inc(rig, n)
    assert [x["incident_id"] for x in rig.cad.notices.at_address(ADDR)] == [n]
    rig.clock.t = until + 1
    tick(rig)
    assert "place_notices" not in inc(rig, call)


def test_coverage_and_a_street_alone_are_tied_to_nothing(rig):
    a = put(rig, "N1", ADDR, comments=("E99 IS COVERING SAMPLEVILLE UNTIL 2300",))
    b = put(rig, "N2", "Example Ave", comments=("ALARM OFFLINE",))
    c = put(rig, "N3", "Example Ave / Sample St", comments=("ALARM OFFLINE",))
    for eid, iid in (("N1", a), ("N2", b), ("N3", c)):
        county_close(rig, eid)
        assert inc(rig, iid)["status"] == "pending"
    for eid, loc in (("C1", ADDR), ("C2", "Example Ave"), ("C3", "Example Ave / Sample St")):
        assert "place_notices" not in inc(rig, put(rig, eid, loc, typ="SERVICE"))


def test_a_notice_that_becomes_a_call_drops_it(rig):
    n = put(rig, comments=(f"ALARM OFFLINE UNTIL {later(rig, 3)[1]}",))
    call = put(rig, "C1", ADDR, typ="ALARM/COMM")
    rig.cad.update(n, {"emergency": True, "operator": "Lt. Test"})
    assert "notice_info" not in inc(rig, n) and "place_notices" not in inc(rig, call)


# -- the app's API ---------------------------------------------------------------------------------------------------------

def answers(rig, *ids):
    """Every answer that carries an incident: {id: [the list's, the snapshot's, the detail's]}, each against the spec."""
    v1 = v1_for(rig.cad)
    schemas = spec()["paths"]
    out = {}
    listed = get(v1, "/api/v1/incidents")[1]["items"]
    snap = get(v1, "/api/v1/snapshot")[1]["incidents"]
    ref = lambda p: schemas[p]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    for path, url in (("/api/v1/incidents", "/api/v1/incidents"), ("/api/v1/snapshot", "/api/v1/snapshot")):
        assert not [e.message for e in Draft202012Validator(ref(path)).iter_errors(get(v1, url)[1])]
    for iid in ids:
        detail = get(v1, f"/api/v1/incidents/{iid}")[1]
        assert not [e.message for e in Draft202012Validator(ref("/api/v1/incidents/{id}")).iter_errors(detail)]
        out[iid] = [next((i for i in listed if i["id"] == str(iid)), None),
                    next((i for i in snap if i["id"] == str(iid)), None), detail]
        for got in out[iid]:
            assert got is None or got.get("notice") is None or got["notice"] is True
    return out


def rev(rig, iid):
    return next(i for i in get(v1_for(rig.cad), "/api/v1/incidents")[1]["items"] if i["id"] == str(iid))["rev"]


def test_the_api_says_it_the_same_everywhere_and_moves_the_revs(rig):
    call = put(rig, "C1", ADDR, typ="ALARM/COMM")
    plain = rev(rig, call)
    until, words = later(rig, 3)
    n = put(rig, comments=(f"ALARM OFFLINE UNTIL {words}",))
    county_close(rig)
    with_notice, first = rev(rig, call), rev(rig, n)
    assert with_notice != plain
    got = answers(rig, n, call)
    title = f"Alarm offline until {words[:2]}:{words[2:]}"
    for x in got[n]:
        assert x["notice"] is True and x["status"] == "pending" and x["until_at"] == until
        assert x["notice_info"] == {"what": "Alarm offline", "title": title, "until_at": until, "open_ended": False}
    for x in got[call]:
        assert "notice" not in x and x["place_notices"] == [
            {"incident_id": str(n), "title": title, "until_at": until, "open_ended": False}]
    say(rig, f"NOW UNTIL {later(rig, 6)[1]}")
    assert rev(rig, n) != first and rev(rig, call) != with_notice
    say(rig, "BACK ONLINE")
    tick(rig)
    assert rev(rig, call) != with_notice
    got = answers(rig, n, call)
    assert all("place_notices" not in x for x in got[call] if x)
    assert all("notice_info" not in x for x in got[n] if x)


def test_an_open_ended_one_validates_too(rig):
    n = put(rig, comments=("ALARM ON TEST",))
    county_close(rig)
    for x in answers(rig, n)[n]:
        assert x["notice_info"] == {"what": "Alarm on test", "title": "Alarm on test, no end time given",
                                    "until_at": None, "open_ended": True}


def test_it_can_still_be_acknowledged_after_the_county_closed_it(rig, tmp_path):
    from sizeup.responders import CallClosed
    from tests.test_responders import Hub
    n = put(rig, comments=(f"ALARM OFFLINE UNTIL {later(rig, 3)[1]}",))
    county_close(rig)
    hub = Hub(tmp_path, cad=rig.cad, clock=rig.clock)
    person = next(iter(hub.id.values()))
    ack = lambda seq: hub.r.acknowledge(person, "phone", n, {"seq": seq, "age_s": 0}, rig.cad.store.notice(n))
    assert ack(1)["result"] == "applied"
    rig.clock.t += 4 * 3600
    tick(rig)
    person = list(hub.id.values())[1]
    with pytest.raises(CallClosed):
        ack(2)


def test_the_alerts_stay_as_they_were(rig):
    n = put(rig)
    alerts = lambda: [(a.id, a.title, a.body, a.ended, a.raised) for a in push_sources.dispatches(rig.cad, rig.clock.t, 0)]
    before = alerts()
    say(rig, f"ALARM OFFLINE UNTIL {later(rig, 3)[1]}")
    say(rig, f"NOW UNTIL {later(rig, 5)[1]}")
    county_close(rig)
    assert alerts() == before and "OFFLINE" not in json.dumps(before)


# -- it never holds back a real call ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("closed_by_county", [False, True])
def test_a_new_call_at_the_building_is_accepted_and_never_the_same_as_the_notice(rig, closed_by_county):
    n = put(rig, comments=(f"ALARM OFFLINE UNTIL {later(rig, 3)[1]}",))
    if closed_by_county:
        county_close(rig)
    rig.clock.t += 600
    call = put(rig, "C1", ADDR, typ="ALARM/COMM", units=("E60",))
    assert inc(rig, call)["status"] in ("pending", "active")
    assert not [t for i in (n, call) for t in lines(rig, i) if "ossibly the same" in t]
    assert rig.cad.sources.match_all("paging", rig.clock.t, ADDR, ["E60"], "ALARM") [0]["id"] == call


def test_a_page_at_the_building_never_lands_on_the_notice(rig):
    n = put(rig, comments=("ALARM OFFLINE",))
    county_close(rig)
    best, near = rig.cad.sources.match_all("paging", rig.clock.t, ADDR, ["E60"], "ALARM")
    assert best is None and near == []


def test_a_call_noted_with_it_before_it_was_read_is_not_held_back(rig):
    n = put(rig)                                             # pending or queued, nothing read yet
    rig.cad.store.accept(n, "test")
    call = put(rig, "C1", ADDR, typ="ALARM/COMM")
    say(rig, "ALARM OFFLINE")
    assert rig.cad.auto._possibly_open(call) is None


def test_no_not_accepted_reminder_while_it_waits_in_pcfd_mode(rig):
    rig.mode("pcfd")
    n = put(rig, comments=("ALARM OFFLINE",))
    rig.clock.t += 3600
    keys = [i["key"] for i in rig.cad.reminders.items(rig.cad.store.incidents(), rig.cad.store.units())]
    assert f"queued:{n}" not in keys


def test_a_queued_one_with_a_persons_until_is_not_dismissed_and_expires(rig):
    n = put(rig)
    until = (rig.clock.t + 3 * 3600) // 60 * 60
    rig.cad.update(n, {"until_at": until, "operator": "Lt. Test"})
    county_close(rig)
    assert inc(rig, n)["status"] == "queued"                 # a person's edit: theirs to accept or dismiss
    rig.clock.t = until + 1
    tick(rig)
    assert rig.cad.store.incident(n)["status"] == "dismissed"


def test_taking_the_until_off_a_held_one_closes_it(rig):
    n = put(rig, comments=(f"ALARM OFFLINE UNTIL {later(rig, 3)[1]}",))
    county_close(rig)
    tick(rig)
    assert rig.cad.store.incident(n)["status"] == "pending"
    rig.cad.update(n, {"until_at": None, "operator": "Lt. Test"})
    tick(rig)
    assert rig.cad.store.incident(n)["status"] == "closed"
    rig.cad.reopen(n, {"operator": "Lt. Test"})
    tick(rig)
    assert rig.cad.store.incident(n)["status"] in ("pending", "active")


def test_one_reopened_after_back_online_stays_open(rig):
    n = put(rig, comments=("ALARM OFFLINE",))
    county_close(rig)
    rig.cad.note(n, {"text": "back online", "operator": "Lt. Test"})
    tick(rig)
    rig.cad.reopen(n, {"operator": "Lt. Test"})
    tick(rig)
    assert rig.cad.store.incident(n)["status"] in ("pending", "active")


def test_hydrants_back_in_another_notice_there_leave_the_alarm_notice_up(rig):
    n = put(rig, comments=("ALARM OFFLINE",))
    county_close(rig)
    put(rig, "N2", ADDR, comments=("HYDRANT #12 BACK IN SERVICE", "E60 BACK IN SERVICE"))
    tick(rig)
    assert rig.cad.store.incident(n)["status"] == "pending"


def test_keep_asks_again_after_24_hours(rig):
    n = put(rig, comments=("ALARM ON TEST",))
    county_close(rig)
    rig.clock.t += 12 * 3600
    rig.cad.notices.answer(n, {"action": "keep", "operator": "Lt. Test"})
    rig.clock.t += 24 * 3600 - 60
    assert "ask" not in inc(rig, n)["notice_info"]
    rig.clock.t += 120
    assert inc(rig, n)["notice_info"]["ask"] == "Still offline?"
    rig.cad.notices.answer(n, {"action": "keep", "operator": "Lt. Test"})
    assert "ask" not in inc(rig, n)["notice_info"]


# -- the title names the day when the end is not today ------------------------------------------------------------------------

def local(*ymdhm) -> float:
    return datetime(*ymdhm, tzinfo=TZ).timestamp()


@pytest.mark.parametrize("now, until, words", [
    ((2027, 1, 3, 23, 50), (2027, 1, 3, 23, 55), "23:55"),
    ((2027, 1, 3, 23, 50), (2027, 1, 4, 8, 0), "Mon 08:00"),
    ((2027, 1, 4, 0, 1), (2027, 1, 4, 8, 0), "08:00"),
    ((2027, 1, 3, 9, 0), (2027, 1, 9, 8, 0), "Sat 08:00"),
    ((2027, 1, 3, 9, 0), (2027, 1, 10, 8, 0), "01/10 08:00"),       # a week away: the date
    ((2027, 3, 13, 23, 30), (2027, 3, 14, 8, 0), "Sun 08:00"),      # the clocks go forward that night
    ((2027, 3, 14, 0, 30), (2027, 3, 14, 8, 0), "08:00"),
    ((2027, 11, 6, 23, 30), (2027, 11, 7, 8, 0), "Sun 08:00"),      # ... and back
])
def test_day_names(now, until, words):
    from sizeup.cad.notices import day_time
    assert day_time(local(*until), local(*now)) == words


def test_the_title_turns_at_midnight_with_no_report_and_the_phones_hear_of_it(rig):
    rig.clock.t = local(2027, 1, 3, 23, 0)
    n = put(rig, comments=("ALARM OFFLINE UNTIL 0800",))
    call = put(rig, "C1", ADDR, typ="ALARM/COMM")
    county_close(rig)
    title = lambda: inc(rig, n)["notice_info"]["title"]
    assert title() == "Alarm offline until Mon 08:00"
    assert inc(rig, call)["place_notices"][0]["title"] == title()
    assert rig.cad.notices.at_address(ADDR)[0]["title"] == title()
    assert "Until Mon 08:00: from County feed comment" in lines(rig, n)
    assert any(t.endswith("kept open until Mon 08:00") for t in lines(rig, n))
    tick(rig)
    before = (rig.cad.store.state_rev, rev(rig, n), rev(rig, call))
    tick(rig)
    assert rig.cad.store.state_rev == before[0]               # the same day: nothing to tell
    rig.clock.t = local(2027, 1, 4, 0, 0) + 5
    tick(rig)
    assert rig.cad.store.state_rev != before[0]
    assert title() == "Alarm offline until 08:00"
    assert rev(rig, n) != before[1] and rev(rig, call) != before[2]
    after = rig.cad.store.state_rev
    tick(rig)
    assert rig.cad.store.state_rev == after


@pytest.mark.parametrize("unit_on_it", [False, True])
def test_the_line_on_other_calls_ends_exactly_at_the_time_with_no_report(rig, unit_on_it):
    until, words = later(rig, 3)
    n = put(rig, comments=(f"ALARM OFFLINE UNTIL {words}",))
    county_close(rig)
    if unit_on_it:                                           # then the notice itself stays open: the line still goes
        e60 = next(u["id"] for u in rig.cad.store.units() if u["name"] == "E60")
        rig.cad.store.assign(n, [e60], "Lt. Test", attach=True)
    call = put(rig, "C1", ADDR, typ="ALARM/COMM")
    rig.clock.t = until - 1
    tick(rig)
    assert inc(rig, call)["place_notices"] and answers(rig, call)[call][2]["place_notices"]
    before = (rig.cad.store.state_rev, rev(rig, call))
    rig.clock.t = until
    tick(rig)
    assert "place_notices" not in inc(rig, call) and "place_notices" not in rig.cad.full(call)
    assert all("place_notices" not in x for x in answers(rig, call)[call] if x)
    assert rig.cad.notices.at_address(ADDR) == []
    assert rig.cad.store.state_rev != before[0] and rev(rig, call) != before[1]     # the phones hear of it
    assert rig.cad.store.incident(n)["status"] == ("active" if unit_on_it else "closed")


# -- a notice made by hand, and every kind of notice, in both modes ---------------------------------------------------------

MODES = pytest.mark.parametrize("mode", ["60control", "pcfd"])


def by_hand(rig, mode, kind="ALARM-OFF", hours=3, remarks="", address=ADDR):
    rig.mode(mode)
    until = (rig.clock.t + hours * 3600) // 60 * 60 if hours else None
    n = rig.cad.create({"type": "NOTIF", "address": address, "until_at": until, "remarks": remarks, "operator": "Lt. Test",
                        **({"kind": kind} if kind else {})})["id"]
    return n, until


def fire(rig, eid="C1"):
    return put(rig, eid, ADDR, typ="ALARM/COMM")


def hm(rig, t):
    from sizeup.cad.notices import day_time
    return day_time(t, rig.clock.t)


def title_of(rig, n):
    return inc(rig, n)["notice_info"]["title"]


@MODES
def test_sub_type_address_and_until_are_enough(rig, mode):
    n, until = by_hand(rig, mode)
    title = f"Alarm offline until {hm(rig, until)}"
    assert inc(rig, n)["notice_info"] == {"what": "Alarm offline", "title": title, "until_at": until, "open_ended": False}
    call = fire(rig)
    assert inc(rig, call)["place_notices"] == [{"incident_id": n, "title": title, "until_at": until, "open_ended": False}]
    for x in answers(rig, n)[n]:
        assert x["notice_info"]["title"] == title
    assert answers(rig, call)[call][2]["place_notices"][0]["title"] == title
    rig.clock.t = until
    tick(rig)
    assert "place_notices" not in inc(rig, call) and rig.cad.store.incident(n)["status"] == "closed"


@pytest.mark.parametrize("kind, name", [
    ("SPRINKLER", "Sprinkler offline"), ("ALARM-TEST", "Alarm on test"), ("HYD-OOS", "Hydrants OOS"),
    ("ROAD", "Road closure"), ("WATER-MAIN", "Water main"), ("UTILITY", "Gas / utility work"),
    ("TRAINING", "Drill / training"),
])
@MODES
def test_every_sub_type_is_named_and_on_the_buildings_calls(rig, mode, kind, name):
    n, until = by_hand(rig, mode, kind=kind)
    assert title_of(rig, n) == f"{name} until {hm(rig, until)}"
    assert inc(rig, fire(rig))["place_notices"][0]["title"] == title_of(rig, n)


@pytest.mark.parametrize("words, name", [
    ("HYDRANT 12 OOS", "Hydrants OOS"), ("ROAD CLOSED", "Road closure"), ("WATER MAIN BREAK", "Water main"),
    ("ACME GAS VENTING", "Gas / utility work"), ("LIVE BURN TRAINING", "Drill / training"),
    ("SPRINKLER OFFLINE", "Sprinkler offline"), ("ALARM ON TEST", "Alarm on test"), ("BANNER GOING UP", "Notice"),
    ("ROAD CLOSED FOR GAS WORK", "Notice"),
])
def test_the_countys_category_is_never_the_title(rig, words, name):
    until, hhmm = later(rig, 3)
    n = put(rig, typ="NOTIF/FIRE", comments=(f"{words} UNTIL {hhmm}HRS",))
    county_close(rig)
    assert title_of(rig, n) == f"{name} until {hm(rig, until)}"
    assert inc(rig, fire(rig))["place_notices"][0]["title"] == title_of(rig, n)


def test_coverage_and_units_news_are_on_no_call(rig):
    a = put(rig, "N1", comments=("E99 IS COVERING SAMPLEVILLE UNTIL 2350",))
    b = put(rig, "N2", comments=("E99 OOS UNTIL 2350",))
    for eid in ("N1", "N2"):
        county_close(rig, eid)
    assert inc(rig, a)["notice_info"] and inc(rig, b)["notice_info"]
    assert "place_notices" not in inc(rig, fire(rig))


@MODES
def test_the_until_alone_is_enough(rig, mode):
    n, until = by_hand(rig, mode, kind="")
    assert title_of(rig, n) == f"Notice until {hm(rig, until)}"
    assert inc(rig, fire(rig))["place_notices"]


@pytest.mark.parametrize("kind, name, question", [("ALARM-OFF", "Alarm offline", "Still offline?"),
                                                  ("ROAD", "Road closure", "Still on?"), ("", "Notice", "Still on?")])
@MODES
def test_no_until_is_no_end_time_given_and_waits_for_nobody(rig, mode, kind, name, question):
    n, _ = by_hand(rig, mode, kind=kind, hours=0)
    call = fire(rig)
    assert title_of(rig, n) == f"{name}, no end time given"
    assert inc(rig, call)["place_notices"][0]["open_ended"] is True
    rig.clock.t += 40 * 3600
    rig.mode("pcfd" if mode == "60control" else "60control")
    tick(rig)
    rig.mode(mode)
    tick(rig)
    assert rig.cad.store.incident(n)["status"] == "pending" and inc(rig, n)["notice_info"]["ask"] == question
    rig.cad.notices.answer(n, {"action": "keep", "operator": "Lt. Test"})
    assert "ask" not in inc(rig, n)["notice_info"] and inc(rig, n)["notice_info"]["open_ended"] is True
    rig.cad.notices.answer(n, {"action": "close", "operator": "Lt. Test"})
    assert rig.cad.store.incident(n)["status"] == "closed"


def test_a_countys_other_kind_with_no_time_goes_with_the_county(rig):
    n = put(rig, typ="NOTIF/FIRE", comments=("ROAD CLOSED",))
    county_close(rig)
    assert rig.cad.store.incident(n)["status"] == "dismissed"


@MODES
def test_words_typed_too_and_the_persons_until_and_sub_type_win(rig, mode):
    n, until = by_hand(rig, mode, remarks="SPRINKLER OFFLINE UNTIL 2350")
    assert title_of(rig, n) == f"Alarm offline until {hm(rig, until)}"
    rig.cad.note(n, {"text": "back online", "operator": "Lt. Test"})
    tick(rig)
    assert inc(rig, n)["notice_info"]["until_at"] == until


@pytest.mark.parametrize("where", ["on it", "in another notice there"])
def test_back_online_closes_a_hand_made_one_with_no_end(rig, where):
    n, _ = by_hand(rig, "pcfd", hours=0)
    rig.clock.t += 600
    if where == "on it":
        rig.cad.note(n, {"text": "back online", "operator": "Lt. Test"})
    else:
        put(rig, "N2", ADDR, comments=("ALARM BACK ONLINE",))
    tick(rig)
    assert rig.cad.store.incident(n)["status"] == "closed"


def test_alarm_back_online_elsewhere_leaves_a_road_closure(rig):
    n, _ = by_hand(rig, "pcfd", kind="ROAD", hours=0)
    rig.clock.t += 600
    put(rig, "N2", ADDR, comments=("ALARM BACK ONLINE",))
    tick(rig)
    assert rig.cad.store.incident(n)["status"] == "pending"


@MODES
def test_changing_the_until_or_closing_early_reaches_the_open_calls_at_once(rig, mode):
    n, until = by_hand(rig, mode)
    call = fire(rig)
    rig.cad.update(n, {"until_at": until + 3600, "operator": "Lt. Test"})
    assert inc(rig, call)["place_notices"][0]["until_at"] == until + 3600
    rig.cad.close(n, {"disposition": rig.cad.store.lists.disposition_codes[0], "operator": "Lt. Test"})
    assert "place_notices" not in inc(rig, call)


def test_choosing_the_sub_type_later_names_it(rig):
    n, until = by_hand(rig, "pcfd", kind="")
    call = fire(rig)
    rig.cad.notif.set_kind(n, {"kind": "UTILITY", "operator": "Lt. Test"})
    assert inc(rig, call)["place_notices"][0]["title"].startswith("Gas / utility work until")


@MODES
def test_the_countys_own_later_one_gives_one_line(rig, mode):
    n, until = by_hand(rig, mode, hours=2)
    call = fire(rig)
    end, words = later(rig, 4)
    put(rig, "N9", ADDR, comments=(f"ALARM OFFLINE UNTIL {words}",))
    got = inc(rig, call)["place_notices"]
    assert len(got) == 1
    ends = [i["notice_info"]["until_at"] for i in rig.cad.state()["incidents"] if i.get("notice_info")]
    assert got[0]["until_at"] == max(ends) and len(rig.cad.notices.at_address(ADDR)) == 1


def test_a_kind_is_only_a_notifications(rig):
    with pytest.raises(CadError):
        rig.cad.create({"type": "ALARM", "address": ADDR, "kind": "ALARM-OFF", "operator": "Lt. Test"})
    with pytest.raises(CadError):
        rig.cad.create({"type": "NOTIF", "address": ADDR, "kind": "NOPE", "operator": "Lt. Test"})


def test_the_new_incident_form_offers_the_sub_types():
    from pathlib import Path
    js = (Path(__file__).resolve().parent.parent / "sizeup/web/static/cad.js").read_text()
    assert "function newSubtypes()" in js and "body.kind =" in js


@MODES
def test_the_countys_later_time_extends_a_hand_made_one_it_joins_and_never_shortens_it(rig, mode):
    n, until = by_hand(rig, mode, hours=2)
    end, words = later(rig, 4)
    m = put(rig, "N9", ADDR, comments=(f"ALARM OFFLINE UNTIL {words}",))
    assert m == n and rig.cad.store.incident(n)["until_at"] == end
    say(rig, f"NOW UNTIL {later(rig, 5)[1]}", "N9")
    assert rig.cad.store.incident(n)["until_at"] > end
    county_close(rig, "N9")
    tick(rig)
    assert rig.cad.store.incident(n)["status"] == "pending"
    other, mine = by_hand(rig, mode, hours=6, address=NEXT_DOOR)
    put(rig, "N8", NEXT_DOOR, comments=(f"ALARM OFFLINE UNTIL {later(rig, 1)[1]}",))
    assert rig.cad.store.incident(other)["until_at"] == mine


def test_a_hydrant_notice_with_no_time_keeps_its_own_hold_and_name(rig):
    n, _ = by_hand(rig, "pcfd", kind="HYD-OOS", hours=0)
    assert "notice_info" not in inc(rig, n)


# -- queued while PCFD dispatches: it waits for a person ---------------------------------------------------------------------

def queued_under_pcfd(rig, when):
    until, words = later(rig, 3)
    if when == "came in":
        rig.mode("pcfd")
        n = put(rig, comments=(f"ALARM OFFLINE UNTIL {words}",))
    else:                                                    # came in under 60 Control, the county closed it under PCFD
        n = put(rig, comments=(f"ALARM OFFLINE UNTIL {words}",))
        rig.mode("pcfd")
        county_close(rig)
    tick(rig)
    return n, until, words


@pytest.mark.parametrize("when", ["came in", "closed"])
@pytest.mark.parametrize("then", ["pcfd", "60control"])
def test_a_queued_one_under_pcfd_stays_until_a_person_clears_it(rig, when, then):
    n, until, words = queued_under_pcfd(rig, when)
    assert inc(rig, n)["status"] == "queued"
    call = put(rig, "C1", ADDR, typ="ALARM/COMM")
    assert inc(rig, call)["place_notices"]
    rig.mode(then)
    if when == "came in":
        county_close(rig)
    rig.clock.t = until + 1
    before = rig.cad.store.state_rev
    tick(rig)
    got = inc(rig, n)
    assert got["status"] == "queued"
    assert got["notice_info"] == {"what": "Alarm offline", "title": f"Alarm offline, ended {words[:2]}:{words[2:]}",
                                  "until_at": until, "open_ended": False}
    assert "place_notices" not in inc(rig, call) and rig.cad.store.state_rev != before
    for x in answers(rig, n)[n]:
        assert x["notice_info"]["title"] == got["notice_info"]["title"]
    rig.cad.dismiss(n, {"operator": "Lt. Test"})
    assert rig.cad.store.incident(n)["status"] == "dismissed"


# -- the kinds and their two choices are Settings' (Settings > Lists), not the code's ------------------------------------

def post(rig, section, **body):
    return rig.cad.settings.post(section, {"operator": "Lt. Test", **body})


def add_kind(rig, code="ELEVATOR", name="Elevator out"):
    post(rig, "notification_kinds", action="add", code=code, item={"name": name})


def choose(rig, key, **choice):
    post(rig, "notice_choices", action="set", key=key, **choice)


def test_an_added_kind_is_named_by_its_own_name_and_starts_as_no_and_building(rig):
    add_kind(rig)
    n, until = by_hand(rig, "pcfd", kind="ELEVATOR")
    assert title_of(rig, n) == f"Elevator out until {hm(rig, until)}"
    assert inc(rig, fire(rig))["place_notices"]
    assert rig.cad.lists.notice_choice("kind:ELEVATOR") == {"stays": False, "about": "building"}


def test_an_added_subtype_ticked_notice_names_it(rig):
    post(rig, "event_subtypes", action="add", code="ELEV", item={"name": "Elevator out"})
    post(rig, "type_subtypes", action="set", type="SERVICE", subtypes=["ELEV"])
    post(rig, "event_class", action="set", key="SERVICE/ELEV", value="non-emergency")
    post(rig, "event_notice", action="set", key="SERVICE/ELEV", value="notice")
    until, hhmm = later(rig, 3)
    n = put(rig, typ="SERVICE/ELEV", comments=(f"UNTIL {hhmm}",))
    county_close(rig)
    assert title_of(rig, n) == f"Elevator out until {hm(rig, until)}"
    choose(rig, "SERVICE/ELEV", about="department")
    assert "place_notices" not in inc(rig, fire(rig))


def test_a_rename_reaches_the_titles_the_comments_name_too(rig):
    until, hhmm = later(rig, 3)
    n = put(rig, typ="NOTIF/FIRE", comments=(f"ROAD CLOSED UNTIL {hhmm}",))
    county_close(rig)
    post(rig, "notification_kinds", action="edit", code="ROAD", item={"name": "Street shut"})
    assert title_of(rig, n) == f"Street shut until {hm(rig, until)}"


@pytest.mark.parametrize("about, lines_", [("building", 1), ("street", 1), ("department", 0)])
def test_about_changed_while_one_is_up(rig, about, lines_):
    n, _ = by_hand(rig, "pcfd", kind="ROAD")
    call = fire(rig)
    choose(rig, "kind:ROAD", about=about)
    assert len(inc(rig, call).get("place_notices", [])) == lines_ and len(rig.cad.notices.at_address(ADDR)) == lines_
    assert inc(rig, n)["notice_info"]


def test_stays_up_changed_while_the_countys_one_is_up(rig):
    n = put(rig, typ="NOTIF/FIRE", comments=("ALARM OFFLINE",))
    county_close(rig)
    tick(rig)
    assert rig.cad.store.incident(n)["status"] == "pending"
    choose(rig, "kind:ALARM-OFF", stays=False)
    tick(rig)
    assert rig.cad.store.incident(n)["status"] == "closed"


def test_stays_up_turned_on_holds_the_countys_one_with_no_time(rig):
    choose(rig, "kind:ROAD", stays=True)
    n = put(rig, typ="NOTIF/FIRE", comments=("ROAD CLOSED",))
    county_close(rig)
    assert title_of(rig, n) == "Road closure, no end time given"


def test_unticked_as_notice_it_stops_at_once(rig):
    n, _ = by_hand(rig, "pcfd", kind="ROAD")
    call = fire(rig)
    post(rig, "event_notice", action="set", key="NOTIF", value="call")
    assert "notice_info" not in inc(rig, n) and "place_notices" not in inc(rig, call)


def test_a_list_saved_before_the_update_gets_the_defaults(rig):
    post(rig, "notification_kinds", action="edit", code="ALARM-OFF", item={"name": "Alarm offline"})   # as it was saved
    add_kind(rig)
    L = rig.cad.lists
    assert L.notice_choice("kind:ALARM-OFF") == {"stays": True, "about": "building"}
    assert L.notice_choice("kind:COVERAGE") == {"stays": False, "about": "department"}
    assert L.notice_choice("kind:ELEVATOR") == L.notice_choice("SERVICE/ELEV") == {"stays": False, "about": "building"}


def test_the_choices_are_checked_and_shown(rig):
    with pytest.raises(CadError):
        choose(rig, "kind:ROAD", about="moon")
    choose(rig, "kind:ROAD", about="department")
    got = rig.cad.settings.page()["notice_choices"]
    assert got["set"]["kind:ROAD"] == {"stays": False, "about": "department"}
    assert got["defaults"]["kind:COVERAGE"]["about"] == "department"


# -- a review's findings ---------------------------------------------------------------------------------------------------

def unit(rig, name="E60"):
    return next(u["id"] for u in rig.cad.store.units() if u["name"] == name)


def off(rig):
    """A person clears E60 off what it is on."""
    rig.cad.unit_status(unit(rig), {"status": "AV", "operator": "Lt. Test"})


def worked(rig, comments, eid="C1"):
    """A call a unit was sent on and left, then changed to a notice."""
    c = put(rig, eid, typ="ALARM/COMM", comments=comments)
    if status(rig, c) == "queued":
        rig.cad.store.accept(c, "Lt. Test")
    rig.cad.store.assign(c, [unit(rig)], "Lt. Test")
    off(rig)
    assert rig.cad.store.was_worked(c)
    rig.cad.update(c, {"type": "NOTIF", "subtype": "", "emergency": False, "operator": "Lt. Test"})
    rig.cad.notices.scan(c)
    return c


def status(rig, n):
    return rig.cad.store.incident(n)["status"]


def test_a_worked_call_that_became_a_notice_closes_at_its_time(rig):
    until, words = later(rig, 3)
    n = worked(rig, (f"ALARM OFFLINE UNTIL {words}",))
    county_close(rig, "C1")
    rig.clock.t = until - 1
    tick(rig)
    assert status(rig, n) in ("pending", "active")
    rig.cad.store.assign(n, [unit(rig)], "Lt. Test", attach=True)
    rig.clock.t = until + 1
    tick(rig)
    assert status(rig, n) in ("pending", "active")                # a unit on it: not yet
    off(rig)
    tick(rig)
    assert status(rig, n) == "closed"


def test_a_worked_call_that_is_no_notice_is_left_alone(rig):
    c = put(rig, "C1", typ="ALARM/COMM")
    if status(rig, c) == "queued":
        rig.cad.store.accept(c, "Lt. Test")
    rig.cad.store.assign(c, [unit(rig)], "Lt. Test")
    off(rig)
    rig.cad.update(c, {"until_at": (rig.clock.t + 3600) // 60 * 60, "operator": "Lt. Test"})
    rig.clock.t += 7200
    tick(rig)
    assert status(rig, c) in ("pending", "active")


@pytest.mark.parametrize("words", [("GAS LEAK ON THE BLOCK", "ALL CLEAR"), ("ROAD CLOSED", "BACK IN SERVICE"),
                                   ("ALL CLEAR",), ("SPRINKLERS BACK IN SERVICE",)])
def test_an_unrelated_all_clear_leaves_the_alarm_notice(rig, words):
    n = put(rig, comments=("ALARM OFFLINE",))
    county_close(rig)
    rig.clock.t += 600
    put(rig, "N2", comments=words)
    tick(rig)
    assert status(rig, n) in ("pending", "active") and "notice_info" in inc(rig, n)


@pytest.mark.parametrize("words", [("ALARM BACK IN SERVICE",), ("SYSTEM BACK ONLINE",), ("ALARM OFFLINE", "BACK ONLINE")])
def test_another_notice_that_names_it_ends_it(rig, words):
    n = put(rig, comments=("ALARM OFFLINE",))
    county_close(rig)
    rig.clock.t += 600
    put(rig, "N2", comments=words)
    tick(rig)
    assert status(rig, n) == "closed"


def test_an_end_said_elsewhere_is_not_forgotten_at_the_next_read(rig):
    n = put(rig, comments=("ALARM OFFLINE",))
    county_close(rig)
    rig.cad.store.assign(n, [unit(rig)], "Lt. Test", attach=True)          # holds the close
    rig.clock.t += 600
    put(rig, "N2", comments=("ALARM BACK IN SERVICE",))
    tick(rig)
    assert "notice_info" not in inc(rig, n)
    rig.cad.note(n, {"text": "keys returned", "operator": "Lt. Test"})
    tick(rig)
    assert "notice_info" not in inc(rig, n)
    off(rig)
    tick(rig)
    assert status(rig, n) == "closed"


def test_out_again_after_an_end_said_elsewhere(rig):
    n = put(rig, comments=("ALARM OFFLINE",))
    county_close(rig)
    rig.cad.store.assign(n, [unit(rig)], "Lt. Test", attach=True)
    rig.clock.t += 600
    put(rig, "N2", comments=("ALARM BACK IN SERVICE",))
    rig.clock.t += 600
    rig.cad.note(n, {"text": "alarm offline again", "operator": "Lt. Test"})
    tick(rig)
    assert inc(rig, n)["notice_info"]["open_ended"]
    off(rig)
    tick(rig)
    assert status(rig, n) in ("pending", "active")


@pytest.mark.parametrize("first", ["ALARM OFFLINE", "ALARM OFFLINE UNTIL {}"])
def test_a_persons_later_until_wins_over_an_end_read_before_it(rig, first):
    n = put(rig, comments=(first.format(later(rig, 3)[1]),))
    county_close(rig)
    rig.cad.store.assign(n, [unit(rig)], "Lt. Test", attach=True)
    say_at = rig.clock.t + 60
    rig.clock.t = say_at
    rig.cad.note(n, {"text": "back online", "operator": "Lt. Test"})
    tick(rig)
    mine = (rig.clock.t + 9 * 3600) // 60 * 60
    rig.clock.t += 60
    rig.cad.update(n, {"until_at": mine, "operator": "Lt. Test"})
    off(rig)
    tick(rig)
    assert status(rig, n) in ("pending", "active") and inc(rig, n)["notice_info"]["until_at"] == mine
    rig.clock.t = mine + 1
    tick(rig)
    assert status(rig, n) == "closed"


def test_an_end_older_than_keep_changes_nothing(rig):
    n = put(rig, comments=("ALARM OFFLINE",))
    county_close(rig)
    before = rig.clock.t
    rig.clock.t += 13 * 3600
    rig.cad.notices.answer(n, {"action": "keep", "operator": "Lt. Test"})
    rig.feed.comment("N1", before + 10, "ALARM BACK IN SERVICE")        # told late, said before the answer
    rig.poll()
    rig.cad.notices.scan(n)
    tick(rig)
    assert status(rig, n) in ("pending", "active") and "notice_info" in inc(rig, n)


@pytest.mark.parametrize("first", ["ALARM OFFLINE", "ALARM OFFLINE UNTIL {}", "ROAD CLOSED UNTIL {}"])
def test_a_reopened_one_has_its_title_and_building_line_again(rig, first):
    until, words = later(rig, 3)
    n = put(rig, comments=(first.format(words),))
    county_close(rig)
    rig.clock.t += 60
    rig.cad.note(n, {"text": "back online" if "ALARM" in first else "all clear", "operator": "Lt. Test"})
    tick(rig)
    assert status(rig, n) == "closed"
    rig.clock.t = until + 60
    rig.cad.reopen(n, {"operator": "Lt. Test"})
    name = "Road closure" if "ROAD" in first else "Alarm offline"
    call = put(rig, "C1", typ="ALARM/COMM")
    for _ in range(2):
        assert inc(rig, n)["notice_info"]["title"] == f"{name}, no end time given"
        assert [x["incident_id"] for x in inc(rig, call)["place_notices"]] == [n]
        rig.cad.note(n, {"text": "checked", "operator": "Lt. Test"})
        tick(rig)
    assert status(rig, n) in ("pending", "active")
    rig.clock.t += 60
    rig.cad.note(n, {"text": "alarm back online", "operator": "Lt. Test"})     # said after the reopen: ends it
    tick(rig)
    assert status(rig, n) == ("closed" if "ALARM" in first else "pending")


@pytest.mark.parametrize("kind", ["ALARM", "SPRINKLER"])
def test_alarm_and_sprinkler_named_together_end_either(rig, kind):
    n = put(rig, comments=(f"{kind} OFFLINE",))
    county_close(rig)
    rig.clock.t += 600
    put(rig, "N2", comments=("FIRE ALARM AND SPRINKLER BACK ONLINE",))
    tick(rig)
    assert status(rig, n) == "closed"


def closed_by_its_end(rig):
    n = put(rig, comments=("ALARM OFFLINE",))
    county_close(rig)
    rig.clock.t += 60
    rig.cad.note(n, {"text": "back online", "operator": "Lt. Test"})
    tick(rig)
    assert status(rig, n) == "closed"
    return n


def close_step(rig, n, source):
    with rig.cad.store.tx() as db:
        return db.execute("INSERT INTO auto_steps (incident_id, at, made_at, kind, source, text) VALUES (?, ?, ?, 'close', ?, "
                          "'closed')", (n, rig.clock.t, rig.clock.t, source)).lastrowid


def assert_on_again(rig, n):
    for _ in range(2):
        assert title_of(rig, n) == "Alarm offline, no end time given"
        rig.cad.note(n, {"text": "checked", "operator": "Lt. Test"})
        tick(rig)
    assert status(rig, n) in ("pending", "active")


def test_undoing_an_automatic_close_reopens_the_notice_too(rig):
    n = closed_by_its_end(rig)
    step = close_step(rig, n, "county")
    rig.clock.t += 60
    rig.cad.auto_undo(n, {"step": step, "operator": "Lt. Test"})
    assert_on_again(rig, n)


def test_automation_opening_it_again_does_too(rig, monkeypatch):
    n = closed_by_its_end(rig)
    close_step(rig, n, TIMED)
    rig.clock.t += 60
    rel = rig.cad.auto.rel
    monkeypatch.setattr(rig.cad.auto, "tracked", lambda iid: True)
    monkeypatch.setattr(rel, "_goes", lambda *a: True)
    monkeypatch.setattr(rel, "_put", lambda *a: None)
    rel._again(n, "CAD", {}, [(rig.cad.store.unit(unit(rig)), "E60")], rig.clock.t)
    assert_on_again(rig, n)


def test_at_place_says_what_a_call_at_the_building_is_told(rig):
    until, words = later(rig, 3)
    n = put(rig, comments=(f"ALARM OFFLINE UNTIL {words}",))
    county_close(rig)
    call = put(rig, "C1", ADDR, typ="ALARM/COMM")
    away = put(rig, "C2", NEXT_DOOR, typ="ALARM/COMM")
    row = lambda i: {"bldg_key": rig.cad.store.one("SELECT bldg_key FROM incidents WHERE id = ?", (i,))["bldg_key"]}
    told = inc(rig, call)["place_notices"]                  # (its building is keyed by now)
    got = rig.cad.notices.at_place(row(call))
    assert got == told and [x["incident_id"] for x in got] == [n]
    assert rig.cad.notices.at_place(row(away)) == []
    assert rig.cad.notices.at_place({}) == [] == rig.cad.notices.at_place({"bldg_key": None})
    assert rig.cad.notices.at_address(ADDR) == [{"incident_id": n, "title": got[0]["title"]}]
