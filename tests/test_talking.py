"""A rig that talks with 60 Control is responding (sizeup/cad/talking.py, #1614). Invented data only: a scripted feed,
made-up streets, places, radio ids and words."""

from __future__ import annotations

import pytest

from sizeup.cad.feed import load_cfg
from sizeup.cad.lists import load
from sizeup.cad.store import CadError
from sizeup.cad.statushints import Phrases
from sizeup.fence import FencedWrite
from sizeup.cad.talking import Call, Line, Rig, calls_named, exchanges, judge, says_otherwise
from tests.test_auto_release import WHO, by_hand, own_call, says, steps, undo, wait
from tests.test_early_accept import restart
from tests.test_full_department import R
from tests.test_incident_sources import T0
from tests.test_opchannel import ROWS

pytestmark = pytest.mark.hand_dispatch_gate
P = Phrases(load_cfg(load()).units)
GARBLE = "Fifty the other one."
ANSWER = "Copy that."


@pytest.fixture
def rig(tmp_path):
    r = R(tmp_path)
    r.cad.source_rows = lambda: ROWS
    return r


def line(rig, n, dt, text=GARBLE, who="E61"):
    says(rig, f"307-{n}-call_{n}-t0", dt, text, rig_=who)


def ctl(rig, n, dt, text=ANSWER):
    says(rig, f"307-{n}-call_{n}-t0", dt, text, control=True)


def talk(rig, dt, n=1, who="E61", words=GARBLE, answer=ANSWER):
    """The rig talks, 60 Control answers."""
    line(rig, n, dt, words, who=who)
    ctl(rig, n + 1, dt + 6, answer)


def state(rig, name, iid):
    a = next(a for a in rig.cad.full(iid)["assignments"] if a["name"] == name and not a["cleared_at"])
    return rig.status(name), a.get("unconfirmed", False), a["enroute_at"]


def asks(rig, iid):
    return [q["unit"] for q in rig.cad.full(iid)["auto"]["responding_asks"]]


def ask_id(rig, iid):
    return rig.cad.full(iid)["auto"]["responding_asks"][0]["id"]


def call(rig, units=("E61", "E62"), at=0) -> int:
    rig.at(at)
    return own_call(rig, units)


def calls(rig, units=("E61",), listed=("E61",), first="12 Invented Avenue", second="800 Sample Road"):
    """Two open calls; `listed`: the county's list of the second has them too."""
    rig.county(units=units, eid="A1", location=first)
    rig.at(60)
    rig.county(units=(*listed, "E63"), eid="B1", location=second)
    ids = [r["id"] for r in rig.cad.store.q("SELECT id FROM incidents ORDER BY id")]
    return ids[0], ids[1]


# -- the three examples -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("words,first,second,picked", [
    ("Fifty the Invented Street call.", "4 Invented Street", "9 Sample Road", 0),
    ("Other one to 800 Sample.", "4 Invented Street", "800 Sample Road", 1),
    ("Uh to the Placeholder.", "12 Placeholder Avenue", "9 Sample Road", 0),
])
def test_the_place_said_picks_the_call(words, first, second, picked):
    cs = [Call(1, T0, first), Call(2, T0, second)]
    mine = cs[picked]
    r = Rig("E63", mine.id, T0, T0)
    lines = [Line("a", T0 + 100, T0 + 102, "307", ("E63",), False, words),
             Line("b", T0 + 106, T0 + 107, "307", control=True, text=ANSWER)]
    got = judge(r, cs, lines, P, T0 + 200)
    assert (got.action, got.calls, got.at) == ("respond", (mine.id,), T0 + 100)
    other = Rig("E63", cs[1 - picked].id, T0, T0)
    assert judge(other, cs, lines, P, T0 + 200) is None            # it names a call the rig isn't on


def test_a_name_that_is_a_street_and_a_park_stays_open():
    cs = [Call(1, T0, "12 Placeholder Avenue"), Call(2, T0, "9 Sample Road", place="Placeholder Park")]
    assert calls_named("to the Placeholder", cs) == {1, 2}
    assert calls_named("to Placeholder Park", cs) == {2}
    assert calls_named("to Placeholder Avenue", cs) == {1}


# -- the rule over plain values ----------------------------------------------------------------------------------------


CALLS = [Call(1, T0, "12 Invented Avenue")]
E61 = Rig("E61", 1, T0, T0)


def L(dt, text=GARBLE, who=("E61",), control=False, tid=None, pending=False):
    return Line(tid or f"t{dt}", T0 + dt, T0 + dt + 2, "307", () if control else who, control, text, pending)


