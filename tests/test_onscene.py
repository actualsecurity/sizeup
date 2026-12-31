"""A Responding rig that talks with 60 Control again is On scene (sizeup/cad/talking.py, #1614), once half its drive to
the call has passed or a live fix has it there. Everything here is invented."""
from __future__ import annotations

import pytest

from sizeup.cad import eta, export
from sizeup.cad.store import CadError
from sizeup.cad.talking import Line, Reach, Riding, expected_s, further_exchanges, judge_onscene, says_located
from tests.test_auto_release import by_hand, control, says, steps, undo
from tests.test_group_release import ASKS, BACK, back, questions
from tests.test_incident_sources import T0
from tests.test_talking import ANSWER, GARBLE, P, WHO, call, rig, state, talk  # noqa: F401 - rig: a fixture

pytestmark = pytest.mark.hand_dispatch_gate


def L(dt, text=GARBLE, who=("E61",), control=False, pending=False):
    return Line(f"t{dt}", T0 + dt, T0 + dt + 2, "307", () if control else who, control, text, pending)


def pair(dt, words=GARBLE, answer=ANSWER):
    return [L(dt, words), L(dt + 5, answer, control=True)]


RIDE = Riding("E61", 1, T0, T0, T0 + 60)


def got(lines, ride=RIDE, now=4000, reach=Reach(200.0, "road"), **kw):
    v = judge_onscene(ride, lines, P, T0 + now, reach, **kw)
    return v and (round(v.at - T0), v.confirmed)


# -- the rule over plain values ----------------------------------------------------------------------------------------


def test_the_next_exchange_once_it_could_be_there():
    assert got(pair(50) + pair(250)) == (250, False)
    assert got(pair(50)) is None                                    # the responding report itself
    assert got(pair(50) + pair(80)) is None                         # the same report again
    assert got(pair(50) + pair(120)) is None                        # under half the drive
    assert got(pair(50) + pair(120) + pair(250)) == (250, False)    # ... a later one counts
    assert got(pair(50) + pair(1900)) is None                       # half an hour on


def test_no_estimate_needs_a_further_exchange():
    none = Reach()
    assert got(pair(150), reach=none) is None                       # its only one may as well be the first report
    assert got(pair(50) + pair(150), reach=none) == (150, False)


def test_who_opened_and_what_was_answered():
    called = [L(245, "Engine 61.", control=True), L(250)]
    assert got(pair(50) + called) is None                                       # 60 Control called it
    assert got(pair(50) + pair(250, answer="What is your location?")) is None
    assert got(pair(50) + pair(100, answer="Engine 61 on location 1405.")) == (100, True)   # 60 Control says so
    assert got(pair(50) + pair(250, "Engine 61 responding.")) is None           # the first report, again
    assert got(pair(50) + pair(250, "Engine 61 returning.")) is None
    assert got(pair(50) + [L(200, "Engine 61 cancel, go back.", control=True)] + pair(250)) is None
    waiting = [L(250, "", pending=True), L(255, ANSWER, control=True)]
    assert got(pair(50) + waiting, now=260) is None
    assert got(pair(50) + waiting, now=400) == (250, False)
    assert got(pair(50) + [L(250, ""), L(255, "", control=True)]) == (250, False)   # no words at all


def test_a_live_fix_wins_over_the_estimate():
    def fix(m, at=100):
        return Reach(200.0, "fix", m, T0 + at)
    assert got(pair(50) + pair(100), reach=fix(40.0)) == (100, True)        # there, however early
    assert got(pair(50) + pair(250), reach=fix(900.0, 250)) is None          # still far
    assert got(pair(50) + pair(250), reach=fix(200.0, 250)) == (250, False)  # in between: the estimate
    assert got(pair(50) + pair(250), reach=fix(40.0, 900)) == (250, False)   # a fix of another time: the estimate
    assert got(pair(50), reach=fix(40.0, 50)) is None                        # no fix-only, no first report


