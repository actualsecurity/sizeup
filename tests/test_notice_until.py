"""A notice that stays up (sizeup/cad/notices.py) over the real report path: a feed's comments set its Until, the county's
close leaves it up, every event at its building says so. Invented places and words."""
from __future__ import annotations

import json
from datetime import datetime

import pytest
from jsonschema import Draft202012Validator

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


def test_pcfd_mode_leaves_it_in_the_queue_until_its_time(rig):
    rig.mode("pcfd")
    until, words = later(rig, 3)
    n = put(rig, comments=(f"ALARM OFFLINE UNTIL {words}",))
    county_close(rig)
    assert inc(rig, n)["status"] == "queued" and inc(rig, n)["notice_info"]["until_at"] == until
    rig.clock.t = until + 1
    tick(rig)
    assert rig.cad.store.incident(n)["status"] == "dismissed"


def test_a_notice_that_says_nothing_of_the_kind_goes_with_the_county_as_before(rig):
    n = put(rig, comments=("CALLER WILL ADVISE",))
    county_close(rig)
    got = rig.cad.store.incident(n)
    assert got["status"] == "dismissed" and got["until_at"] is None
    rig.mode("pcfd")
    m = put(rig, "N2", "30 Example Ave", comments=("ALARM OFFLINE UNTIL 6",))
    county_close(rig, "N2")
    assert rig.cad.store.incident(m)["status"] == "dismissed"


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


def test_no_end_time_stays_up_asks_after_12_hours_and_keep_stops_asking(rig):
    n = put(rig, comments=("ALARM TESTING TAKEN OFFLINE",))
    county_close(rig)
    got = inc(rig, n)
    assert got["status"] == "pending" and got["until_at"] is None
    assert got["notice_info"] == {"what": "Alarm offline", "title": "Alarm offline, no end time given",
                                  "until_at": None, "open_ended": True}
    assert "No end time given: from County feed comment" in lines(rig, n)
    rig.clock.t += 12 * 3600
    assert inc(rig, n)["notice_info"]["ask"] is True
    rig.cad.notices.answer(n, {"action": "keep", "operator": "Lt. Test"})
    assert "ask" not in inc(rig, n)["notice_info"]
    rig.clock.t += 12 * 3600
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