def got(lines, r=E61, now=300, cs=CALLS):
    v = judge(r, cs, lines, P, T0 + now)
    return v and v.action


def test_answered_or_called_and_surely_one_rig():
    assert got([L(100), L(105, ANSWER, control=True)]) == "respond"
    assert got([L(100, ""), L(105, "", control=True)]) == "respond"          # no words at all
    assert got([L(90, "Engine 61.", control=True), L(100)]) == "respond"      # it was called
    assert got([L(100)]) is None                                             # nobody answered
    assert got([L(100), L(140, ANSWER, control=True)]) is None                # too late for an answer
    assert got([L(100), L(103, who=("E62",)), L(105, ANSWER, control=True)]) is None   # the answer is another's
    assert got([L(100), L(105, "Engine 62, copy.", control=True)]) is None
    assert got([L(100, who=("E61", "E62")), L(105, ANSWER, control=True)]) is None
    assert got([L(100, who=()), L(105, ANSWER, control=True)]) is None
    assert got([L(100, "Engine 62 the other one."), L(105, ANSWER, control=True)]) is None


def test_before_the_page_and_the_window():
    assert got([L(-30), L(-25, ANSWER, control=True)]) is None
    assert got([L(590), L(596, ANSWER, control=True)], now=700) == "respond"
    assert got([L(700), L(706, ANSWER, control=True)], now=800) == "ask"
    assert got([L(2000), L(2006, ANSWER, control=True)], now=2100) is None
    late = Rig("E61", 1, T0, T0 + 2400)                                      # added by a second alarm
    assert got([L(100), L(106, ANSWER, control=True)], r=late, now=2500) == "respond"


def test_a_transcript_still_to_come_is_waited_for():
    lines = [L(100, "", pending=True), L(105, ANSWER, control=True)]
    assert got(lines, now=130) is None
    assert got(lines, now=200) == "respond"


@pytest.mark.parametrize("who,control,words", [
    (("E61",), False, "Holding in quarters."),
    (("E61",), False, "Engine 61 on location."),
    (("E61",), False, "Returning."),
    (("E61",), False, "In service."),
    (("E61",), False, "What's the address?"),
    (("E61",), False, "We are not responding."),
    ((), True, "Engine 61, you can cancel."),
    ((), True, "Engine 61 stand by in quarters."),
    ((), True, "All units hold."),
    (("2391",), False, "Engine 61 stay."),
])
def test_words_that_say_something_else(who, control, words):
    lines = [L(100), L(105, ANSWER, control=True), L(150, words, who=who, control=control)]
    assert says_otherwise(lines, "E61", P) == "t150"
    assert got([L(50, words, who=who, control=control), L(100), L(105, ANSWER, control=True)]) is None      # before it
    assert got(lines) == (None if "not responding" in words else "respond")    # after it: only its own refusal


def test_words_about_another_rig_change_nothing():
    lines = [L(100), L(105, ANSWER, control=True), L(150, "Engine 62, you can cancel.", control=True),
             L(160, "In service.", who=("E62",))]
    assert got(lines) == "respond"


def test_two_calls_the_list_decides_then_asks():
    cs = [Call(1, T0, "12 Invented Avenue", listed=frozenset({"E61"})), Call(2, T0, "9 Sample Road")]
    lines = [L(100), L(105, ANSWER, control=True)]
    assert judge(E61, cs, lines, P, T0 + 200).action == "respond"
    both = [cs[0], Call(2, T0, "9 Sample Road", listed=frozenset({"E61"}))]
    v = judge(E61, both, lines, P, T0 + 200)
    assert (v.action, v.calls) == ("ask", (1, 2))
    assumed = Rig("E61", 1, T0, T0, assumed=True)
    v = judge(assumed, [cs[0], Call(2, T0 + 50, "9 Sample Road")], lines, P, T0 + 200)
    assert (v.action, v.calls) == ("respond", (1,))                          # the county lists it on the first
    v = judge(assumed, [CALLS[0], Call(2, T0 + 50, "9 Sample Road")], lines, P, T0 + 200)
    assert (v.action, v.calls) == ("ask", (1, 2))


# -- on the CAD --------------------------------------------------------------------------------------------------------


def test_responding_at_the_time_it_spoke_unconfirmed(rig):
    iid = call(rig)
    talk(rig, 100)
    assert state(rig, "E61", iid) == ("RS", True, T0 + 100)
    assert state(rig, "E62", iid)[:2] == ("DP", False)
    [s] = [s for s in steps(rig, iid, "status") if s["unit"] == "E61"]
    assert s["undo"] and s["at"] == T0 + 100 and "talked with 60 Control" in s["text"]
    assert set(rig.links(iid)) >= {"307-1-call_1-t0", "307-2-call_2-t0"}
    n = len(steps(rig, iid))
    wait(rig, 120)
    assert len(steps(rig, iid)) == n