def test_the_signs_are_there_to_measure():
    [f] = further_exchanges(RIDE, pair(50) + [L(245, "Engine 61.", control=True), L(250)], P, T0 + 300)
    assert (f.at - T0, f.elapsed_s, f.spoke_s, f.by_rig, f.first, f.answer, f.otherwise, f.again) \
        == (250, 190, 2, False, False, "", False, False)


def test_late_only_is_off():
    ride = Riding("E61", 1, T0, T0, None)
    args = dict(ride=ride, reach=Reach(320.0, "road"), county_at=T0 + 400)
    assert got(pair(420), **args) is None
    assert got(pair(420), late_only=True, **args) == (420, False)
    assert got(pair(420), late_only=True, ride=ride, reach=Reach(320.0, "road")) is None     # the county says nothing
    assert got(pair(100), late_only=True, **args) is None                                    # not late


def test_expected_s():
    p = eta.Params()
    a, b = [0.0, 0.0], [0.0, 0.01]
    assert expected_s(a, b, p) == pytest.approx(eta.drive_s(a, b, p))
    assert expected_s(a, b, p, turnout=True, road_s=100.0) == 100.0 + p.turnout_min * 60
    assert expected_s(None, b, p) is None


# -- on the CAD --------------------------------------------------------------------------------------------------------


def gone(rig, at=100) -> int:
    iid = call(rig)
    talk(rig, at)
    assert state(rig, "E61", iid)[:2] == ("RS", True)
    return iid


def onscene(rig, iid, name="E61"):
    a = next(a for a in rig.cad.full(iid)["assignments"] if a["name"] == name)
    return rig.status(name), a.get("unconfirmed", False), a["onscene_at"]


def place(rig, iid, km):
    """The call a given way north of E61's firehouse."""
    station = rig.cad.firehouses[0]["name"]                  # (the test hub sets none)
    rig.cad.store.lists.station = lambda name: station
    lon, lat = next(f["ll"] for f in rig.cad.firehouses if f["name"] == station)
    with rig.cad.store.tx() as db:
        db.execute("UPDATE incidents SET lon = ?, lat = ? WHERE id = ?", (lon, lat + km / 111.2, iid))
    return [lon, lat + km / 111.2]


def test_on_scene_at_the_time_it_spoke_unconfirmed_once_and_undo(rig):
    iid = gone(rig)
    talk(rig, 300, n=3)
    assert onscene(rig, iid) == ("OL", True, T0 + 300)
    assert state(rig, "E62", iid)[:2] == ("DP", False)
    s = [s for s in steps(rig, iid, "status", "E61")][-1]
    assert "again" in s["text"] and s["at"] == T0 + 300
    undo(rig, iid, s)
    assert onscene(rig, iid) == ("RS", True, None)          # (the responding mark is the live one again)
    talk(rig, 400, n=5)
    assert onscene(rig, iid) == ("RS", False, None)


def test_too_early_for_the_drive(rig):
    iid = call(rig)
    place(rig, iid, 3.0)                        # some five minutes' drive
    talk(rig, 100)
    talk(rig, 160, n=3)
    assert onscene(rig, iid)[0] == "RS"
    talk(rig, 500, n=5)
    assert onscene(rig, iid) == ("OL", True, T0 + 500)


def test_a_live_fix_at_the_call_confirms_and_alone_does_nothing(rig):
    iid = call(rig)
    lon, lat = place(rig, iid, 3.0)
    talk(rig, 100)
    rig.cad.positions = lambda: {"E61": {"lat": lat, "lon": lon, "at": rig.clock.t}}
    rig.at(150)
    rig.tick()
    assert onscene(rig, iid)[0] == "RS"         # (a fix alone: #1642)
    talk(rig, 160, n=3)
    assert onscene(rig, iid) == ("OL", False, T0 + 160)
    assert not rig.cad.store.one("SELECT 1 AS x FROM auto_steps WHERE text LIKE '%3.0%'")