def test_no_words_at_all(rig):
    iid = call(rig)
    talk(rig, 100, words="", answer="")
    wait(rig, 120)
    assert state(rig, "E61", iid)[:2] == ("RS", True)


def test_a_chief_and_not_a_placeholder(rig):
    iid = call(rig, ("2391", "DPT239"))
    talk(rig, 100, who="2391")
    assert rig.status("2391") == "RS"


@pytest.mark.parametrize("words,after", [
    ("Engine 61 holding in quarters.", "DP"),
    ("Engine 61 returning.", "AV"),
    ("Engine 61 on location.", "OL"),
    ("Engine 61 staging.", None),
])
def test_text_that_comes_after_wins(rig, words, after):
    iid = call(rig)
    talk(rig, 100, words="")
    assert rig.status("E61") == "RS"
    rig.clock.t = T0 + 140
    rig.cad.store.db.execute("UPDATE radio_traffic SET text = ? WHERE id = '307-1-call_1-t0'", (words,))
    rig.cad._on_text("307-1-call_1-t0")
    rig.tick()
    assert rig.status("E61") == (after or rig.cad.hints.status_for("staging"))
    assert not rig.cad.store.q("SELECT 1 FROM auto_talking WHERE marked = 1 AND step_id IN (SELECT id FROM auto_steps "
                               "WHERE undone_at IS NULL) AND unit_id = ?", (rig.uid("E61"),))


@pytest.mark.parametrize("words", ["Holding in quarters.", "Returning."])
def test_text_that_came_first_wins(rig, words):
    iid = call(rig)
    line(rig, 1, 100, "Engine 61 " + words.lower())
    ctl(rig, 2, 106)
    wait(rig, 60)
    assert rig.status("E61") != "RS" and not [s for s in steps(rig, iid, "status") if s["status"] == "RS"]


def test_words_or_the_county_confirm_it(rig):
    iid = call(rig)
    talk(rig, 100)
    talk(rig, 160, n=3, words="Engine 61 responding.")
    assert state(rig, "E61", iid)[:2] == ("RS", False)
    talk(rig, 200, n=5, who="E62")
    assert state(rig, "E62", iid)[:2] == ("RS", True)
    rig.change_(unit_times={"E62": {"responding": T0 + 190}})
    rig.tick()
    assert state(rig, "E62", iid)[:2] == ("RS", False)


def test_a_persons_status_and_an_undo_hold(rig):
    iid = call(rig)
    talk(rig, 100)
    [s] = [s for s in steps(rig, iid, "status") if s["unit"] == "E61"]
    undo(rig, iid, s)
    talk(rig, 160, n=3)
    wait(rig, 60)
    assert rig.status("E61") == "DP"
    by_hand(rig, "E62", "RS")
    by_hand(rig, "E62", "DP")
    talk(rig, 300, n=5, who="E62")
    assert rig.status("E62") == "DP"


def test_off_in_pcfd_mode_and_switched_off(rig):
    iid = call(rig)
    rig.cad.settings_post("dispatch", {"action": "set", "key": "radio_responding", "value": False, **WHO})
    talk(rig, 100)
    wait(rig, 30)
    assert rig.status("E61") == "DP"
    assert rig.cad.settings_get()["dispatch"]["radio_responding"]["value"] is False
    rig.cad.settings_post("dispatch", {"action": "reset", "key": "radio_responding", **WHO})
    rig.mode("pcfd")
    wait(rig, 30)
    assert rig.status("E61") == "DP" and state(rig, "E61", iid)[1] is False


def test_late_it_asks_one_tap(rig):
    iid = call(rig)
    talk(rig, 900)
    assert rig.status("E61") == "DP" and asks(rig, iid) == ["E61"]
    rig.cad.radio_responding(iid, {"step": ask_id(rig, iid), "responding": True, **WHO})
    assert rig.status("E61") == "RS" and asks(rig, iid) == []


def test_the_answer_works_after_the_settings_are_read(rig):
    """The switch is read at start: it must not sit where the answer's method is."""
    rig.cad.settings_post("dispatch", {"action": "set", "key": "radio_responding", "value": False, **WHO})
    rig.cad.settings_post("dispatch", {"action": "set", "key": "radio_responding", "value": True, **WHO})
    iid = call(rig)
    talk(rig, 900)
    rig.cad.radio_responding(iid, {"step": ask_id(rig, iid), "responding": False, **WHO})
    assert asks(rig, iid) == [] and rig.status("E61") == "DP"