@pytest.mark.parametrize("words,status,unconfirmed", [
    ("Engine 61 on location.", "OL", False),
    ("Engine 61 returning.", "AV", False),
    ("Engine 61 holding.", "RS", True),    # (said later: responding stays)
])
def test_text_that_comes_after_wins(rig, words, status, unconfirmed):
    iid = gone(rig)
    says(rig, "307-3-call_3-t0", 300, "", rig_="E61")
    control(rig, "307-4-call_4-t0", 306, "")
    rig.at(400)
    rig.tick()
    assert onscene(rig, iid)[:2] == ("OL", True)
    says(rig, "307-3-call_3-t0", 300, words, rig_="E61")
    assert onscene(rig, iid)[:2] == (status, unconfirmed)


def test_a_persons_status_stays(rig):
    iid = gone(rig)
    rig.at(200)
    by_hand(rig, "E61", "OL")
    talk(rig, 300, n=3)
    assert onscene(rig, iid)[:2] == ("OL", False)
    assert not rig.cad.store.q("SELECT * FROM auto_onscene")


def test_the_switch(rig):
    rig.cad.talking_onscene_on = False
    iid = gone(rig)
    talk(rig, 300, n=3)
    assert onscene(rig, iid)[0] == "RS"


def test_an_unconfirmed_on_scene_is_no_first_on_scene_time(rig):
    iid = gone(rig)
    talk(rig, 300, n=3)
    [row] = [r for r in export._incidents(rig.cad.store, False) if r["id"] == iid]
    assert row["t_onscene"] is None
    rig.cad.auto.talking.confirm_onscene(iid, rig.uid("E61"))
    [row] = [r for r in export._incidents(rig.cad.store, False) if r["id"] == iid]
    assert row["t_onscene"] == T0 + 300


def test_all_other_units_back_asks_for_the_unconfirmed_one(rig):
    iid = gone(rig)
    talk(rig, 200, n=3)
    by_hand(rig, "E62", "OL")
    talk(rig, 300, n=5, who="E62")
    by_hand(rig, "E62", "OL")
    assert onscene(rig, iid)[:2] == ("OL", True)
    back(rig, 600, n=10, who="E62", words=ASKS, said=BACK)
    assert rig.status("E61") == "OL"
    [q] = questions(rig, iid)
    assert "E61" in q["text"]


# -- its own words: "location" -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("words,yes", [
    ("Six points on location.", True), ("This one is on location", True), ("that's a six-long location", True),
    ("Engine 61 location.", True), ("What's your location?", False), ("Your location", False), ("Location?", False),
    ("Not on location yet.", False), ("Responding to that location.", False), ("Engine 62 on location.", False),
    ("Will advise once on location.", False), ("Fifty the other one.", False),
])
def test_says_located(words, yes):
    assert says_located(L(1, words), "E61", P) is yes


def test_its_own_location_needs_no_answer_but_the_drive():
    alone = pair(50) + [L(250, "six points on location")]
    assert got(alone) == (250, False)
    v = judge_onscene(RIDE, pair(50) + [L(80, "six points on location")], P, T0 + 400, Reach(200.0, "road"))
    assert (v.ask, v.located, v.at - T0) == (True, True, 80)
    assert got(pair(50) + [L(80, "six points on location")], reach=Reach()) == (80, False)


def test_a_dispatched_rig_saying_location_goes_on_scene(rig):
    iid = call(rig)
    says(rig, "307-3-call_3-t0", 200, "that's a six-long location", rig_="E61")
    assert onscene(rig, iid)[:2] == ("OL", True)


def test_too_early_it_asks_one_tap(rig):
    iid = call(rig)
    place(rig, iid, 3.0)
    talk(rig, 100)
    says(rig, "307-3-call_3-t0", 140, "six points on location", rig_="E61")
    assert onscene(rig, iid)[0] == "RS"
    [q] = rig.cad.full(iid)["auto"]["responding_asks"]
    assert (q["unit"], q["scene"]) == ("E61", True)
    out = rig.cad.radio_responding(iid, {"step": q["id"], "responding": True, "operator": "JD"})
    assert out["what"] == "on scene" and rig.status("E61") == "OL"
    assert rig.cad.full(iid)["auto"]["responding_asks"] == []


@pytest.mark.parametrize("words,answer", [
    ("Thank you.", "Service 1412."), ("Thank you.", "You're in service 1412."),
    ("Showing of 61 back in service from that location.", ANSWER), (GARBLE, "Copy, in service."),
])
def test_going_back_in_service_is_no_arrival(words, answer):
    assert got(pair(50) + pair(250, words, answer)) is None


def test_an_answer_about_the_scene_is_not_that():
    assert got(pair(50) + pair(250, answer="The gas service is at your location.")) == (250, False)


def test_service_that_comes_after_takes_it_back(rig):
    iid = gone(rig)
    says(rig, "307-3-call_3-t0", 300, "", rig_="E61")
    control(rig, "307-4-call_4-t0", 306, "")
    rig.at(400)
    rig.tick()
    assert onscene(rig, iid)[:2] == ("OL", True)
    control(rig, "307-4-call_4-t0", 306, "Service 1412.")
    assert onscene(rig, iid)[0] == "RS"


def test_the_window_keeps_a_live_marks_line_after_a_later_rig_leaves(rig):
    iid = call(rig, units=("E61",))
    talk(rig, 100)
    rig.at(900)
    rig.cad.store.assign(iid, [rig.uid("E62")], "Lt. Test", verb="dispatched")
    talk(rig, 1860, n=3)
    assert onscene(rig, iid) == ("OL", True, T0 + 1860)
    rig.at(1900)
    by_hand(rig, "E62", "AV")
    rig.tick()
    says(rig, "307-9-call_9-t0", 1910, "Copy that.", control=True)
    assert onscene(rig, iid) == ("OL", True, T0 + 1860)


def test_a_person_setting_it_back_clears_the_on_scene_time(rig):
    iid = gone(rig)
    talk(rig, 300, n=3)
    rig.at(330)
    by_hand(rig, "E61", "RS")
    assert onscene(rig, iid) == ("RS", False, None)
    rig.at(900)
    by_hand(rig, "E61", "OL")
    assert onscene(rig, iid) == ("OL", False, T0 + 900)
    [row] = [r for r in export._incidents(rig.cad.store, False) if r["id"] == iid]
    assert row["t_onscene"] == T0 + 900


def test_dispatched_picked_on_the_same_call_takes_the_on_scene_guess_back(rig):
    iid = gone(rig)
    talk(rig, 300, n=3)
    rig.at(330)
    rig.cad.unit_status(rig.uid("E61"), {"status": "DP", "incident_id": iid, **WHO})
    assert onscene(rig, iid) == ("DP", False, None)


def test_undo_on_the_old_call_after_a_split_leaves_the_rig_and_its_times(rig):
    """#1665: a rig moved off with its page: its radio statuses stay on the old call's timeline, too late to take back."""
    iid = call(rig, units=("E62",))                          # E61 came with a page, not with the county
    rig.cad.store.assign(iid, [rig.uid("E61")], "Paging · auto", by="page")
    talk(rig, 100)
    talk(rig, 300, n=3)
    old = [s for s in steps(rig, iid, "status", "E61")]
    assert [s["undo"] for s in old] and rig.status("E61") == "OL" and len(old) == 2
    new = rig.cad.create({"type": "STRU", "address": "800 Sample Road", "operator": "x"})["id"]
    row = {"at": T0 + 1, "rigs": f"[{rig.uid('E61')}]", "page": "{}"}
    rig.clock.t += 10
    with rig.cad.store.tx() as db:
        assert rig.cad._move_rigs(db, row, {"said": "800 Sample Road"}, iid, new, set())

    def there():
        return (onscene(rig, new), state(rig, "E61", new),
                rig.cad.store.q("SELECT * FROM assignments WHERE incident_id = ? AND cleared_at IS NULL", (new,)),
                rig.cad.store.q("SELECT * FROM auto_talking"), rig.cad.store.q("SELECT * FROM auto_onscene"))
    was = there()
    for s in reversed(old):
        with pytest.raises(CadError, match="no longer on this event"):
            undo(rig, iid, s)
        assert there() == was