def test_two_calls_ask_on_each_and_one_tap_answers(rig):
    a, b = calls(rig)
    talk(rig, 100)
    assert rig.status("E61") == "DP" and asks(rig, a) == ["E61"] and asks(rig, b) == ["E61"]
    rig.cad.radio_responding(b, {"step": ask_id(rig, b), "responding": True, **WHO})
    assert rig.status("E61") == "RS" and asks(rig, a) == [] and asks(rig, b) == []
    assert rig.cad.store.unit(rig.uid("E61"))["incident_id"] == b


def test_two_calls_the_address_said_decides(rig):
    a, b = calls(rig, listed=())
    talk(rig, 100, words="Uh to 12 Invented.")
    assert state(rig, "E61", a)[:2] == ("RS", True) and asks(rig, a) == []


# -- the look back ------------------------------------------------------------------------------------------------------


def added(rig, units=("E62", "E61")):
    rig.change_(units=units)
    rig.tick()


def test_a_rig_added_later_takes_what_it_said_before(rig):
    iid = call(rig, ("E62",))
    talk(rig, 100)
    assert "307-1-call_1-t0" not in rig.links(iid)
    rig.at(300)
    added(rig)
    assert state(rig, "E61", iid) == ("RS", True, T0 + 100)
    assert {rig.links(iid)[f"307-{n}-call_{n}-t0"][0] for n in (1, 2)} <= {"unit", "dispatcher"}
    before = (len(steps(rig, iid)), rig.links(iid))
    restart(rig)
    wait(rig, 90)
    assert (len(steps(rig, iid)), rig.links(iid)) == before


def test_a_rig_added_later_that_said_so_in_words(rig):
    iid = call(rig, ("E62",))
    line(rig, 1, 100, "Engine 61 on location.")
    rig.at(600)
    added(rig)
    assert state(rig, "E61", iid)[:2] == (rig.cad.hints.status_for("onscene"), False)


def test_a_radio_named_later(rig):
    iid = call(rig)
    talk(rig, 100, who="")
    assert rig.status("E61") == "DP"
    rig.cad.store.db.execute("UPDATE radio_traffic SET rig = 'E61' WHERE id = '307-1-call_1-t0'")
    wait(rig, 30)
    assert state(rig, "E61", iid) == ("RS", True, T0 + 100)


def test_taken_off_and_put_on_again_only_what_it_said_since(rig):
    iid = call(rig)
    talk(rig, 100)
    rig.at(200)
    by_hand(rig, "E61", "AQ")
    rig.at(300)
    rig.put_on(iid, "E61")
    wait(rig, 60)
    assert rig.status("E61") == "DP"
    talk(rig, 500, n=3)
    assert rig.status("E61") == "RS"


def test_put_on_by_a_person(rig):
    iid = call(rig, ("E62",))
    talk(rig, 100)
    rig.at(200)
    rig.put_on(iid, "E61")
    wait(rig, 30)
    assert state(rig, "E61", iid) == ("RS", True, T0 + 100)


@pytest.mark.parametrize("words,who,control", [
    ("Engine 61 on location.", "E61", False), ("ask you 61 on location", "E61", False),
    ("Engine 61 returning.", "E61", False), ("Engine 61 in service.", "E61", False), ("Engine 61 holding.", "E61", False),
    ("Not on location yet.", "E61", False), ("All other units can go back in service.", "E62", False),
    ("All units back in service.", "", True), ("Engine 61 cancel.", "", True),
])
def test_what_is_said_later_leaves_responding(rig, words, who, control):
    iid = call(rig)
    talk(rig, 100)
    says(rig, "307-9-call_9-t0", 400, words, rig_=who, control=control)
    a = next(a for a in rig.cad.full(iid)["assignments"] if a["name"] == "E61")
    assert a["enroute_at"] == T0 + 100


@pytest.mark.parametrize("words", ["We're not going to make it.", "Engine 61 unable to respond.", "Negative on a crew.",
                                   "Cancel 61.", "We're cancelled.", "We have no driver, cannot go en route."])
def test_it_says_itself_it_isnt_going(rig, words):
    iid = call(rig)
    talk(rig, 100)
    says(rig, "307-9-call_9-t0", 200, words, rig_="E61")
    assert state(rig, "E61", iid)[:2] == ("DP", False)


def test_60_control_holds_it_in_the_same_exchange():
    assert got([L(100), L(105, "Hold in quarters.", control=True)]) is None
    assert got([L(100), L(105, "Cancel.", control=True)]) is None
    assert got([L(100), L(105, ANSWER, control=True), L(300, "All units back in service.", control=True)]) == "respond"
    assert got([L(100), L(105, ANSWER, control=True), L(300, "Engine 61 on location.")]) == "respond"


@pytest.mark.parametrize("words", [
    "You have the car in the garage but not opening the door.", "Put that one down in the negative.",
    "Not looking into it. Nothing set up yet.", "Negative.", "Unable to open the hydrant.", "You can cancel the gas company.",
])
def test_a_refusal_word_about_something_else_leaves_responding(rig, words):
    iid = call(rig)
    talk(rig, 100)
    says(rig, "307-9-call_9-t0", 300, words, rig_="E61")
    assert state(rig, "E61", iid)[0] == "RS"


@pytest.mark.parametrize("words,answer,action", [
    ("Thank you.", "Service 1412.", None), ("Thank you.", "You're in service 1412.", None),
    ("Showing of 61 back in service from there.", ANSWER, None), (GARBLE, "Copy, in service.", None),
    (GARBLE, "Copy, the gas service is at your location.", "respond"),
])
def test_going_back_in_service_is_not_going(words, answer, action):
    assert got([L(100, words), L(105, answer, control=True)]) == action


@pytest.mark.parametrize("home", [False, True])
def test_a_question_goes_with_the_assignment_it_was_asked_of(rig, home):
    a = call(rig)
    talk(rig, 700)                                              # late: asked on A
    sid = ask_id(rig, a)
    if home:
        by_hand(rig, "E61", "AQ")
        rig.at(700 + 38 * 60)
    rig.county(units=("E61",), eid="B1", location="800 Sample Road")
    b = rig.cad.store.one("SELECT MAX(id) AS i FROM incidents")["i"]
    if rig.cad.store.unit(rig.uid("E61"))["incident_id"] != b:
        rig.cad.store.set_unit_status_on(rig.uid("E61"), "DP", b, "Lt. Test", by="person")
    assert a != b and asks(rig, a) == [] and asks(rig, b) == []
    with pytest.raises(CadError):
        rig.cad.radio_responding(a, {"step": sid, "responding": True, **WHO})
    assert rig.cad.store.unit(rig.uid("E61"))["incident_id"] == b and rig.status("E61") == "DP"


def test_a_fenced_write_leaves_no_status_without_its_step_and_mark(rig, monkeypatch):
    iid = call(rig)
    auto, failed = rig.cad.auto, []
    name = "_step_in" if hasattr(auto, "_step_in") else "_step"
    orig = getattr(auto, name)

    def once(*a, **kw):
        if not failed and "responding" in str(a):
            failed.append(1)
            raise FencedWrite("not the leader")
        return orig(*a, **kw)
    monkeypatch.setattr(auto, name, once)
    talk(rig, 100)
    assert failed
    rig.tick()
    assert state(rig, "E61", iid) == ("RS", True, T0 + 100)
    assert [s for s in steps(rig, iid, "status") if s["unit"] == "E61" and s["undo"]]


def test_a_person_setting_it_back_clears_the_time(rig):
    iid = call(rig)
    talk(rig, 100)
    rig.at(130)
    by_hand(rig, "E61", "DP")
    assert state(rig, "E61", iid) == ("DP", False, None)
    rig.at(500)
    by_hand(rig, "E61", "RS")
    assert state(rig, "E61", iid) == ("RS", False, T0 + 500)


@pytest.mark.parametrize("how", ["hand", "county"])
def test_putting_it_on_its_call_again_withdraws_the_other_calls_question(rig, how):
    a, b = calls(rig)
    talk(rig, 100)
    assert asks(rig, a) == ["E61"] and asks(rig, b) == ["E61"]
    rig.at(200)
    if how == "hand":
        rig.cad.unit_status(rig.uid("E61"), {"status": "DP", "incident_id": a, **WHO})
    else:
        rig.county(units=("E63",), eid="A1", location="12 Invented Avenue")
        rig.county(units=("E61", "E63"), eid="A1", location="12 Invented Avenue")
    assert rig.cad.store.unit(rig.uid("E61"))["incident_id"] == a
    assert asks(rig, b) == [] and asks(rig, a) == ["E61"]


def test_a_person_picking_dispatched_on_the_same_call_takes_the_guess_back(rig):
    iid = call(rig)
    talk(rig, 100)
    rig.at(130)
    rig.cad.unit_status(rig.uid("E61"), {"status": "DP", "incident_id": iid, **WHO})
    assert state(rig, "E61", iid) == ("DP", False, None)
